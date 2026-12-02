#!/usr/bin/env python2
# -*- coding: utf-8 -*-

import argparse
import json
import os
import sys
import time
from naoqi import ALProxy

ROBOT_IP = "192.168.2.101"
ROBOT_PORT = 9559

# Fichier local de sauvegarde du chemin de la carte et des coordonnées A / B
# (chemin absolu : le script marche quel que soit le dossier courant)
CONFIG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "map_config.json")
MIN_BATTERY = 20  # % en dessous duquel on déconseille l'exploration


def load_config():
    if os.path.exists(CONFIG_FILE):
        with open(CONFIG_FILE, "r") as f:
            return json.load(f)
    return {
        "map_path": "",
        "point_a": [0.0, 0.0, 0.0],
        "point_b": [1.5, 0.0, 0.0],  # Par défaut : 1.5m devant le point A
    }


def save_config(cfg):
    with open(CONFIG_FILE, "w") as f:
        json.dump(cfg, f, indent=4)


def robot_is_plugged(memory):
    """True si le câble est branché ou la trappe de charge ouverte : NAOqi bloque alors les roues."""
    for key in ("BatteryTrapIsOpen", "BatteryPowerPluggedChanged"):
        try:
            if memory.getData(key):
                return True
        except Exception:
            pass
    try:
        return float(memory.getData("Device/SubDeviceList/Battery/Charge/Sensor/AverageCurrent")) > 0.5
    except Exception:
        return False


def check_can_move(memory):
    if robot_is_plugged(memory):
        print("[ERR] Pepper est branché ou sa trappe de charge est ouverte : roues bloquées par NAOqi.")
        print("      Débranche le câble, referme la trappe de charge (dos du robot), puis relance.")
        sys.exit(1)


def prepare_robot(motion, posture, life, awareness):
    """Désactive AutonomousLife et prépare la posture pour autoriser le déplacement."""
    print("[INFO] Préparation physique du robot pour la navigation...")
    try:
        if life.getState() != "disabled":
            print("[INFO] Désactivation de ALAutonomousLife (requis pour débloquer les roues)...")
            life.setState("disabled")
    except Exception:
        pass

    try:
        awareness.stopAwareness()
    except Exception:
        pass

    motion.wakeUp()
    posture.goToPosture("StandInit", 0.5)
    # Verrouille la tête bien droite pour ne pas fausser la perception frontale
    motion.setAngles(["HeadYaw", "HeadPitch"], [0.0, 0.0], 0.2)


def show_live_map(tablet, cfg=None, exploring=False):
    """Affiche sur la tablette la carte en temps réel (mise à jour chaque seconde par la page)."""
    try:
        from view_map import show_on_tablet
        show_on_tablet(tablet, cfg, exploring)
    except Exception as e:
        print("[WARN] Impossible d'afficher la carte sur la tablette : %s" % e)


def save_map_png(navigation):
    """Génère pepper_map.png sur le PC (la tablette a déjà sa vue en direct)."""
    try:
        from view_map import render_and_show
        render_and_show(navigation, None, gui=False, load_map=False)
    except Exception as e:
        print("[WARN] Impossible de générer pepper_map.png : %s" % e)


def run_mapping(navigation, motion, posture, tts, tablet, battery, radius):
    """Phase 1 : Exploration SLAM autour du Point A."""
    cfg = load_config()

    try:
        charge = battery.getBatteryCharge()
        print("[INFO] Batterie : %d %%" % charge)
        if charge < MIN_BATTERY:
            ans = raw_input("[WARN] Batterie faible (%d %%). Lancer quand même l'exploration ? (o/n) : "
                            % charge).strip().lower()
            if ans != "o":
                print("[STOP] Exploration annulée. Recharge Pepper puis relance.")
                return
    except Exception:
        pass

    tts.say("Attention, je vais commencer la cartographie de la zone. Écartez-vous s'il vous plaît.")
    print("\n[SLAM] Démarrage de l'exploration sur un rayon de %.1f mètres..." % radius)
    print("[INFO] L'emplacement actuel est défini comme Point A [0.0, 0.0, 0.0].")

    try:
        navigation.stopLocalization()
    except Exception:
        pass

    # Vue en direct sur la tablette : la page interroge ALNavigation pendant l'exploration
    show_live_map(tablet, cfg, exploring=True)

    # Lancement du SLAM (bloquant pendant l'exploration)
    error_code = navigation.explore(float(radius))
    if error_code != 0:
        print("[WARN] Code retour exploration : %s (zone restreinte ou obstacle proche)" % error_code)

    explo_path = navigation.getExplorationPath()
    print("[INFO] Trajet d'exploration : %d poses enregistrées." % len(explo_path))
    if len(explo_path) <= 1:
        print("[WARN] Pepper n'a pratiquement pas bougé pendant l'exploration : vérifie qu'il n'est pas")
        print("       sur sa base de charge, que la trappe de charge est fermée et que la zone est dégagée.")

    # Sauvegarde sur le stockage interne de Pepper
    map_path = navigation.saveExploration()
    print("[OK] Exploration terminée ! Carte enregistrée sur Pepper : %s" % map_path)

    # Retour au point d'origine A (0, 0)
    print("[NAV] Démarrage de la localisation et retour au Point A...")
    navigation.startLocalization()
    navigation.navigateToInMap([0.0, 0.0, 0.0])
    navigation.stopLocalization()

    # Sauvegarde dans map_config.json
    cfg["map_path"] = map_path
    cfg["point_a"] = [0.0, 0.0, 0.0]
    save_config(cfg)
    print("[OK] Configuration sauvegardée dans %s" % CONFIG_FILE)

    save_map_png(navigation)
    tts.say("Cartographie terminée et enregistrée avec succès.")


def record_point_b(navigation, motion, tts):
    """Permet de pousser Pepper du Point A au Point B pour relever les coordonnées exactes."""
    cfg = load_config()
    if not cfg.get("map_path"):
        print("[ERR] Aucune carte trouvée dans %s. Lance d'abord avec --map." % CONFIG_FILE)
        sys.exit(1)

    print("\n[CALIBRATION] Chargement de la carte : %s" % cfg["map_path"])
    navigation.stopLocalization()
    navigation.loadExploration(str(cfg["map_path"]))
    navigation.guessPoseFromOdometry([0.0, 0.0, 0.0])
    navigation.startLocalization()

    tts.say("Placez-moi au point A, puis appuyez sur Entrée dans le terminal.")
    raw_input("\n>>> 1. Place Pepper exactement au POINT A, puis appuie sur [Entrée]...")
    navigation.relocalizeInMap([0.0, 0.0, 0.0])

    # Déverrouillage des roues uniquement pour pouvoir pousser Pepper à la main
    motion.setStiffnesses("Wheel", 0.0)
    tts.say("Mes roues sont libres. Poussez-moi doucement jusqu'au point B.")
    raw_input(">>> 2. Pousse Pepper jusqu'au POINT B souhaité, puis appuie sur [Entrée]...")

    # Reverrouillage des roues et lecture de la pose dans la carte
    motion.setStiffnesses("Wheel", 1.0)
    pose_and_uncertainty = navigation.getRobotPositionInMap()
    point_b = list(pose_and_uncertainty[0])  # [x, y, theta]

    navigation.stopLocalization()

    cfg["point_b"] = point_b
    save_config(cfg)

    print("\n[OK] Coordonnées du Point B enregistrées : X=%.2fm, Y=%.2fm, Theta=%.2frad" % (
        point_b[0], point_b[1], point_b[2]
    ))
    tts.say("Le point B est enregistré.")


def go_a_to_b(navigation, tts, tablet, target_override=None):
    """Phase 2 : Navigation autonome du Point A vers le Point B."""
    cfg = load_config()
    map_path = cfg.get("map_path")
    if not map_path:
        print("[ERR] Aucune carte enregistrée. Lance d'abord : python2 pepper_navigation.py --map")
        sys.exit(1)

    point_a = cfg.get("point_a", [0.0, 0.0, 0.0])
    point_b = target_override if target_override else cfg.get("point_b", [1.5, 0.0, 0.0])

    print("\n[NAV] Chargement de la carte : %s" % map_path)
    try:
        navigation.stopLocalization()
    except Exception:
        pass

    navigation.loadExploration(str(map_path))
    navigation.startLocalization()

    # Initialisation de la position au Point A
    print("[NAV] Relocalisation au Point A : %s" % point_a)
    navigation.relocalizeInMap(point_a)
    time.sleep(1.0)

    # Vue en direct sur la tablette (avec le point B réellement visé)
    live_cfg = dict(cfg, point_a=point_a, point_b=list(point_b))
    show_live_map(tablet, live_cfg)

    # Déplacement vers le Point B
    print("[NAV] Départ vers le Point B : X=%.2fm, Y=%.2fm, Theta=%.2frad..." % (
        point_b[0], point_b[1], point_b[2]
    ))
    tts.say("Je me déplace vers le point B.")
    navigation.navigateToInMap(point_b)

    pos_finale = navigation.getRobotPositionInMap()[0]
    print("[OK] Arrivé au Point B ! Position estimée : [%.2f, %.2f, %.2f]" % (
        pos_finale[0], pos_finale[1], pos_finale[2]
    ))
    tts.say("Je suis arrivé à destination.")

    time.sleep(2.0)

    # Optionnel : Retour au Point A
    ans = raw_input("\n>>> Veux-tu que Pepper retourne au Point A ? (o/n) : ").strip().lower()
    if ans == "o":
        print("[NAV] Retour au Point A...")
        tts.say("Je retourne à mon point de départ.")
        navigation.navigateToInMap(point_a)
        tts.say("Je suis de retour au point A.")

    navigation.stopLocalization()


def main():
    parser = argparse.ArgumentParser(description="Cartographie SLAM et Navigation A -> B sur Pepper")
    parser.add_argument("--map", action="store_true", help="Générer une nouvelle carte autour du Point A")
    parser.add_argument("--radius", type=float, default=2.0, help="Rayon d'exploration en mètres (défaut: 2.0)")
    parser.add_argument("--record-b", action="store_true", help="Enregistrer le Point B en poussant le robot")
    parser.add_argument("--go", action="store_true", help="Aller du Point A au Point B enregistré")
    parser.add_argument("--coords", nargs=3, type=float, metavar=("X", "Y", "THETA"),
                        help="Spécifier manuellement les coordonnées du Point B (ex: --coords 1.5 0.5 0.0)")
    args = parser.parse_args()

    if not (args.map or args.record_b or args.go):
        parser.print_help()
        sys.exit(0)

    try:
        navigation = ALProxy("ALNavigation", ROBOT_IP, ROBOT_PORT)
        motion = ALProxy("ALMotion", ROBOT_IP, ROBOT_PORT)
        posture = ALProxy("ALRobotPosture", ROBOT_IP, ROBOT_PORT)
        life = ALProxy("ALAutonomousLife", ROBOT_IP, ROBOT_PORT)
        awareness = ALProxy("ALBasicAwareness", ROBOT_IP, ROBOT_PORT)
        tts = ALProxy("ALTextToSpeech", ROBOT_IP, ROBOT_PORT)
        tablet = ALProxy("ALTabletService", ROBOT_IP, ROBOT_PORT)
        battery = ALProxy("ALBattery", ROBOT_IP, ROBOT_PORT)
        memory = ALProxy("ALMemory", ROBOT_IP, ROBOT_PORT)
    except Exception as e:
        print("[ERR] Connexion impossible à Pepper (%s) : %s" % (ROBOT_IP, e))
        sys.exit(1)

    check_can_move(memory)

    try:
        tts.setLanguage("French")  # sinon les phrases françaises sont lues avec la voix anglaise
    except Exception as e:
        print("[WARN] Impossible de passer la voix en français : %s" % e)

    try:
        prepare_robot(motion, posture, life, awareness)

        if args.map:
            run_mapping(navigation, motion, posture, tts, tablet, battery, args.radius)
        elif args.record_b:
            record_point_b(navigation, motion, tts)
        elif args.go:
            go_a_to_b(navigation, tts, tablet, target_override=args.coords)

    except KeyboardInterrupt:
        print("\n[STOP] Interruption d'urgence demandée !")
        for stop in (navigation.stopExploration, navigation.stopLocalization, motion.stopMove):
            try:
                stop()
            except Exception:
                pass
    finally:
        motion.stopMove()
        print("[OK] Opération terminée.")


if __name__ == "__main__":
    main()