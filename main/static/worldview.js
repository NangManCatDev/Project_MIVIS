/**
 * JARVIS — WORLD VIEW: 점으로 그린 회전 지구 (GLOBAL NETWORK MAP)
 *
 * WebGL 없이 Canvas 2D 로 렌더한다(이 PC는 GPU WebGL 이 disabled 라 software 폴백 →
 * 상시 렌더에 부적합). 육지 좌표(window.JARVIS_LANDDOTS, landdots.js)를 단위구면 점으로
 * 바꿔 Y축 회전 + X축 기울기 후 정사영. 앞면 점만 깊이별 투명도로 찍고, 네트워크 엔드포인트
 * 마커(+아크)를 올린다.
 */
'use strict';

(function () {
    var DEG = Math.PI / 180;

    // 네트워크 엔드포인트 — [0]이 주 엔드포인트(좌표 표시)
    var ENDPOINTS = [
        { name: 'SEOUL',     lat: 37.5665, lon: 126.9780 },
        { name: 'TOKYO',     lat: 35.68,   lon: 139.69 },
        { name: 'SINGAPORE', lat: 1.35,    lon: 103.82 },
        { name: 'FRANKFURT', lat: 50.11,   lon: 8.68 },
        { name: 'SF',        lat: 37.77,   lon: -122.42 },
        { name: 'NEW YORK',  lat: 40.71,   lon: -74.01 },
    ];

    function $(id) { return document.getElementById(id); }
    function toXYZ(lat, lon) {
        var a = lat * DEG, b = lon * DEG, ca = Math.cos(a);
        return [ca * Math.cos(b), Math.sin(a), ca * Math.sin(b)];
    }

    function init() {
        var canvas = $('worldview-canvas');
        if (!canvas) return;
        var ctx = canvas.getContext('2d');
        if (!ctx) return;

        var dots = (window.JARVIS_LANDDOTS || []).map(function (d) { return toXYZ(d[0], d[1]); });
        var eps = ENDPOINTS.map(function (e) { return toXYZ(e.lat, e.lon); });

        var ll = $('worldview-ll');
        if (ll) ll.textContent = ENDPOINTS[0].lat.toFixed(4) + ', ' + ENDPOINTS[0].lon.toFixed(4);

        var TILT = 20 * DEG, cosT = Math.cos(TILT), sinT = Math.sin(TILT);   // 북극이 앞-위로 (자연스러운 시점)
        var dpr = Math.max(1, Math.min(2, window.devicePixelRatio || 1));
        var W = 0, H = 0, R = 0, cx = 0, cy = 0;

        function resize() {
            var box = canvas.parentNode;
            var cssW = Math.max(80, box.clientWidth || 160);
            canvas.style.width = cssW + 'px';
            canvas.style.height = cssW + 'px';
            canvas.width = Math.round(cssW * dpr);
            canvas.height = Math.round(cssW * dpr);
            W = canvas.width; H = canvas.height;
            R = Math.min(W, H) * 0.42; cx = W / 2; cy = H / 2;
        }
        resize();
        window.addEventListener('resize', resize);

        // 점(단위구면) → 회전(Y)·기울기(X) → 화면좌표 [sx, sy, depth(z>0=앞면)]
        function project(p, cp, sp) {
            var x = p[0] * cp + p[2] * sp;
            var z = -p[0] * sp + p[2] * cp;
            var y = p[1];
            var z2 = y * sinT + z * cosT;
            var y2 = y * cosT - z * sinT;
            return [cx - R * x, cy - R * y2, z2];   // x 반전 = 외부에서 본 정상 동서 방향(동=오른쪽)
        }

        var phi = 0, last = 0;
        var SPEED = 0.18;   // rad/s

        function frame(t) {
            requestAnimationFrame(frame);
            if (t - last < 33) return;          // ~30fps
            phi += SPEED * (last ? (t - last) / 1000 : 0);
            last = t;
            var cp = Math.cos(phi), sp = Math.sin(phi);
            var pulse = 0.5 + 0.5 * Math.sin(t / 400);

            ctx.clearRect(0, 0, W, H);

            // 외곽 림
            ctx.beginPath();
            ctx.arc(cx, cy, R * 1.04, 0, Math.PI * 2);
            ctx.strokeStyle = 'rgba(180,166,247,0.20)';
            ctx.lineWidth = dpr;
            ctx.stroke();

            // 육지 점
            var s = 1.1 * dpr;
            for (var i = 0; i < dots.length; i++) {
                var pr = project(dots[i], cp, sp);
                if (pr[2] <= 0) continue;
                var a = 0.22 + pr[2] * 0.62;
                ctx.fillStyle = 'rgba(180,166,247,' + a.toFixed(3) + ')';
                ctx.fillRect(pr[0] - s, pr[1] - s, s * 2, s * 2);
            }

            // 엔드포인트 투영
            var proj = [];
            for (var j = 0; j < eps.length; j++) proj.push(project(eps[j], cp, sp));

            // 아크 (주 엔드포인트 ↔ 나머지, 둘 다 앞면)
            var p0 = proj[0];
            if (p0[2] > 0) {
                for (var k = 1; k < proj.length; k++) {
                    var pk = proj[k];
                    if (pk[2] <= 0) continue;
                    var dx = pk[0] - p0[0], dy = pk[1] - p0[1];
                    var nl = Math.hypot(dx, dy) || 1;
                    var bow = nl * 0.18;
                    var qx = (p0[0] + pk[0]) / 2 - dy / nl * bow;
                    var qy = (p0[1] + pk[1]) / 2 + dx / nl * bow;
                    ctx.beginPath();
                    ctx.moveTo(p0[0], p0[1]);
                    ctx.quadraticCurveTo(qx, qy, pk[0], pk[1]);
                    ctx.strokeStyle = 'rgba(180,166,247,' + (0.12 + 0.14 * pulse).toFixed(3) + ')';
                    ctx.lineWidth = dpr;
                    ctx.stroke();
                }
            }

            // 마커 (앞면만, 펄스 글로우)
            for (var m = 0; m < proj.length; m++) {
                var pp = proj[m];
                if (pp[2] <= 0) continue;
                var primary = (m === 0);
                var glow = (primary ? 7 : 5) * dpr * (0.7 + 0.3 * pulse);
                ctx.beginPath();
                ctx.arc(pp[0], pp[1], glow, 0, Math.PI * 2);
                ctx.fillStyle = primary ? 'rgba(247,180,155,' + (0.14 + 0.15 * pulse).toFixed(3) + ')'
                                        : 'rgba(180,166,247,' + (0.10 + 0.10 * pulse).toFixed(3) + ')';
                ctx.fill();
                ctx.beginPath();
                ctx.arc(pp[0], pp[1], (primary ? 3.2 : 2.2) * dpr, 0, Math.PI * 2);
                ctx.fillStyle = primary ? '#F7B49B' : '#B4A6F7';
                ctx.fill();
            }
        }
        requestAnimationFrame(frame);
    }

    function whenReady() {
        if (window.JARVIS_LANDDOTS && document.getElementById('worldview-canvas')) init();
        else setTimeout(whenReady, 50);
    }
    document.addEventListener('DOMContentLoaded', whenReady);
})();
