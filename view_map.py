#!/usr/bin/env python2
# -*- coding: utf-8 -*-
"""Récupère la carte SLAM de Pepper, la rend en PNG (OpenCV / python3) et l'affiche
sur la tablette du robot et dans une fenêtre interactive sur le PC.

Utilisable seul :   ./env_pepper.sh python2 view_map.py [--no-gui]
ou importé :        from view_map import render_and_show
"""

import base64
import json
import os
import subprocess
import sys
import time
from naoqi import ALProxy

ROBOT_IP = "192.168.2.101"
ROBOT_PORT = 9559

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(SCRIPT_DIR, "map_config.json")
RAW_MAP_FILE = "/tmp/pepper_raw_map.json"
OUTPUT_PNG = os.path.join(SCRIPT_DIR, "pepper_map.png")
RENDER_SCRIPT = os.path.join(SCRIPT_DIR, "render_map_cv2.py")
SYS_PYTHON3 = "/usr/bin/python3"

# Bibliothèque JS QiMessaging servie par le robot (utilisée par le bouton de fermeture)
QIMESSAGING_JS = "http://198.18.0.1/libs/qimessaging/2/qimessaging.js"
ROBOT_INTERNAL_HOST = "198.18.0.1"


def load_config():
    if os.path.exists(CONFIG_FILE):
        with open(CONFIG_FILE, "r") as f:
            return json.load(f)
    return {"map_path": "", "point_a": [0.0, 0.0, 0.0], "point_b": [1.5, 0.0, 0.0]}


def get_clean_py3_env():
    clean_env = os.environ.copy()
    clean_env.pop("PYTHONPATH", None)
    clean_env.pop("LD_LIBRARY_PATH", None)
    return clean_env


def dump_map(navigation, cfg):
    """Extrait getMetricalMap() + la pose du robot et les écrit dans RAW_MAP_FILE."""
    result_map = navigation.getMetricalMap()
    robot_pose = None
    try:
        pos_data = navigation.getRobotPositionInMap()
        if pos_data and len(pos_data) > 0 and len(pos_data[0]) == 3:
            robot_pose = list(pos_data[0])
    except Exception:
        pass

    payload = {
        "mpp": float(result_map[0]),
        "width": int(result_map[1]),
        "height": int(result_map[2]),
        "origin_x": float(result_map[3][0]),
        "origin_y": float(result_map[3][1]),
        "data": list(result_map[4]),
        "point_a": cfg.get("point_a", [0.0, 0.0, 0.0]),
        "point_b": cfg.get("point_b", [1.5, 0.0, 0.0]),
        "robot_pose": robot_pose,
    }
    with open(RAW_MAP_FILE, "w") as f:
        json.dump(payload, f)


# JS injecté dans la webview : affiche l'image + un bouton X qui ferme la webview.
# (Webview Android ancienne : ES5 uniquement, pas de fonctions fléchées.)
TABLET_JS = r"""
(function () {
  var b = document.body;
  b.innerHTML = '';
  b.style.cssText = 'margin:0;background:#1e140f;display:flex;align-items:center;' +
                    'justify-content:center;height:100vh;overflow:hidden';

  var img = document.createElement('img');
  img.style.cssText = 'max-width:100%;max-height:100%;image-rendering:pixelated';
  img.src = 'data:image/png;base64,__B64__';
  b.appendChild(img);

  var btn = document.createElement('div');
  btn.innerHTML = '&#10005;';
  btn.style.cssText = 'position:fixed;top:16px;right:16px;width:72px;height:72px;' +
      'border-radius:36px;background:rgba(220,40,40,0.9);color:#fff;font:bold 40px/72px sans-serif;' +
      'text-align:center;box-shadow:0 2px 8px rgba(0,0,0,.6);z-index:9999';
  b.appendChild(btn);

  function clearPage() { b.innerHTML = ''; }

  function hideWebview() {
    try {
      QiSession(function (session) {
        session.service('ALTabletService').then(function (t) { t.hideWebview(); }, clearPage);
      }, clearPage, '__HOST__');
    } catch (e) { clearPage(); }
  }

  btn.onclick = function () {
    btn.style.background = 'rgba(120,20,20,0.9)';
    if (typeof QiSession === 'function') { hideWebview(); return; }
    var s = document.createElement('script');
    s.src = '__QIJS__';
    s.onload = hideWebview;
    s.onerror = clearPage;
    document.head.appendChild(s);
  };
})();
"""


def show_on_tablet(tablet):
    """Ouvre la webview de la tablette et y injecte le PNG (base64) avec un bouton de fermeture."""
    try:
        with open(OUTPUT_PNG, "rb") as f:
            b64 = base64.b64encode(f.read())
        js = (TABLET_JS.replace("__B64__", b64)
                       .replace("__HOST__", ROBOT_INTERNAL_HOST)
                       .replace("__QIJS__", QIMESSAGING_JS))
        # wakeUp() réinitialise la webview de façon asynchrone : on attend qu'il ait fini
        # avant d'ouvrir la webview, sinon la carte injectée est effacée juste après.
        tablet.wakeUp()
        time.sleep(3.0)
        tablet.showWebview()
        time.sleep(2.0)  # laisse la webview se charger avant d'injecter le contenu
        tablet.executeJS(js)
        print("[OK] Carte affichée sur la tablette (bouton X pour fermer).")
    except Exception as e:
        print("[WARN] Erreur affichage tablette : %s" % e)


def render_and_show(navigation, tablet, gui=True, load_map=False):
    """Pipeline complet : extraction -> PNG -> tablette -> (optionnel) fenêtre PC."""
    cfg = load_config()
    map_path = cfg.get("map_path")

    if load_map and map_path:
        print("[INFO] Chargement de la carte : %s" % map_path)
        try:
            navigation.loadExploration(str(map_path))
        except Exception as e:
            print("[WARN] loadExploration : %s" % e)

    print("[INFO] Extraction de la matrice getMetricalMap()...")
    dump_map(navigation, cfg)

    py3_env = get_clean_py3_env()
    if subprocess.call([SYS_PYTHON3, RENDER_SCRIPT, "--no-gui"], env=py3_env) != 0:
        print("[ERR] Échec du rendu OpenCV.")
        return False

    if tablet is not None and os.path.exists(OUTPUT_PNG):
        show_on_tablet(tablet)

    if gui:
        print("[PC] Lancement de l'interface interactive OpenCV...")
        subprocess.call([SYS_PYTHON3, RENDER_SCRIPT], env=py3_env)
    return True


def main():
    gui = "--no-gui" not in sys.argv
    print("[INFO] Connexion à ALNavigation et ALTabletService sur %s..." % ROBOT_IP)
    try:
        navigation = ALProxy("ALNavigation", ROBOT_IP, ROBOT_PORT)
        tablet = ALProxy("ALTabletService", ROBOT_IP, ROBOT_PORT)
    except Exception as e:
        print("[ERR] Connexion impossible à Pepper : %s" % e)
        sys.exit(1)

    if not render_and_show(navigation, tablet, gui=gui, load_map=True):
        sys.exit(1)


if __name__ == "__main__":
    main()
