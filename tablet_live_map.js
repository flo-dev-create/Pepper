/*
 * Carte SLAM en temps réel sur la tablette de Pepper.
 *
 * Injecté par view_map.py via ALTabletService.executeJS(). La page se connecte
 * elle-même à NAOqi (QiMessaging JS servi par le robot) et interroge chaque
 * seconde ALNavigation.getMetricalMap() et getRobotPositionInMap(), puis dessine
 * la grille, le trajet et la pose de Pepper dans un <canvas>.
 *
 * Webview Android 5.1 : ES5 uniquement (pas de let/const, pas de fonctions fléchées).
 * Les marqueurs __XXX__ sont remplacés côté Python avant l'injection.
 */
(function () {
  var QIJS = '__QIJS__';
  var HOST = '__HOST__';
  var POINT_A = __POINT_A__;
  var POINT_B = __POINT_B__;
  // En exploration, NAOqi ne renvoie la nouvelle carte qu'à la fin d'explore() :
  // jusque-là getMetricalMap() redonne l'ancienne, qu'on affiche en transparence.
  var EXPLORING = __EXPLORING__;
  var POLL_MS = 1000;
  var HEADER_H = 56;

  // Arrête une éventuelle instance précédente (réinjection de la page).
  if (window.__pepperLiveMap) { window.__pepperLiveMap.stop(); }

  var running = true;
  var nav = null, tabletSvc = null;
  var lastMap = null, lastPose = null, trail = [];
  var lastUpdate = null, statusMsg = 'Connexion à Pepper...';
  var staleSig = null, stale = false;   // signature de l'ancienne carte (mode exploration)

  // ---------- Mise en page ----------
  var b = document.body;
  b.innerHTML = '';
  b.style.cssText = 'margin:0;background:#1e140f;overflow:hidden;font-family:sans-serif';

  var header = document.createElement('div');
  header.style.cssText = 'position:fixed;left:0;right:0;top:0;height:' + HEADER_H + 'px;' +
      'background:#0f141e;color:#8cdcf0;font-size:22px;line-height:' + HEADER_H + 'px;padding-left:20px;' +
      'white-space:nowrap;overflow:hidden';
  b.appendChild(header);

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
    var txt = 'Carte SLAM en direct';
    if (t) { txt += ' · ' + t; }
    if (lastPose) {
      txt += ' · Pepper (' + lastPose[0].toFixed(2) + ' m, ' + lastPose[1].toFixed(2) + ' m)';
    }
    if (stale) { txt += ' · exploration : carte mise à jour à la fin'; }
    if (statusMsg) { txt += ' · ' + statusMsg; }
    header.textContent = txt;
  }

  function fillGrid(m) {
    var w = m.w, h = m.h, data = m.data;
    grid.width = w; grid.height = h;
    var img = gctx.createImageData(w, h);
    var px = img.data;
    for (var i = 0; i < w * h; i++) {
      var v = data[i], r, g, bl;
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
    var m = lastMap;
    if (!m) { return; }

    var scale = Math.min(canvas.width / m.w, canvas.height / m.h);
    var offX = (canvas.width - m.w * scale) / 2;
    var offY = (canvas.height - m.h * scale) / 2;

    ctx.imageSmoothingEnabled = false;
    ctx.webkitImageSmoothingEnabled = false;
    ctx.globalAlpha = stale ? 0.3 : 1.0;
    ctx.drawImage(grid, offX, offY, m.w * scale, m.h * scale);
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
      for (var gx = offX; gx <= offX + m.w * scale + 0.5; gx += step) {
        ctx.beginPath(); ctx.moveTo(gx, offY); ctx.lineTo(gx, offY + m.h * scale); ctx.stroke();
      }
      for (var gy = offY; gy <= offY + m.h * scale + 0.5; gy += step) {
        ctx.beginPath(); ctx.moveTo(offX, gy); ctx.lineTo(offX + m.w * scale, gy); ctx.stroke();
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

    marker(POINT_A, '#50dc28', 'A');
    marker(POINT_B, '#ff3c3c', 'B');
    if (lastPose) { marker(lastPose, '#00c8ff', 'Pepper'); }
  }

  // ---------- Interrogation de NAOqi ----------
  function onMap(r) {
    // r = [mpp, width, height, [origin_x, origin_y], data]
    lastMap = { mpp: r[0], w: r[1], h: r[2], ox: r[3][0], oy: r[3][1], data: r[4] };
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
    var p = r[0];
    lastPose = p;
    var last = trail.length ? trail[trail.length - 1] : null;
    if (!last || Math.abs(last[0] - p[0]) > 0.03 || Math.abs(last[1] - p[1]) > 0.03) {
      trail.push([p[0], p[1]]);
      if (trail.length > 2000) { trail.shift(); }
    }
  }

  function poll() {
    if (!running) { return; }
    var pending = 2;
    function done() {
      pending--;
      if (pending === 0) {
        lastUpdate = new Date();
        draw();
        if (running) { setTimeout(poll, POLL_MS); }
      }
    }
    nav.getMetricalMap().then(function (r) { onMap(r); statusMsg = ''; done(); },
                              function (e) { statusMsg = 'pas de carte'; done(); });
    nav.getRobotPositionInMap().then(function (r) { onPose(r); done(); },
                                     function (e) { done(); });
  }

  function connect() {
    QiSession(function (session) {
      session.service('ALTabletService').then(function (t) { tabletSvc = t; });
      session.service('ALNavigation').then(function (n) {
        nav = n; statusMsg = ''; poll();
      }, function () { statusMsg = 'ALNavigation indisponible'; draw(); });
    }, function () {
      statusMsg = 'connexion perdue'; draw();
    }, HOST);
  }

  function stop() { running = false; }

  function countKnown(data) {   // nb de cellules libres / obstacles (diagnostic)
    var free = 0, occ = 0;
    for (var i = 0; i < data.length; i++) {
      if (data[i] === 0) { free++; } else if (data[i] === 100) { occ++; }
    }
    return [free, occ];
  }

  btn.onclick = function () {
    btn.style.background = 'rgba(120,20,20,0.9)';
    stop();
    if (tabletSvc) { tabletSvc.hideWebview(); } else { b.innerHTML = ''; }
  };

  // state() : diagnostic lisible depuis le PC via executeJS + ALTabletBinding.raiseEvent
  window.__pepperLiveMap = {
    stop: stop,
    state: function () {
      return {
        running: running, connected: !!nav, status: statusMsg, stale: stale,
        updated: lastUpdate ? lastUpdate.getTime() : null,
        map: lastMap ? [lastMap.w, lastMap.h, lastMap.ox, lastMap.oy] : null,
        known: lastMap ? countKnown(lastMap.data) : null,
        pose: lastPose, trail: trail.length
      };
    }
  };
  window.onresize = resize;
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
