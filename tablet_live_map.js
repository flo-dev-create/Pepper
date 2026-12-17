/*
 * Carte SLAM en temps réel sur la tablette de Pepper.
 *
 * Injecté par view_map.py via ALTabletService.executeJS(). La page se connecte
 * elle-même à NAOqi (QiMessaging JS servi par le robot) et interroge chaque
 * seconde ALNavigation.getMetricalMap() et getRobotPositionInMap(), puis dessine
 * la grille, le trajet et la pose de Pepper dans un <canvas>.
 *
 * Un appui sur la carte définit la cible B (publiée dans ALMemory sous
 * "PepperMap/Target" pour que pepper_navigation.py --tablet l'enregistre) ;
 * le bouton "Aller ici" envoie la cible à --tablet (commande "go"), "Stop" arrête le robot.
 * "Rescan" (double appui) envoie une commande à pepper_navigation.py --tablet via
 * l'événement ALMemory "PepperMap/Command" ; le script répond via setBusy / setInfo / navDone.
 *
 * Deux onglets : "Carte" (ci-dessus) et "Suivi" (suivi d'une personne). Le suivi n'utilise pas la
 * carte : il affiche en direct les personnes vues par Pepper (ALPeoplePerception, via ALMemory).
 * L'ouverture de l'onglet envoie "follow_open" (le script active la détection), sa fermeture
 * "follow_close" ; "Me suivre" envoie "follow", et le script répond par followDone.
 *
 * Webview Android 5.1 : ES5 uniquement (pas de let/const, pas de fonctions fléchées).
 * Les marqueurs __XXX__ sont remplacés côté Python avant l'injection.
 */
(function () {
  var QIJS = '__QIJS__';
  var HOST = '__HOST__';
  var CLOSE_URL = '__CLOSE_URL__';   // page affichée quand on ferme la carte
  var POINT_B = __POINT_B__;
  // En exploration, NAOqi ne renvoie la nouvelle carte qu'à la fin d'explore() :
  // jusque-là getMetricalMap() redonne l'ancienne, qu'on affiche en transparence.
  var EXPLORING = __EXPLORING__;
  var POLL_MS = 1000;
  var HEADER_H = 56;

  // Arrête une éventuelle instance précédente (réinjection de la page).
  if (window.__pepperLiveMap) { window.__pepperLiveMap.stop(); }

  var running = true;
  var nav = null, memory = null, motion = null;
  var geo = null;            // géométrie du dernier dessin (pour convertir un appui en mètres)
  var moving = false;        // navigation vers la cible en cours
  var following = false;     // suivi d'une personne en cours (moving est vrai aussi)
  var view = 'map';          // onglet affiché : 'map' ou 'follow'
  var seen = {};             // personnes vues : id -> {x, y, t} (repère du robot, en mètres)
  var followId = -1;         // personne suivie par le script (-1 : aucune)
  var targetChosen = false;  // une cible a été choisie sur la tablette
  var localized = false;     // la localisation tourne (lancée par pepper_navigation.py --tablet)
  var busy = false;          // une commande (rescan) est en cours côté script
  var scriptReady = false;   // pepper_navigation.py --tablet est à l'écoute des commandes
  // Battement de cœur : --tablet réécrit "PepperMap/ScriptAlive" chaque seconde dans ALMemory.
  var lastAlive = null, aliveMisses = 99;
  var navMsg = '';           // message de navigation affiché dans le bandeau
  var lastMap = null, lastPose = null, trail = [];
  var lastUpdate = null, statusMsg = 'Connexion à Pepper...';
  var staleSig = null, stale = false;   // signature de l'ancienne carte (mode exploration)

  // ---------- Mise en page ----------
  var b = document.body;
  b.innerHTML = '';
  b.style.cssText = 'margin:0;background:#1e140f;overflow:hidden;font-family:sans-serif';

  var header = document.createElement('div');
  header.style.cssText = 'position:fixed;left:0;right:0;top:0;height:' + HEADER_H + 'px;' +
      'background:#0f141e;color:#8cdcf0;font-size:22px;line-height:' + HEADER_H + 'px;padding-left:340px;' +
      'white-space:nowrap;overflow:hidden';
  b.appendChild(header);

  function tabButton(label, left) {
    var d = document.createElement('div');
    d.textContent = label;
    d.style.cssText = 'position:fixed;top:0;left:' + left + 'px;width:160px;height:' + HEADER_H + 'px;' +
        'font:bold 24px/' + HEADER_H + 'px sans-serif;text-align:center;z-index:9999';
    b.appendChild(d);
    return d;
  }
  var mapTab = tabButton('Carte', 0), followTab = tabButton('Suivi', 160);

  var canvas = document.createElement('canvas');
  canvas.style.cssText = 'position:fixed;left:0;top:' + HEADER_H + 'px';
  b.appendChild(canvas);
  var ctx = canvas.getContext('2d');

  var grid = document.createElement('canvas');   // grille à 1 px par cellule
  var gctx = grid.getContext('2d');

  var btn = document.createElement('div');
  btn.innerHTML = '&#10005;';
  btn.style.cssText = 'position:fixed;top:' + (HEADER_H + 16) + 'px;right:16px;width:72px;height:72px;' +
      'border-radius:36px;background:rgba(220,40,40,0.9);color:#fff;font:bold 40px/72px sans-serif;' +
      'text-align:center;box-shadow:0 2px 8px rgba(0,0,0,.6);z-index:9999';
  b.appendChild(btn);

  function bigButton(label, bg) {
    var d = document.createElement('div');
    d.textContent = label;
    d.style.cssText = 'position:fixed;bottom:24px;left:50%;width:280px;margin-left:-140px;height:84px;' +
        'border-radius:42px;background:' + bg + ';color:#fff;font:bold 34px/84px sans-serif;' +
        'text-align:center;box-shadow:0 2px 10px rgba(0,0,0,.6);z-index:9999;display:none';
    b.appendChild(d);
    return d;
  }
  function sideButton(label, top, bg) {
    var d = document.createElement('div');
    d.textContent = label;
    d.style.cssText = 'position:fixed;top:' + top + 'px;left:16px;width:190px;height:64px;' +
        'border-radius:32px;background:' + bg + ';color:#fff;font:bold 26px/64px sans-serif;' +
        'text-align:center;box-shadow:0 2px 8px rgba(0,0,0,.6);z-index:9999;display:none';
    b.appendChild(d);
    return d;
  }
  var rescanBtn = sideButton('Rescan', HEADER_H + 16, 'rgba(60,110,200,0.95)');
  var followBtn = bigButton('Me suivre', 'rgba(150,80,190,0.95)');
  var goBtn = bigButton('Aller ici', 'rgba(40,170,60,0.95)');
  var stopBtn = bigButton('Stop', 'rgba(220,40,40,0.95)');

  // Messages de l'onglet Suivi (état du suivi, puis ce que Pepper voit)
  var followText = document.createElement('div');
  followText.style.cssText = 'position:fixed;left:24px;top:' + (HEADER_H + 24) + 'px;width:340px;' +
      'color:#fff;font:bold 30px/40px sans-serif;white-space:pre-line;display:none';
  b.appendChild(followText);

  function resize() {
    canvas.width = window.innerWidth;
    canvas.height = window.innerHeight - HEADER_H;
    draw();
  }

  // ---------- Dessin ----------
  function pad(n) { return (n < 10 ? '0' : '') + n; }

  function updateHeader() {
    var t = '';
    if (lastUpdate) {
      t = pad(lastUpdate.getHours()) + ':' + pad(lastUpdate.getMinutes()) + ':' + pad(lastUpdate.getSeconds());
    }
    if (view === 'follow') {
      header.textContent = 'Suivi d\'une personne en direct' +
          (nav && !scriptReady && aliveMisses >= 4 ? ' · --tablet arrêté' : '') +
          (statusMsg ? ' · ' + statusMsg : '');
      return;
    }
    var txt = 'En direct';
    if (t) { txt += ' · ' + t; }
    if (lastPose) {
      txt += ' · Pepper (' + lastPose[0].toFixed(2) + ' m, ' + lastPose[1].toFixed(2) + ' m)';
    }
    if (stale) { txt += ' · exploration : carte mise à jour à la fin'; }
    if (!localized && !EXPLORING && nav) { txt += ' · Pepper non localisé : lance --tablet'; }
    else if (!scriptReady && nav && memory && aliveMisses >= 4) { txt += ' · --tablet arrêté'; }
    if (navMsg) { txt += ' · ' + navMsg; }
    if (statusMsg) { txt += ' · ' + statusMsg; }
    header.textContent = txt;
  }

  // Stockage NAOqi (vérifié avec les lasers) : la grille est rangée par x, pas par ligne
  // d'image -> valeur de la cellule (xi, yi) = data[xi * width + yi], avec
  // xi = (x - origin_x) / mpp (vers la droite) et yi = (origin_y - y) / mpp (vers le bas).
  function cellValue(m, xi, yi) { return m.data[xi * m.w + yi]; }

  function fillGrid(m) {
    var nx = m.nx, ny = m.ny;
    grid.width = nx; grid.height = ny;
    var img = gctx.createImageData(nx, ny);
    var px = img.data;
    for (var i = 0; i < nx * ny; i++) {
      var xi = i % nx, yi = Math.floor(i / nx);       // pixel (colonne xi, ligne yi)
      var v = cellValue(m, xi, yi), r, g, bl;
      if (v === 50 || v < 0 || v > 100) { r = 40; g = 45; bl = 55; }        // inconnu
      else if (v >= 60) { r = 230; g = 40; bl = 40; }                         // obstacle
      else { var c = Math.round(255 - v * 2.55); r = c; g = c; bl = c; }      // libre
      var k = i * 4;
      px[k] = r; px[k + 1] = g; px[k + 2] = bl; px[k + 3] = 255;
    }
    gctx.putImageData(img, 0, 0);
  }

  function draw() {
    updateHeader();
    ctx.fillStyle = '#1e140f';
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    if (view === 'follow') { drawFollow(); return; }
    var m = lastMap;
    if (!m) { return; }

    var scale = Math.min(canvas.width / m.nx, canvas.height / m.ny);
    var offX = (canvas.width - m.nx * scale) / 2;
    var offY = (canvas.height - m.ny * scale) / 2;
    geo = { scale: scale, offX: offX, offY: offY, m: m };

    ctx.imageSmoothingEnabled = false;
    ctx.webkitImageSmoothingEnabled = false;
    ctx.globalAlpha = stale ? 0.3 : 1.0;
    ctx.drawImage(grid, offX, offY, m.nx * scale, m.ny * scale);
    ctx.globalAlpha = 1.0;

    // Origine NAOqi = coin haut-gauche : x vers la droite, y vers le haut.
    function toPx(x, y) {
      return [offX + (x - m.ox) / m.mpp * scale, offY + (m.oy - y) / m.mpp * scale];
    }

    // Quadrillage tous les mètres
    ctx.strokeStyle = 'rgba(140,150,170,0.35)';
    ctx.lineWidth = 1;
    var step = scale / m.mpp;
    if (step > 12) {
      for (var gx = offX; gx <= offX + m.nx * scale + 0.5; gx += step) {
        ctx.beginPath(); ctx.moveTo(gx, offY); ctx.lineTo(gx, offY + m.ny * scale); ctx.stroke();
      }
      for (var gy = offY; gy <= offY + m.ny * scale + 0.5; gy += step) {
        ctx.beginPath(); ctx.moveTo(offX, gy); ctx.lineTo(offX + m.nx * scale, gy); ctx.stroke();
      }
    }

    // Trajet parcouru
    if (trail.length > 1) {
      ctx.strokeStyle = 'rgba(255,200,0,0.8)';
      ctx.lineWidth = 3;
      ctx.beginPath();
      for (var i = 0; i < trail.length; i++) {
        var p = toPx(trail[i][0], trail[i][1]);
        if (i === 0) { ctx.moveTo(p[0], p[1]); } else { ctx.lineTo(p[0], p[1]); }
      }
      ctx.stroke();
    }

    function marker(pose, color, label) {
      var p = toPx(pose[0], pose[1]);
      var th = pose[2] || 0;
      var len = 34;
      var ex = p[0] + len * Math.cos(th), ey = p[1] - len * Math.sin(th);
      ctx.lineCap = 'round';
      ctx.strokeStyle = '#000'; ctx.lineWidth = 8;
      ctx.beginPath(); ctx.moveTo(p[0], p[1]); ctx.lineTo(ex, ey); ctx.stroke();
      ctx.strokeStyle = color; ctx.lineWidth = 4;
      ctx.beginPath(); ctx.moveTo(p[0], p[1]); ctx.lineTo(ex, ey); ctx.stroke();
      ctx.fillStyle = '#000';
      ctx.beginPath(); ctx.arc(p[0], p[1], 11, 0, 2 * Math.PI); ctx.fill();
      ctx.fillStyle = color;
      ctx.beginPath(); ctx.arc(p[0], p[1], 8, 0, 2 * Math.PI); ctx.fill();
      ctx.font = 'bold 20px sans-serif';
      var tw = ctx.measureText(label).width;
      ctx.fillStyle = 'rgba(20,20,20,0.85)';
      ctx.fillRect(p[0] + 14, p[1] - 30, tw + 12, 26);
      ctx.fillStyle = color;
      ctx.fillText(label, p[0] + 20, p[1] - 10);
    }

    marker(POINT_B, '#ff3c3c', 'B');
    if (lastPose) { marker(lastPose, '#00c8ff', 'Pepper'); }
  }

  // ---------- Onglet Suivi ----------
  // Vue de dessus dans le sens de la personne face à la tablette : Pepper en haut, la personne
  // en dessous, et la gauche de Pepper (y > 0) à droite de l'écran.
  var KEEP_M = 1.0, CHOICE_M = 2.0, RANGE_M = 3.2, HALF_FOV = 0.48;   // voir person_follow.py

  function visiblePeople() {
    var now = Date.now(), list = [];
    for (var id in seen) {
      if (now - seen[id].t < 1200) {
        list.push({ id: +id, x: seen[id].x, y: seen[id].y,
                    d: Math.sqrt(seen[id].x * seen[id].x + seen[id].y * seen[id].y) });
      }
    }
    return list.sort(function (p, q) { return p.d - q.d; });
  }

  function drawFollow() {
    var cx = canvas.width / 2, cy = 50;
    var scale = (canvas.height - cy - 150) / RANGE_M;
    function arc(r, color, label) {
      ctx.strokeStyle = color; ctx.lineWidth = 2;
      ctx.beginPath(); ctx.arc(cx, cy, r * scale, Math.PI / 2 - HALF_FOV * 1.5, Math.PI / 2 + HALF_FOV * 1.5);
      ctx.stroke();
      ctx.fillStyle = color; ctx.font = '20px sans-serif';
      ctx.fillText(label, cx + Math.sin(HALF_FOV * 1.5) * r * scale + 10, cy + Math.cos(HALF_FOV * 1.5) * r * scale);
    }
    ctx.fillStyle = 'rgba(140,220,240,0.12)';            // champ de vision
    ctx.beginPath(); ctx.moveTo(cx, cy);
    ctx.arc(cx, cy, RANGE_M * scale, Math.PI / 2 - HALF_FOV, Math.PI / 2 + HALF_FOV);
    ctx.closePath(); ctx.fill();
    arc(KEEP_M, 'rgba(90,220,120,0.9)', '1 m : distance gardée');
    arc(CHOICE_M, 'rgba(255,200,0,0.8)', '2 m : limite au départ');

    function dot(x, y, r, color, label) {
      ctx.fillStyle = '#000'; ctx.beginPath(); ctx.arc(x, y, r + 3, 0, 2 * Math.PI); ctx.fill();
      ctx.fillStyle = color; ctx.beginPath(); ctx.arc(x, y, r, 0, 2 * Math.PI); ctx.fill();
      ctx.font = 'bold 24px sans-serif'; ctx.fillText(label, x + r + 10, y + 8);
    }
    dot(cx, cy, 18, '#00c8ff', 'Pepper');
    var people = visiblePeople();
    for (var i = people.length - 1; i >= 0; i--) {
      var p = people[i], on = following && p.id === followId;
      dot(cx + p.y * scale, cy + p.x * scale, on ? 24 : 16, on ? '#c46cf0' : '#b8bcc6',
          (on ? 'Suivi · ' : '') + p.d.toFixed(1) + ' m');
    }

    var see;
    if (!scriptReady) { see = 'Lance pepper_navigation.py --tablet'; }
    else if (!people.length) { see = 'Je ne vois personne : mets-toi devant moi, entre 1 et 2 m.'; }
    else if (people[0].d > CHOICE_M) { see = 'Personne à ' + people[0].d.toFixed(1) + ' m : approche-toi.'; }
    else { see = 'Je te vois, à ' + people[0].d.toFixed(1) + ' m.'; }
    var status = navMsg.replace(/^Suivi : /, '');
    status = status.charAt(0).toUpperCase() + status.slice(1);
    followText.textContent = following ? status : see + (status ? '\n\n' + status : '');
  }

  function pollPeople() {
    if (!running || view !== 'follow') { return; }
    function again() { if (running && view === 'follow') { draw(); setTimeout(pollPeople, 250); } }
    if (!memory) { setTimeout(pollPeople, 500); return; }
    memory.getData('PeoplePerception/PeopleList').then(function (ids) {
      ids = ids || [];
      var keys = ['PepperMap/FollowTarget'];
      for (var i = 0; i < ids.length; i++) {
        keys.push('PeoplePerception/Person/' + ids[i] + '/IsVisible');
        keys.push('PeoplePerception/Person/' + ids[i] + '/PositionInRobotFrame');
      }
      memory.getListData(keys).then(function (v) {
        followId = typeof v[0] === 'number' ? v[0] : -1;
        var next = {};
        for (var i = 0; i < ids.length; i++) {
          var pos = v[2 + 2 * i], old = seen[ids[i]];
          if (!v[1 + 2 * i] || !pos) { continue; }
          // Une position qui ne change plus n'est plus mesurée : on garde l'ancienne date
          next[ids[i]] = { x: pos[0], y: pos[1],
                           t: (old && old.x === pos[0] && old.y === pos[1]) ? old.t : Date.now() };
        }
        seen = next; again();
      }, again);
    }, again);
  }

  function setView(v) {
    if (v === view || moving || busy) { return; }   // pas de changement d'onglet en mouvement
    view = v; navMsg = ''; seen = {};
    sendCommand(v === 'follow' ? 'follow_open' : 'follow_close');
    updateButtons(); draw();
    if (v === 'follow') { pollPeople(); }
  }
  mapTab.onclick = function () { setView('map'); };
  followTab.onclick = function () { setView('follow'); };

  // ---------- Interrogation de NAOqi ----------
  function onMap(r) {
    // r = [mpp, width, height, [origin_x, origin_y], data]
    lastMap = { mpp: r[0], w: r[1], h: r[2], ox: r[3][0], oy: r[3][1], data: r[4] };
    lastMap.nx = lastMap.h;   // nb de cellules en x (data rangé par x : xi * width + yi)
    lastMap.ny = lastMap.w;   // nb de cellules en y
    if (EXPLORING) {
      var k = countKnown(lastMap.data);
      var sig = [lastMap.w, lastMap.h, lastMap.ox, lastMap.oy, k[0], k[1]].join(',');
      if (staleSig === null) { staleSig = sig; }
      stale = (sig === staleSig);
      if (!stale) { EXPLORING = false; }   // nouvelle carte reçue : affichage normal
    }
    fillGrid(lastMap);
  }

  function onPose(r) {
    if (!r || !r[0] || r[0].length !== 3) { return; }
    localized = true;
    var p = r[0];
    lastPose = p;
    var last = trail.length ? trail[trail.length - 1] : null;
    if (!last || Math.abs(last[0] - p[0]) > 0.03 || Math.abs(last[1] - p[1]) > 0.03) {
      trail.push([p[0], p[1]]);
      if (trail.length > 2000) { trail.shift(); }
    }
  }

  function onAlive(v) {
    if (v !== null && v !== undefined && v !== lastAlive) { lastAlive = v; aliveMisses = 0; }
    else { aliveMisses++; }
    var ready = aliveMisses < 4;
    // Script coupé pendant un suivi : plus personne ne pilote les roues, la page les arrête elle-même.
    if (following && aliveMisses >= 3) { stopWheels(); }
    if (!ready && (busy || moving)) {
      busy = false; moving = false; following = false; navMsg = 'Pas de réponse : lance pepper_navigation.py --tablet';
    }
    if (ready !== scriptReady) { scriptReady = ready; }
    updateButtons();
  }

  function poll() {
    if (!running) { return; }
    var pending = 3;
    function done() {
      pending--;
      if (pending === 0) {
        lastUpdate = new Date();
        draw();
        if (running) { setTimeout(poll, POLL_MS); }
      }
    }
    if (view === 'follow') {   // l'onglet Suivi n'utilise ni la carte ni la localisation
      pending = 1;
      if (!memory) { done(); return; }
      memory.getData('PepperMap/ScriptAlive').then(function (v) { onAlive(v); done(); },
                                                   function () { onAlive(null); done(); });
      return;
    }
    nav.getMetricalMap().then(function (r) { onMap(r); statusMsg = ''; done(); },
                              function (e) { statusMsg = 'pas de carte'; done(); });
    if (memory) {
      memory.getData('PepperMap/ScriptAlive').then(function (v) { onAlive(v); done(); },
                                                   function () { onAlive(null); done(); });
    } else { done(); }
    nav.getRobotPositionInMap().then(function (r) { onPose(r); updateButtons(); done(); },
                                     function (e) {
                                       // "The robot is not localized" : pas de pose fiable, pas de navigation
                                       localized = false; lastPose = null; updateButtons(); done();
                                     });
  }

  function connect() {
    QiSession(function (session) {
      session.service('ALMemory').then(function (mem) { memory = mem; });
      session.service('ALMotion').then(function (m) { motion = m; });
      session.service('ALNavigation').then(function (n) {
        nav = n; statusMsg = ''; poll();
      }, function () { statusMsg = 'ALNavigation indisponible'; draw(); });
    }, function () {
      statusMsg = 'connexion perdue'; draw();
    }, HOST);
  }

  function stop() { running = false; }

  // ---------- Choix de la cible et navigation ----------
  function updateButtons() {
    var onMap = view === 'map', idle = scriptReady && !moving && !busy;
    mapTab.style.background = onMap ? '#2f6fb0' : '#1a2233'; mapTab.style.color = onMap ? '#fff' : '#8a94a6';
    followTab.style.background = onMap ? '#1a2233' : '#8a4fb0'; followTab.style.color = onMap ? '#8a94a6' : '#fff';
    followText.style.display = onMap ? 'none' : 'block';
    goBtn.style.display = (onMap && !moving && !busy && targetChosen && localized && scriptReady) ? 'block' : 'none';
    // Rescan : seulement si le script --tablet écoute (battement de cœur reçu)
    rescanBtn.style.display = (onMap && idle) ? 'block' : 'none';
    followBtn.style.display = (!onMap && idle && motion) ? 'block' : 'none';
    stopBtn.style.display = moving ? 'block' : 'none';
  }

  canvas.onclick = function (ev) {
    if (view !== 'map' || !geo || moving || stale || busy) { return; }
    var r = canvas.getBoundingClientRect();
    var cx = ev.clientX - r.left, cy = ev.clientY - r.top;
    var m = geo.m;
    var gx = (cx - geo.offX) / geo.scale, gy = (cy - geo.offY) / geo.scale;   // en cellules
    if (gx < 0 || gy < 0 || gx >= m.nx || gy >= m.ny) { return; }             // hors carte
    var x = m.ox + gx * m.mpp, y = m.oy - gy * m.mpp;
    POINT_B = [x, y, 0.0];
    var cell = cellValue(m, Math.floor(gx), Math.floor(gy));
    navMsg = 'Cible (' + x.toFixed(2) + ' m, ' + y.toFixed(2) + ' m)' +
             (cell >= 60 && cell <= 100 ? ' : obstacle !' : (cell === 50 ? ' : zone inconnue' : ''));
    targetChosen = true;
    if (memory) { memory.raiseEvent('PepperMap/Target', POINT_B); }
    updateButtons();
    draw();
  };

  // "Aller ici" : la cible est envoyée à pepper_navigation.py --tablet, qui appelle
  // navigateToInMap depuis Python. (Appelé directement depuis ce JS, NAOqi recevait la liste
  // [x, y] mal convertie en [f] et partait toujours vers (0, 0).) Le script répond par navDone().
  goBtn.onclick = function () {
    if (!nav || moving || !scriptReady) { return; }
    moving = true;
    navMsg = 'En route vers (' + POINT_B[0].toFixed(2) + ', ' + POINT_B[1].toFixed(2) + ')...';
    updateButtons(); draw();
    sendCommand(['go', POINT_B[0], POINT_B[1]]);
  };

  // ---------- Commandes vers pepper_navigation.py --tablet ----------
  function sendCommand(cmd) {
    if (memory) { memory.raiseEvent('PepperMap/Command', cmd); }
  }

  // Double appui : le 1er arme le bouton ("Confirmer ?"), le 2e dans les 4 s envoie la commande.
  function confirmButton(btnEl, label, onConfirm) {
    var armed = null;
    btnEl.onclick = function () {
      if (armed) {
        clearTimeout(armed); armed = null; btnEl.textContent = label;
        onConfirm();
      } else {
        btnEl.textContent = 'Confirmer ?';
        armed = setTimeout(function () { armed = null; btnEl.textContent = label; }, 4000);
      }
    };
  }
  confirmButton(rescanBtn, 'Rescan', function () {
    navMsg = 'Rescan demandé...'; busy = true; updateButtons(); draw();
    sendCommand('rescan');
  });

  function stopWheels() { if (motion) { motion.stopMove(); } }

  followBtn.onclick = function () {
    if (moving || busy || !scriptReady || !motion) { return; }
    moving = true; following = true; followId = -1;
    navMsg = 'Suivi : démarrage...';
    updateButtons(); draw();
    sendCommand('follow');
  };

  stopBtn.onclick = function () {
    sendCommand('stop');   // interrompt la boucle d'étapes du script (sinon il repartirait)
    if (following) { stopWheels(); } else if (nav) { nav.stopNavigateTo(); }
    navMsg = 'Arrêt demandé';
    draw();
  };

  function countKnown(data) {   // nb de cellules libres / obstacles (diagnostic)
    var free = 0, occ = 0;
    for (var i = 0; i < data.length; i++) {
      if (data[i] === 0) { free++; } else if (data[i] === 100) { occ++; }
    }
    return [free, occ];
  }

  btn.onclick = function () {
    btn.style.background = 'rgba(120,20,20,0.9)';
    if (following) { stopWheels(); }
    if (moving) { sendCommand('stop'); if (nav) { nav.stopNavigateTo(); } }
    if (view === 'follow') { sendCommand('follow_close'); }
    stop();
    // Retour à la page web du robot (paramètres de Pepper) servie par son serveur interne
    window.location.href = CLOSE_URL;
  };

  // state() : diagnostic lisible depuis le PC via executeJS + ALTabletBinding.raiseEvent
  window.__pepperLiveMap = {
    stop: stop,
    // Appels faits par pepper_navigation.py --tablet (ALTabletService.executeJS)
    setInfo: function (msg) { navMsg = msg; draw(); },
    setBusy: function (on) { busy = !!on; updateButtons(); draw(); },
    navDone: function (code, msg) {   // fin du trajet lancé par "Aller ici" (code 0 = atteinte)
      moving = false;
      if (code === 0) { targetChosen = false; }
      navMsg = msg || ((code === 0) ? 'Arrivé à la cible' : 'Cible non atteinte (code ' + code + ')');
      updateButtons(); draw();
    },
    followDone: function (msg) { moving = false; following = false; navMsg = msg; updateButtons(); draw(); },
    setExploring: function () {   // nouvelle exploration : ancienne carte en transparence, trajet effacé
      EXPLORING = true; staleSig = null; stale = false; trail = []; targetChosen = false;
      updateButtons(); draw();
    },
    state: function () {
      return {
        running: running, view: view, people: visiblePeople(), connected: !!nav, status: statusMsg, stale: stale,
        updated: lastUpdate ? lastUpdate.getTime() : null,
        map: lastMap ? [lastMap.w, lastMap.h, lastMap.ox, lastMap.oy] : null,
        known: lastMap ? countKnown(lastMap.data) : null,
        pose: lastPose, trail: trail.length,
        target: POINT_B, moving: moving, following: following, localized: localized, busy: busy, scriptReady: scriptReady,
        navMsg: navMsg, geo: geo ? [geo.scale, geo.offX, geo.offY] : null
      };
    }
  };
  window.onresize = resize;
  updateButtons();
  resize();

  if (typeof QiSession === 'function') {
    connect();
  } else {
    var s = document.createElement('script');
    s.src = QIJS;
    s.onload = connect;
    s.onerror = function () { statusMsg = 'QiMessaging introuvable'; draw(); };
    document.head.appendChild(s);
  }
})();
