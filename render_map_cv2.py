#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import json
import math
import os
import sys
import cv2
import numpy as np

RAW_MAP_FILE = "/tmp/pepper_raw_map.json"
OUTPUT_PNG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pepper_map.png")
MAX_DISPLAY_SIZE = 550  # Adapte la hauteur pour afficher le bandeau supérieur sous Waybar


# Convention NAOqi getMetricalMap : l'origine (origin_x, origin_y) est le coin
# HAUT-GAUCHE de la grille. La ligne 0 correspond à y = origin_y et y diminue
# quand on descend dans l'image ; x augmente vers la droite.
def world_to_pixel(wx, wy, origin_x, origin_y, mpp, height, scale):
    px = (wx - origin_x) / mpp
    py = (origin_y - wy) / mpp
    return int(round(px * scale)), int(round(py * scale))


def pixel_to_world(ix, iy, origin_x, origin_y, mpp, height, scale):
    wx = origin_x + (ix / float(scale)) * mpp
    wy = origin_y - (iy / float(scale)) * mpp
    return wx, wy


def draw_pose_arrow(img, pt_world, origin_x, origin_y, mpp, height, scale, color, label):
    wx, wy, theta = pt_world[0], pt_world[1], pt_world[2]
    cx, cy = world_to_pixel(wx, wy, origin_x, origin_y, mpp, height, scale)

    h_img, w_img = img.shape[:2]
    # Vérifie si le point est dans le cadre visible
    if not (0 <= cx < w_img and 0 <= cy < h_img):
        print(f"[WARN] {label} ({wx:.2f}m, {wy:.2f}m) est hors cadre image ({cx}, {cy}).")
        return None

    arrow_len = 30
    end_x = int(cx + arrow_len * math.cos(theta))
    end_y = int(cy - arrow_len * math.sin(theta))

    cv2.arrowedLine(img, (cx, cy), (end_x, end_y), (0, 0, 0), 4, tipLength=0.3)
    cv2.arrowedLine(img, (cx, cy), (end_x, end_y), color, 2, tipLength=0.3)
    cv2.circle(img, (cx, cy), 7, (0, 0, 0), -1)
    cv2.circle(img, (cx, cy), 5, color, -1)

    text = f"{label} ({wx:.2f}m, {wy:.2f}m)"
    (tw, th), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, 0.5, 2)
    cv2.rectangle(img, (cx + 10, cy - th - 6), (cx + 16 + tw, cy + 6), (25, 25, 25), -1)
    cv2.putText(img, text, (cx + 13, cy), cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 2, cv2.LINE_AA)
    return (cx, cy)


def main():
    show_gui = "--no-gui" not in sys.argv

    with open(RAW_MAP_FILE, "r") as f:
        payload = json.load(f)

    mpp = float(payload["mpp"])
    width = int(payload["width"])
    height = int(payload["height"])
    origin_x = float(payload["origin_x"])
    origin_y = float(payload["origin_y"])
    raw_data = payload["data"]
    point_a = payload.get("point_a", [0.0, 0.0, 0.0])
    point_b = payload.get("point_b", [1.5, 0.0, 0.0])
    robot_pose = payload.get("robot_pose")

    print(f"[DEBUG] Grille={width}x{height}, mpp={mpp}, origin=({origin_x:.2f}, {origin_y:.2f})")

    # Stockage NAOqi (vérifié avec les lasers) : data est rangé par x -> data[xi * width + yi].
    # On transpose pour obtenir une image (lignes = y vers le bas, colonnes = x vers la droite).
    grid = np.array(raw_data, dtype=np.int16).reshape((height, width)).T
    height, width = grid.shape   # nb de cellules en y (lignes) et en x (colonnes)
    img_bgr = np.zeros((height, width, 3), dtype=np.uint8)

    # Convention NAOqi MetricalMap (valeurs observées : 0, 50, 100) :
    # 0   = Libre   -> Blanc
    # 50  = Inconnu -> Gris foncé bleuté
    # 100 = Mur     -> Rouge
    unknown_mask = (grid < 0) | (grid > 100) | (grid == 50)
    known_mask = ~unknown_mask

    # Inversion : 0 (libre) devient 255 (blanc), 100 (obstacle) devient 0 (noir)
    inv_vals = np.clip(255 - (grid * 2.55), 0, 255).astype(np.uint8)
    img_bgr[known_mask] = np.stack([inv_vals[known_mask]] * 3, axis=-1)

    # Mettre les obstacles forts (> 60) en rouge pour qu'ils ressortent nettement
    obstacle_mask = (grid >= 60) & (grid <= 100)
    img_bgr[obstacle_mask] = [40, 40, 230]

    # Fond inconnu
    img_bgr[unknown_mask] = [55, 45, 40]

    # Pas de flip : la ligne 0 de la grille NAOqi est déjà le haut de la carte (Y max).

    # Calcul automatique du facteur de zoom pour tenir dans MAX_DISPLAY_SIZE
    scale = max(1, int(MAX_DISPLAY_SIZE / max(width, height)))
    new_w, new_h = width * scale, height * scale
    canvas = cv2.resize(img_bgr, (new_w, new_h), interpolation=cv2.INTER_NEAREST)

    # Grille métrique tous les 1 mètre
    step_px = int((1.0 / mpp) * scale)
    if step_px > 10:
        for x in range(0, new_w, step_px):
            cv2.line(canvas, (x, 0), (x, new_h), (85, 75, 70), 1)
        for y in range(0, new_h, step_px):
            cv2.line(canvas, (0, y), (new_w, y), (85, 75, 70), 1)

    # Tracé des repères A, B et Pepper
    ca = draw_pose_arrow(canvas, point_a, origin_x, origin_y, mpp, height, scale, (80, 220, 40), "Point A")
    cb = draw_pose_arrow(canvas, point_b, origin_x, origin_y, mpp, height, scale, (40, 40, 255), "Point B")

    if ca and cb:
        cv2.line(canvas, ca, cb, (0, 165, 255), 2, cv2.LINE_AA)

    if robot_pose:
        draw_pose_arrow(canvas, robot_pose, origin_x, origin_y, mpp, height, scale, (255, 200, 0), "Pepper")

    # Bandeau supérieur compact
    header_h = 40
    header = np.zeros((header_h, new_w, 3), dtype=np.uint8)
    header[:] = (30, 20, 15)
    info_txt = f"SLAM Pepper | Blanc=Libre, Rouge=Mur | Clic gauche = Coords | 'q'=Quitter"
    cv2.putText(header, info_txt, (10, 26), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (240, 220, 140), 1, cv2.LINE_AA)

    final_img = np.vstack([header, canvas])
    cv2.imwrite(OUTPUT_PNG, final_img)
    print(f"[CV2] Carte sauvegardée : {OUTPUT_PNG} ({final_img.shape[1]}x{final_img.shape[0]} px)")

    if show_gui:
        win_name = "Cartographie SLAM Pepper - Polytech MEA"
        cv2.namedWindow(win_name, cv2.WINDOW_AUTOSIZE)

        def on_mouse(event, x, y, flags, param):
            if event == cv2.EVENT_LBUTTONDOWN and y > header_h:
                wx, wy = pixel_to_world(x, y - header_h, origin_x, origin_y, mpp, height, scale)
                print(f"\n[CLIC CARTE] X = {wx:.2f} m, Y = {wy:.2f} m")
                print(f"             ./env_pepper.sh python2 pepper_navigation.py --go --coords {wx:.2f} {wy:.2f} 0.0")

        cv2.setMouseCallback(win_name, on_mouse)
        cv2.imshow(win_name, final_img)

        while True:
            key = cv2.waitKey(50) & 0xFF
            if key in (27, ord("q")):
                break
            try:
                if cv2.getWindowProperty(win_name, cv2.WND_PROP_VISIBLE) < 1:
                    break
            except cv2.error:
                break

        try:
            cv2.destroyAllWindows()
        except cv2.error:
            pass


if __name__ == "__main__":
    main()