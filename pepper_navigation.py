#!/usr/bin/env python2
# -*- coding: utf-8 -*-

import argparse
import json
import math
import os
import signal
import sys
import time
from naoqi import ALProxy

ROBOT_IP = "192.168.2.101"
ROBOT_PORT = 9559

# Fichier local de sauvegarde du chemin de la carte et des coordonnées A / B
# (chemin absolu : le script marche quel que soit le dossier courant)
CONFIG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "map_config.json")
MIN_BATTERY = 20  # % en dessous duquel on déconseille l'exploration

# Distances de sécurité de ALMotion (défaut NAOqi : 0.40 m devant / 0.10 m sur les côtés).
# Réduites pour pouvoir circuler dans un espace étroit ; la protection anticollision
# reste active. Les valeurs d'origine sont restaurées à la fin du script.
SAFETY_ORTHOGONAL = 0.15
SAFETY_TANGENTIAL = 0.05
FOLLOW_SAFETY = (0.40, SAFETY_TANGENTIAL)  # m : distances de sécurité (devant, côtés) pendant le suivi d'une personne
GOAL_TOLERANCE = 0.30  # m : distance à la cible en dessous de laquelle le trajet est réussi
# Recalage permanent (le carrelage fait glisser les roues -> l'odométrie dérive) :
NAV_STEP = 0.6           # m : longueur d'une étape de trajet avant de se recaler sur les lasers
NAV_MAX_STEPS = 20       # nb max d'étapes par trajet
SETTLE_SAMPLES = 5       # lectures de position (médiane) après chaque étape, une toutes les 0.4 s
RELOC_LOST = 1.5         # m : au-delà (sur toutes les lectures), Pepper est perdu -> relocalisation forcée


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


def stop_explorer(navigation):
    """Arrête localisation et exploration en cours : sinon loadExploration() est refusé
    ("Cannot load exploration because explorer is running")."""
    for stop in (navigation.stopLocalization, navigation.stopExploration):
        try:
            stop()
        except Exception:
            pass


def set_safety_distances(motion, orthogonal, tangential):
    """Applique les distances de sécurité et renvoie les anciennes valeurs (pour les restaurer)."""
    old = (motion.getOrthogonalSecurityDistance(), motion.getTangentialSecurityDistance())
    motion.setOrthogonalSecurityDistance(float(orthogonal))
    motion.setTangentialSecurityDistance(float(tangential))
    print("[INFO] Distance de sécurité : %.2f m devant, %.2f m sur les côtés (avant : %.2f / %.2f)" % (
        motion.getOrthogonalSecurityDistance(), motion.getTangentialSecurityDistance(), old[0], old[1]))
    return old


def shutdown_robot(old_safety, retry=30.0):
    """Arrête les roues et restaure les distances de sécurité en fin de script. Utilise une nouvelle
    connexion et réessaie : une coupure réseau (câble tiré) ne doit pas laisser Pepper mal réglé."""
    deadline = time.time() + retry
    warned = False
    while True:
        try:
            motion = ALProxy("ALMotion", ROBOT_IP, ROBOT_PORT)
            motion.stopMove()
            if old_safety:
                motion.setOrthogonalSecurityDistance(old_safety[0])
                motion.setTangentialSecurityDistance(old_safety[1])
                print("[INFO] Distances de sécurité restaurées (%.2f / %.2f m)." % tuple(old_safety))
            return True
        except Exception as e:
            if time.time() > deadline:
                print("[ERR] Pepper injoignable : roues et distances de sécurité non vérifiées (%s)" % e)
                return False
            if not warned:
                print("[WARN] Connexion à Pepper perdue, nouvel essai pendant %d s..." % retry)
                warned = True
            time.sleep(1.0)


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


def page_status(session, timeout=3.0):
    """Interroge la tablette : "ok" (carte présente), "closed" (fermée avec la croix : page web
    du robot), "missing" (autre page) ou "silent" (pas de réponse de la webview)."""
    from view_map import ROBOT_WEB_PAGE_URL
    tablet = session.service("ALTabletService")
    answers = []

    def on_js(value):
        if str(value).startswith("PepperMapCheck:"):
            answers.append(str(value)[len("PepperMapCheck:"):])

    link = tablet.onJSEvent.connect(on_js)
    try:
        tablet.executeJS("ALTabletBinding.raiseEvent('PepperMapCheck:' + "
                         "(window.__pepperLiveMap ? 'ok' : location.href));")
        deadline = time.time() + timeout
        while not answers and time.time() < deadline:
            time.sleep(0.1)
    finally:
        tablet.onJSEvent.disconnect(link)
    if not answers:
        return "silent"
    if answers[0] == "ok":
        return "ok"
    # La page web du robot ajoute un suffixe "#/..." ; la page vide après un réveil est sous /apps/.
    return "closed" if answers[0].split("#")[0] == ROBOT_WEB_PAGE_URL else "missing"


def ensure_live_map(session, tablet, cfg, attempts=3):
    """Vérifie que la carte est vraiment affichée et la renvoie sinon : le réveil de la tablette
    peut effacer la page après coup. Deux vérifications espacées, car l'effacement est différé."""
    for attempt in range(1, attempts + 1):
        status = "silent"
        for _ in range(2):
            time.sleep(3.0)
            try:
                status = page_status(session)
            except Exception as e:
                print("[WARN] Vérification de la tablette impossible : %s" % e)
                status = "silent"
            if status != "ok":
                break
        if status == "ok":
            print("[OK] Carte vérifiée sur la tablette.")
            return True
        if status == "closed":      # fermée par l'utilisateur : ne pas la rouvrir
            return True
        if attempt < attempts:
            print("[TABLETTE] Carte absente (%s) : renvoi (%d/%d)..." % (status, attempt, attempts - 1))
            show_live_map(tablet, cfg)
    print("[WARN] La carte ne s'affiche pas sur la tablette après %d essais." % attempts)
    return False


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
    stop_explorer(navigation)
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
    stop_explorer(navigation)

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


def page_js(tablet, call):
    """Appelle une fonction de la page live de la tablette (window.__pepperLiveMap.<call>)."""
    try:
        tablet.executeJS("window.__pepperLiveMap && window.__pepperLiveMap.%s;" % call)
    except Exception as e:
        print("[WARN] Page tablette injoignable : %s" % e)


def tablet_rescan(navigation, tts, tablet, memory, radius):
    """Bouton "Rescan" : nouvelle exploration depuis la position actuelle de Pepper."""
    page_js(tablet, "setBusy(true)")
    if robot_is_plugged(memory):
        print("[TABLETTE] Rescan refusé : Pepper branché ou trappe de charge ouverte.")
        page_js(tablet, "setInfo('Rescan impossible : Pepper branché ou trappe ouverte')")
        page_js(tablet, "setBusy(false)")
        return

    print("\n[TABLETTE] Rescan : exploration sur un rayon de %.1f m depuis la position actuelle..." % radius)
    page_js(tablet, "setExploring()")
    page_js(tablet, "setInfo('Rescan en cours...')")
    tts.say("Je refais la carte. Écartez-vous s'il vous plaît.")
    try:
        navigation.stopLocalization()
    except Exception:
        pass

    error_code = navigation.explore(float(radius))
    if error_code != 0:
        print("[WARN] Code retour exploration : %s" % error_code)
    nb_poses = len(navigation.getExplorationPath())
    map_path = navigation.saveExploration()
    print("[TABLETTE] Nouvelle carte (%d poses) : %s" % (nb_poses, map_path))

    cfg = load_config()
    cfg["map_path"] = map_path
    save_config(cfg)
    # Après explore(), Pepper connaît sa position dans la nouvelle carte : on enchaîne
    # directement sur la localisation, sans le ramener nulle part.
    navigation.startLocalization()
    page_js(tablet, "setInfo('Nouvelle carte prête : touche la carte pour choisir la cible')")
    page_js(tablet, "setBusy(false)")
    tts.say("Nouvelle carte enregistrée.")
    save_map_png(navigation)


def _fmt_pose(pose):
    return "(%s)" % ", ".join("%.2f" % float(v) for v in pose) if pose else "?"


def settle_pose(navigation):
    """Recalage entre deux étapes : Pepper est arrêté, la localisation NAOqi recale en continu
    l'odométrie (qui glisse sur le carrelage) sur les lasers. On prend plusieurs lectures et on
    garde la médiane (l'incertitude rapportée est très bruitée dans cette pièce : ne pas s'y fier
    sur une seule lecture). Si toutes les lectures sont très incertaines, Pepper est perdu :
    relocalisation forcée autour de la position médiane. Renvoie (pose, incertitude min)."""
    poses, uncs = [], []
    for _ in range(SETTLE_SAMPLES):
        time.sleep(0.4)
        try:
            p, u = navigation.getRobotPositionInMap()[:2]
            poses.append(p)
            uncs.append(max(u[:2]))
        except Exception:
            pass
    if not poses:
        return None, None
    best = poses[uncs.index(min(uncs))]
    pose = [sorted(p[0] for p in poses)[len(poses) // 2],
            sorted(p[1] for p in poses)[len(poses) // 2],
            best[2]]                       # orientation : celle de la lecture la plus sûre
    if min(uncs) > RELOC_LOST:
        print("[TABLETTE] Localisation perdue (incertitude %.1f m) : relocalisation forcée." % min(uncs))
        try:
            navigation.relocalizeInMap([float(v) for v in pose])
            time.sleep(1.5)
        except Exception:
            pass
    return pose, min(uncs)


def tablet_go(navigation, tablet, target, stop_event):
    """Bouton "Aller ici" : trajet par petites étapes (NAV_STEP), avec un recalage sur les
    lasers après chaque étape pour corriger le glissement des roues sur le carrelage.
    (Appel depuis Python, qui transmet bien les flottants à navigateToInMap.)"""
    tx, ty = float(target[0]), float(target[1])
    print("[TABLETTE] Départ vers (%.2f, %.2f) par étapes de %.1f m..." % (tx, ty, NAV_STEP))
    start, unc = settle_pose(navigation)              # position recalée avant de partir
    if start is None:
        page_js(tablet, "navDone(-1, %s)" % json.dumps("Pepper non localisé"))
        return
    pose, code, dist, fails = start, 0, None, 0
    for step in range(1, NAV_MAX_STEPS + 1):
        dist = math.hypot(tx - pose[0], ty - pose[1])
        if dist < GOAL_TOLERANCE or stop_event.is_set():
            break
        # navigateToInMap doit recevoir [x, y, theta] (avec [x, y] seul, NAOqi part vers
        # l'origine). Étape = au plus NAV_STEP dans la direction de la cible.
        heading = math.atan2(ty - pose[1], tx - pose[0])
        d = min(NAV_STEP, dist)
        wp = [pose[0] + d * math.cos(heading), pose[1] + d * math.sin(heading), heading]
        if d >= dist:
            wp = [tx, ty, heading]
        page_js(tablet, "setInfo(%s)" % json.dumps(
            "Étape %d : encore %.1f m (recalage entre chaque étape)" % (step, dist)))
        try:
            code = navigation.navigateToInMap(wp)
        except Exception as e:
            msg = str(e).strip().splitlines()[-1][:60]
            print("[TABLETTE] Erreur navigation : %s" % msg)
            page_js(tablet, "navDone(-1, %s)" % json.dumps("Erreur navigation : " + msg))
            return
        if stop_event.is_set():
            break
        before = pose
        pose, unc = settle_pose(navigation)           # recalage après l'étape
        if pose is None:
            break
        moved = math.hypot(pose[0] - before[0], pose[1] - before[1])
        print("[TABLETTE] Étape %d : code %s, position recalée %s, incertitude %.2f m, déplacement %.2f m" % (
            step, code, _fmt_pose(pose), unc, moved))
        # Pas de progrès deux fois de suite (obstacle, chemin bloqué) : on abandonne
        fails = fails + 1 if moved < 0.05 else 0
        if fails >= 2:
            break

    if pose is not None:
        dist = math.hypot(tx - pose[0], ty - pose[1])
    reached = dist is not None and dist < GOAL_TOLERANCE
    print("[TABLETTE] Trajet %s : départ %s -> cible (%.2f, %.2f), arrivée %s (à %s m), incertitude %s" % (
        "OK" if reached else ("ARRÊTÉ" if stop_event.is_set() else "ÉCHEC (code %s)" % code),
        _fmt_pose(start), tx, ty, _fmt_pose(pose),
        "%.2f" % dist if dist is not None else "?", "%.2f m" % unc if unc is not None else "?"))
    if reached:
        page_js(tablet, "navDone(0)")
    elif stop_event.is_set():
        page_js(tablet, "navDone(1, %s)" % json.dumps("Trajet arrêté"))
    else:
        msg = "Cible non atteinte (code %s, à %s m)" % (code, "%.2f" % dist if dist is not None else "?")
        page_js(tablet, "navDone(%d, %s)" % (int(code) or 1, json.dumps(msg)))


def tablet_follow(motion, tts, tablet, memory, stop_event):
    """Onglet "Suivi", bouton "Me suivre" : Pepper suit la personne devant lui jusqu'à Stop (voir person_follow.py)."""
    from person_follow import follow_person

    def finish(msg):
        print("[SUIVI] %s" % msg.encode("utf-8"))
        page_js(tablet, "followDone(%s)" % json.dumps(msg))

    if robot_is_plugged(memory):
        finish(u"Suivi impossible : Pepper branché ou trappe ouverte")
        return
    print("[SUIVI] Démarrage...")
    # Près d'une personne, on reprend la distance d'origine de NAOqi devant ; les côtés restent
    # réduits, sinon le moindre meuble contre la base bloque aussi les rotations.
    old_safety = set_safety_distances(motion, FOLLOW_SAFETY[0], FOLLOW_SAFETY[1])
    try:
        msg = follow_person(motion, memory, ALProxy("ALPeoplePerception", ROBOT_IP, ROBOT_PORT), tts,
                            stop_event, lambda: robot_is_plugged(memory),
                            lambda m: page_js(tablet, "setInfo(%s)" % json.dumps(m)))
    except Exception as e:
        print("[ERR] Suivi interrompu : %s" % e)
        msg = u"Suivi interrompu par une erreur"
    finally:
        set_safety_distances(motion, old_safety[0], old_safety[1])
    finish(msg)


def start_heartbeat():
    """Écrit un compteur dans ALMemory chaque seconde (fil séparé, continue pendant explore()) :
    la page tablette n'affiche Rescan que si ce battement de cœur est reçu."""
    import threading

    def beat():
        mem = ALProxy("ALMemory", ROBOT_IP, ROBOT_PORT)   # proxy propre à ce fil
        n = 0
        while True:
            n += 1
            try:
                mem.insertData("PepperMap/ScriptAlive", n)
            except Exception:
                pass
            time.sleep(1.0)

    t = threading.Thread(target=beat)
    t.daemon = True   # s'arrête avec le script
    t.start()


def tablet_mode(navigation, motion, tts, tablet, memory, radius):
    """Navigation pilotée depuis la tablette : un appui sur la carte choisit la cible,
    "Aller ici" y envoie Pepper. Chaque cible choisie est enregistrée comme Point B.
    Bouton "Rescan" : nouvelle carte depuis la position actuelle.
    Onglet "Suivi" : Pepper suit la personne devant lui, en direct et sans la carte."""
    from person_follow import open_view, close_view
    import qi
    import Queue

    cfg = load_config()
    map_path = cfg.get("map_path")
    if not map_path:
        print("[ERR] Aucune carte enregistrée. Lance d'abord : python2 pepper_navigation.py --map")
        sys.exit(1)
    print("\n[TABLETTE] Chargement de la carte : %s" % map_path)
    stop_explorer(navigation)
    navigation.loadExploration(str(map_path))
    navigation.startLocalization()
    # Localisation sans point A : on part de l'origine de la carte (là où le dernier scan a
    # démarré) et NAOqi se recale sur ce que voient les lasers. Si l'incertitude reste grande,
    # le plus fiable est de faire "Rescan" depuis la tablette.
    navigation.relocalizeInMap([0.0, 0.0, 0.0])
    time.sleep(3.0)
    pose, unc = navigation.getRobotPositionInMap()[:2]
    print("[TABLETTE] Position estimée : (%.2f, %.2f, %.2f), incertitude (%.2f, %.2f, %.2f)" % (
        tuple(pose) + tuple(unc[:3])))
    if max(unc[:2]) > 0.3:
        print("[WARN] Localisation peu fiable : fais \"Rescan\" sur la tablette avant de choisir une cible.")

    # Écoute des cibles choisies sur la tablette (publiées dans ALMemory par la page)
    session = qi.Session()
    session.connect("tcp://%s:%d" % (ROBOT_IP, ROBOT_PORT))
    subscriber = session.service("ALMemory").subscriber("PepperMap/Target")

    def on_target(value):
        try:
            target = [float(v) for v in value][:3]
            cfg_now = load_config()
            cfg_now["point_b"] = target
            save_config(cfg_now)
            print("[TABLETTE] Nouvelle cible : X=%.2fm, Y=%.2fm (enregistrée comme Point B)" % (
                target[0], target[1]))
        except Exception as e:
            print("[WARN] Cible invalide reçue de la tablette : %s (%s)" % (value, e))

    subscriber.signal.connect(on_target)

    # Commandes des boutons "Aller ici" / "Rescan" : traitées dans la boucle principale
    # (explore() est long et ne doit pas bloquer le thread des événements NAOqi).
    import threading
    commands = Queue.Queue()
    stop_event = threading.Event()      # "Stop" sur la tablette : interrompt le trajet par étapes
    stop_nav = ALProxy("ALNavigation", ROBOT_IP, ROBOT_PORT)

    def on_command(cmd):
        if cmd == "stop":               # traité tout de suite (la boucle principale est occupée)
            stop_event.set()
            try:
                stop_nav.stopNavigateTo()
            except Exception:
                pass
            print("[TABLETTE] Stop demandé.")
        else:
            if cmd not in ("follow_open", "follow_close"):
                stop_event.clear()      # ici et pas au départ du trajet : un Stop rapide n'est pas perdu
            commands.put(cmd)

    cmd_subscriber = session.service("ALMemory").subscriber("PepperMap/Command")
    cmd_subscriber.signal.connect(on_command)

    start_heartbeat()                   # active le bouton Rescan sur la page
    show_live_map(tablet, cfg)
    ensure_live_map(session, tablet, cfg)
    tts.say("Touchez la carte sur ma tablette pour choisir où je dois aller.")
    print("[TABLETTE] Touche la carte pour choisir la cible, puis \"Aller ici\".")
    print("[TABLETTE] Bouton \"Rescan\" (double appui) pour refaire la carte.")
    print("[TABLETTE] Onglet \"Suivi\" : Pepper suit la personne devant lui (sans la carte).")
    print("[TABLETTE] Ctrl+C pour quitter (arrête la navigation et la localisation).")
    people = ALProxy("ALPeoplePerception", ROBOT_IP, ROBOT_PORT)
    view_open = False                   # onglet Suivi affiché
    try:
        while True:
            try:
                cmd = commands.get(timeout=1.0)
            except Queue.Empty:
                continue
            if isinstance(cmd, (list, tuple)) and cmd and cmd[0] == "go":
                tablet_go(navigation, tablet, cmd[1:3], stop_event)
            elif cmd == "rescan":
                tablet_rescan(navigation, tts, tablet, memory, radius)
            elif cmd == "follow":
                tablet_follow(motion, tts, tablet, memory, stop_event)
                if view_open:
                    open_view(motion, people)   # le suivi a remis la tête droite
            elif cmd == "follow_open":
                view_open = True
                open_view(motion, people)
            elif cmd == "follow_close":
                view_open = False
                close_view(motion, people)
            else:
                print("[WARN] Commande tablette inconnue : %s" % cmd)
    finally:
        if view_open:
            try:
                close_view(motion, people)
            except Exception:
                pass


def _sigterm_as_interrupt(signum, frame):
    """Un `kill` (SIGTERM) déclenche le même arrêt propre que Ctrl+C."""
    raise KeyboardInterrupt


def main():
    signal.signal(signal.SIGTERM, _sigterm_as_interrupt)

    parser = argparse.ArgumentParser(description="Cartographie SLAM et Navigation A -> B sur Pepper")
    parser.add_argument("--map", action="store_true", help="Générer une nouvelle carte autour du Point A")
    parser.add_argument("--radius", type=float, default=2.0, help="Rayon d'exploration en mètres (défaut: 2.0)")
    parser.add_argument("--record-b", action="store_true", help="Enregistrer le Point B en poussant le robot")
    parser.add_argument("--go", action="store_true", help="Aller du Point A au Point B enregistré")
    parser.add_argument("--tablet", action="store_true",
                        help="Choisir la cible en touchant la carte sur la tablette de Pepper")
    parser.add_argument("--safety", type=float, default=SAFETY_ORTHOGONAL, metavar="M",
                        help="Distance de sécurité devant le robot en mètres (défaut: %.2f, NAOqi: 0.40)"
                             % SAFETY_ORTHOGONAL)
    parser.add_argument("--coords", nargs=3, type=float, metavar=("X", "Y", "THETA"),
                        help="Spécifier manuellement les coordonnées du Point B (ex: --coords 1.5 0.5 0.0)")
    args = parser.parse_args()

    if not (args.map or args.record_b or args.go or args.tablet):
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

    old_safety = None
    try:
        prepare_robot(motion, posture, life, awareness)
        old_safety = set_safety_distances(motion, args.safety, min(SAFETY_TANGENTIAL, args.safety))

        if args.map:
            run_mapping(navigation, motion, posture, tts, tablet, battery, args.radius)
        elif args.record_b:
            record_point_b(navigation, motion, tts)
        elif args.go:
            go_a_to_b(navigation, tts, tablet, target_override=args.coords)
        elif args.tablet:
            tablet_mode(navigation, motion, tts, tablet, memory, args.radius)

    except KeyboardInterrupt:
        print("\n[STOP] Interruption d'urgence demandée !")
        for stop in (navigation.stopNavigateTo, navigation.stopExploration,
                     navigation.stopLocalization, motion.stopMove):
            try:
                stop()
            except Exception:
                pass
    finally:
        shutdown_robot(old_safety)
        print("[OK] Opération terminée.")


if __name__ == "__main__":
    main()