# -*- coding: utf-8 -*-
"""Suivi d'une personne par Pepper (onglet "Suivi" de la tablette, voir pepper_navigation.py).

Le suivi se fait en direct, d'après ce que voit Pepper : ni la carte ni la localisation ne servent.

Pepper choisit la personne visible la plus proche et garde la même jusqu'à l'arrêt. Il tourne
pour rester face à elle et avance pour rester à FOLLOW_DISTANCE ; il ne recule jamais.
Dès que la personne n'est plus vue, il n'avance plus : il balaie lentement du regard
autour de sa dernière position, et ne reprend que quelqu'un retrouvé près de sa dernière position.
"""
from __future__ import print_function

import math
import time

FOLLOW_DISTANCE = 1.0     # m : distance gardée avec la personne
DIST_DEADBAND = 0.15      # m : pas de déplacement pour un écart plus petit
ANGLE_DEADBAND = 0.10     # rad
MAX_SPEED = 0.35          # m/s
MAX_TURN = 0.6            # rad/s
SPEED_RAMP = 0.06         # m/s gagnés au plus à chaque cycle (le freinage est immédiat)
TURN_ONLY_ANGLE = 0.6     # rad : au-delà, Pepper tourne sur place avant d'avancer
PERIOD = 0.15             # s : durée d'un cycle
MAX_DETECTION = 2.0       # m : distance max pour choisir la personne au départ (ignore celles du fond)
CHOICE_TIME = 1.0         # s pendant lesquelles la même personne doit rester la plus proche
STALE_AFTER = 0.8         # s sans nouvelle mesure : la personne n'est plus vue
START_TIMEOUT = 20.0      # s pour trouver quelqu'un au départ
LOST_TIMEOUT = 16.0       # s pour retrouver la personne perdue
SEARCH_TURN = 0.4         # rad/s : rotation de recherche
SEARCH_SWEEP = 0.8        # rad : balayage de chaque côté de la dernière position connue
HEAD_PITCH = -0.25        # rad : tête levée vers le visage
HEAD_TOUCH_KEYS = ["Device/SubDeviceList/Head/Touch/%s/Sensor/Value" % part
                   for part in ("Front", "Middle", "Rear")]
SUBSCRIBER = "PepperFollow"
VIEW_SUBSCRIBER = "PepperFollowView"
TARGET_KEY = "PepperMap/FollowTarget"   # identifiant de la personne suivie, lu par la tablette


def _clamp(v, limit):
    return max(-limit, min(limit, v))


def follow_command(x, y, last_vx):
    """Vitesses (vx, wz) pour une personne en (x, y) dans le repère du robot."""
    angle = math.atan2(y, x)
    gap = math.hypot(x, y) - FOLLOW_DISTANCE
    wz = _clamp(1.2 * angle, MAX_TURN) if abs(angle) > ANGLE_DEADBAND else 0.0
    vx = 0.0
    if gap > DIST_DEADBAND and abs(angle) < TURN_ONLY_ANGLE:
        vx = min(MAX_SPEED, 0.6 * gap) * math.cos(angle)
        vx = min(vx, last_vx + SPEED_RAMP)
    return vx, wz


def to_world(robot, x, y):
    c, s = math.cos(robot[2]), math.sin(robot[2])
    return robot[0] + c * x - s * y, robot[1] + s * x + c * y


class PeopleReader(object):
    """Positions des personnes réellement vues. Une mesure qui ne change plus est périmée."""

    def __init__(self, memory):
        self.memory = memory
        self.last = {}      # id -> (position, date du dernier changement)

    def read(self):
        now = time.time()
        seen = {}
        for pid in self.memory.getData("PeoplePerception/PeopleList") or []:
            base = "PeoplePerception/Person/%s/" % pid
            try:
                visible = self.memory.getData(base + "IsVisible")
                pos = [float(v) for v in self.memory.getData(base + "PositionInRobotFrame")[:2]]
            except Exception:
                continue    # personne disparue entre les deux lectures
            if pid not in self.last or self.last[pid][0] != pos:
                self.last[pid] = (pos, now)
            if visible and now - self.last[pid][1] < STALE_AFTER:
                seen[pid] = pos
        return seen


def _obstacle_message(memory, robot):
    """Dit où se trouve l'obstacle qui bloque les roues. NAOqi donne sa position dans le repère
    de l'odométrie (comme getRobotPosition) : on la ramène dans celui du robot."""
    try:
        wx, wy = memory.getData("ALMotion/MoveFailed")[2][:2]
    except Exception:
        return u"Suivi : obstacle, je suis bloqué"
    dx, dy = wx - robot[0], wy - robot[1]
    c, q = math.cos(robot[2]), math.sin(robot[2])
    x, y = c * dx + q * dy, -q * dx + c * dy
    if math.hypot(x, y) > 1.0:      # ancien obstacle, sans rapport avec le blocage actuel
        return u"Suivi : obstacle, je suis bloqué"
    if abs(y) > abs(x):
        side = u"à ma gauche" if y > 0 else u"à ma droite"
    else:
        side = u"devant moi" if x > 0 else u"derrière moi"
    return u"Suivi : obstacle %s, je suis bloqué" % side


def _head_touched(memory):
    try:
        return any(memory.getListData(HEAD_TOUCH_KEYS))
    except Exception:
        return False


def open_view(motion, people):
    """Onglet Suivi ouvert : détection active et tête levée, pour voir les personnes avant le départ."""
    people.subscribe(VIEW_SUBSCRIBER, 200, 0.0)
    motion.setAngles(["HeadYaw", "HeadPitch"], [0.0, HEAD_PITCH], 0.15)


def close_view(motion, people):
    try:
        people.unsubscribe(VIEW_SUBSCRIBER)
    except Exception:
        pass                        # pas ouvert
    motion.setAngles(["HeadYaw", "HeadPitch"], [0.0, 0.0], 0.15)


def follow_person(motion, memory, people, tts, stop_event, is_plugged, info):
    """Suit une personne jusqu'à stop_event, un appui sur la tête, ou sa perte.
    info(msg) affiche un message sur la tablette. Renvoie le message de fin."""
    people.subscribe(SUBSCRIBER, 100, 0.0)
    try:
        motion.setAngles(["HeadYaw", "HeadPitch"], [0.0, HEAD_PITCH], 0.15)
        tts.post.say("Je vous suis. Touchez ma tête pour m'arrêter.")
        return _follow_loop(motion, memory, tts, stop_event, is_plugged, info)
    finally:
        # Toujours arrêter les roues en premier, même après une erreur
        for cleanup in (motion.stopMove, lambda: memory.insertData(TARGET_KEY, -1),
                        lambda: people.unsubscribe(SUBSCRIBER),
                        lambda: motion.setAngles(["HeadYaw", "HeadPitch"], [0.0, 0.0], 0.15)):
            try:
                cleanup()
            except Exception as e:
                print("[WARN] Fin du suivi : %s" % str(e).strip().replace("\n", " "))


def _follow_loop(motion, memory, tts, stop_event, is_plugged, info):
    reader = PeopleReader(memory)
    target, last_world, last_side = None, None, 1.0
    lost_since = time.time()
    sweep = []                      # directions restant à balayer pendant la recherche
    last_vx, moving = 0.0, False
    candidate, candidate_since = None, time.time()
    last_info, last_info_time = None, 0.0
    blocked_ref, blocked_since = None, None

    while True:
        now = time.time()
        if stop_event.is_set():
            return u"Suivi arrêté"
        if _head_touched(memory):
            return u"Suivi arrêté (tête touchée)"
        if is_plugged():
            return u"Suivi arrêté : Pepper branché ou trappe ouverte"

        seen = reader.read()
        robot = motion.getRobotPosition(True)

        # Choix de la personne : la plus proche au départ ; ensuite toujours la même (son
        # identifiant peut changer : on la reconnaît alors à sa dernière position connue).
        if target not in seen:
            best = None
            for pid, (x, y) in seen.items():
                if last_world is None:
                    d, limit = math.hypot(x, y), MAX_DETECTION
                else:
                    wx, wy = to_world(robot, x, y)
                    d = math.hypot(wx - last_world[0], wy - last_world[1])
                    limit = min(1.5, 0.7 + 0.3 * (now - lost_since))
                if d < limit and (best is None or d < best[0]):
                    best = (d, pid)
            if last_world is None:
                # Au départ, la personne vient d'appuyer sur la tablette : trop près, elle n'est pas
                # encore vue. On attend que la même reste la plus proche avant de la choisir.
                pid = best[1] if best else None
                if pid != candidate:
                    candidate, candidate_since = pid, now
                if now - candidate_since < CHOICE_TIME:
                    best = None
            if best:
                print("[SUIVI] Personne %s : %s" % (
                    best[1], "choisie" if last_world is None else "retrouvée"))
                target = best[1]
                memory.insertData(TARGET_KEY, int(target))

        if target in seen:
            x, y = seen[target]
            last_world, last_side = to_world(robot, x, y), (1.0 if y >= 0 else -1.0)
            lost_since = now
            sweep = [last_side * SEARCH_SWEEP, 0.0, -last_side * SEARCH_SWEEP, 0.0]
            vx, wz = follow_command(x, y, last_vx)
            msg = u"Suivi : je te suis, tu es à %.1f m" % math.hypot(x, y)
        else:
            lost = now - lost_since
            vx, wz = 0.0, 0.0
            if last_world is None:
                if lost > START_TIMEOUT:
                    return u"Suivi impossible : je ne vois personne"
                msg = u"Suivi : recule et mets-toi devant moi entre 1 et 2 m"
            else:
                if lost > LOST_TIMEOUT:
                    tts.post.say("Je vous ai perdu.")
                    return u"Suivi arrêté : personne perdue"
                msg = u"Suivi : je ne te vois plus, je te cherche"
                if lost > 1.0 and sweep:
                    # D'abord du côté où elle a disparu, puis de l'autre, puis retour en face
                    goal = math.atan2(last_world[1] - robot[1], last_world[0] - robot[0]) + sweep[0]
                    err = math.atan2(math.sin(goal - robot[2]), math.cos(goal - robot[2]))
                    if abs(err) < 0.1:
                        sweep.pop(0)
                    else:
                        wz = math.copysign(SEARCH_TURN, err)

        # Mouvement demandé mais Pepper ne bouge pas : NAOqi bloque les roues (obstacle)
        if vx > 0.1 or abs(wz) > 0.2:
            if (blocked_ref is None or abs(robot[2] - blocked_ref[2]) > 0.05 or
                    math.hypot(robot[0] - blocked_ref[0], robot[1] - blocked_ref[1]) > 0.05):
                blocked_ref, blocked_since = robot, now
            elif now - blocked_since > 1.5:
                msg = _obstacle_message(memory, robot)
        else:
            blocked_ref = None

        if stop_event.is_set():     # dernier contrôle juste avant de commander les roues
            return u"Suivi arrêté"
        if vx or wz:
            motion.move(vx, 0.0, wz)
            moving = True
        elif moving:
            motion.stopMove()
            moving = False
        last_vx = vx

        if msg != last_info and now - last_info_time > 1.0:
            info(msg)
            last_info, last_info_time = msg, now
        time.sleep(PERIOD)
