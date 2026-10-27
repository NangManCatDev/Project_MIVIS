/**
 * MIVIS — 3D 기억 그래프 (§3.5 FR-KG-01 ~ 10)
 *
 * 캔버스 2D 에 직접 원근 투영한다. WebGL 을 쓰지 않는 이유는 설계서 한계에 적힌 그대로
 * **200노드까지는 2D 투영으로 충분**하고, Live2D 가 이미 WebGL 컨텍스트를 쓰고 있어
 * 컨텍스트를 하나 더 여는 비용이 아깝기 때문이다. 200을 넘으면 백엔드가 잘라서 준다.
 *
 * ── 좌표 ──
 * 백엔드는 위치를 주지 않는다(임베딩 저장소가 없다). FR-KG-03 대로 **3D force layout**
 * 으로 초기 배치를 만든다. 반발(쿨롱) + 스프링(후크) + 원점 인력, 고정 횟수 반복.
 * 매 프레임 돌리지 않는다 — 한 번 굳히고 회전만 한다. 상주 앱이라 CPU 예산이 빠듯하다.
 *
 * ── 투영 ──
 * 요(ry) → 피치(rx) 순차 회전 후 f = FOCAL / (FOCAL + z) 로 축소. z 가 먼 노드는
 * 흐리게(깊이 페이드) + **먼 것부터 그린다**(z 역순) — 안 그러면 뒤 노드가 앞을 덮는다.
 */
'use strict';

(function () {

    var FOCAL = 520;
    var RX_CLAMP = 1.2;                    // FR-KG-05 X 회전 ±1.2rad
    var ZOOM_MIN = 0.45, ZOOM_MAX = 2.6;   // FR-KG-05 휠 줌
    var SIM_STEPS = 320;                   // force layout 반복(로드 시 1회)
    var IDLE_FPS = 24;                     // 상시 회전 중 프레임 상한

    // FR-KG-01 노드 유형 5종 색 구분. 색만으로 구분하지 않도록 범례에 이름을 함께 쓴다(P-3).
    var TYPE = {
        conv:    { ko: '대화',     v: '--mint'   },
        doc:     { ko: '문서',     v: '--butter' },
        concept: { ko: '개념',     v: '--sky'    },
        person:  { ko: '인물',     v: '--rose'   },
        project: { ko: '프로젝트', v: '--lav'    }
    };

    var cv, ctx, tip, det, legend;
    var nodes = [], edges = [], adj = {};
    var rx = -0.22, ry = 0.5, zoom = 1;
    var autoRotate = true, showLabels = true;
    var hoverId = null, selId = null;
    var query = '', typeOff = {};
    var raf = 0, last = 0, dirty = true, needFit = false;
    var loaded = false, meta = null;

    function $(id) { return document.getElementById(id); }
    function css(v) {
        return getComputedStyle(document.documentElement).getPropertyValue(v).trim() || '#888';
    }

    // ════════════════════ 데이터 ════════════════════

    function load() {
        var api = (window.pywebview && window.pywebview.api) || null;
        var box = $('kg-empty');
        if (!api || typeof api.memory_graph !== 'function') {
            show(box, '기억 그래프를 아직 불러올 수 없습니다', '백엔드 연결을 기다리는 중입니다.');
            return;
        }
        api.memory_graph().then(function (r) {
            r = r || {};
            meta = r;
            nodes = (r.nodes || []).slice();
            edges = (r.edges || []).slice();
            if (!nodes.length) {
                show(box, '아직 쌓인 기억이 없습니다',
                     r.reason || '대화를 나누면 대화·개념·프로젝트가 여기에 이어집니다.');
                return;
            }
            if (box) box.hidden = true;
            buildAdj();
            layout();
            needFit = true;      // 실제로 보일 때 맞춘다(지금은 패널이 숨겨져 폭이 0)
            loaded = true;
            renderLegend();
            renderSource();
            dirty = true;
            start();
        }).catch(function () {
            show(box, '기억을 읽지 못했습니다', '잠시 후 새로고침을 눌러 보세요.');
        });
    }

    function show(box, title, body) {
        if (!box) return;
        box.hidden = false;
        box.textContent = '';
        var b = document.createElement('b'); b.textContent = title;
        var s = document.createElement('span'); s.textContent = body;
        box.appendChild(b); box.appendChild(s);
    }

    function buildAdj() {
        adj = {};
        nodes.forEach(function (n) { adj[n.id] = []; });
        edges.forEach(function (e) {
            if (adj[e.source]) adj[e.source].push({ id: e.target, rel: e.rel });
            if (adj[e.target]) adj[e.target].push({ id: e.source, rel: e.rel });
        });
    }

    // ════════════════════ 3D force layout (FR-KG-03) ════════════════════

    function layout() {
        var n = nodes.length;
        // 결정적 초기 배치 — 난수를 쓰면 켤 때마다 그림이 달라져 기억을 못 찾는다.
        // 피보나치 구(球)로 고르게 뿌린 뒤 힘으로 푼다.
        var ga = Math.PI * (3 - Math.sqrt(5));
        nodes.forEach(function (nd, i) {
            var y = 1 - (i / Math.max(1, n - 1)) * 2;
            var r = Math.sqrt(Math.max(0, 1 - y * y));
            var th = ga * i;
            nd.x = Math.cos(th) * r * 260;
            nd.y = y * 260;
            nd.z = Math.sin(th) * r * 260;
            nd.vx = nd.vy = nd.vz = 0;
        });

        var idx = {};
        nodes.forEach(function (nd, i) { idx[nd.id] = i; });
        var links = edges.map(function (e) { return [idx[e.source], idx[e.target]]; })
                         .filter(function (p) { return p[0] != null && p[1] != null; });

        var REP = 5200, SPR = 0.014, LEN = 108, CENTER = 0.0016, DAMP = 0.86;
        for (var step = 0; step < SIM_STEPS; step++) {
            // 반발 — O(n²) 지만 n ≤ 200 이라 320회 × 20000쌍 = 로드 시 한 번이면 감당된다.
            for (var i = 0; i < nodes.length; i++) {
                var a = nodes[i];
                for (var j = i + 1; j < nodes.length; j++) {
                    var b = nodes[j];
                    var dx = a.x - b.x, dy = a.y - b.y, dz = a.z - b.z;
                    var d2 = dx * dx + dy * dy + dz * dz + 0.01;
                    var f = REP / d2;
                    var d = Math.sqrt(d2);
                    var ux = dx / d, uy = dy / d, uz = dz / d;
                    a.vx += ux * f; a.vy += uy * f; a.vz += uz * f;
                    b.vx -= ux * f; b.vy -= uy * f; b.vz -= uz * f;
                }
            }
            // 스프링
            links.forEach(function (p) {
                var a = nodes[p[0]], b = nodes[p[1]];
                var dx = b.x - a.x, dy = b.y - a.y, dz = b.z - a.z;
                var d = Math.sqrt(dx * dx + dy * dy + dz * dz) || 0.01;
                var f = (d - LEN) * SPR;
                var ux = dx / d, uy = dy / d, uz = dz / d;
                a.vx += ux * f; a.vy += uy * f; a.vz += uz * f;
                b.vx -= ux * f; b.vy -= uy * f; b.vz -= uz * f;
            });
            // 원점 인력 + 감쇠
            nodes.forEach(function (nd) {
                nd.vx -= nd.x * CENTER; nd.vy -= nd.y * CENTER; nd.vz -= nd.z * CENTER;
                nd.vx *= DAMP; nd.vy *= DAMP; nd.vz *= DAMP;
                nd.x += nd.vx; nd.y += nd.vy; nd.z += nd.vz;
            });
        }
    }

    /** 현재 시점에서 전체가 화면에 들어오도록 zoom 을 맞춘다.
     *  force layout 의 퍼짐 정도는 노드 수·연결 밀도에 따라 달라져서 고정 배율로는
     *  어떤 그래프는 잘리고 어떤 그래프는 점만 한 덩어리가 된다. */
    function fitToView() {
        if (!cv || !nodes.length) return;
        resize();
        var w = cv.clientWidth || 600, h = cv.clientHeight || 400;
        var save = zoom;
        zoom = 1;
        var xs = [], ys = [];
        nodes.forEach(function (nd) {
            var p = project(nd, w, h);
            var r = radius(nd) * p.f + 12;          // 라벨·테두리 여유
            xs.push(p.sx - r, p.sx + r);
            ys.push(p.sy - r, p.sy + r);
        });
        zoom = save;

        // **극단값이 아니라 분위수**로 맞춘다. 멀리 튄 노드 하나가 전체를 눌러 버리면
        // 가운데 뭉친 본체의 라벨을 못 읽는다 — 바깥 5% 는 가장자리에 걸쳐도 보이므로
        // 읽기 쉬운 쪽을 택한다.
        xs.sort(function (a, b) { return a - b; });
        ys.sort(function (a, b) { return a - b; });
        var q = function (arr, t) { return arr[Math.min(arr.length - 1, Math.max(0, Math.round((arr.length - 1) * t)))]; };
        var bw = Math.max(1, q(xs, 0.975) - q(xs, 0.025));
        var bh = Math.max(1, q(ys, 0.975) - q(ys, 0.025));

        // 범례(하단 34px)와 좌우 여백만 빼고 최대한 크게 — 작게 나오면 라벨을 못 읽는다.
        var k = Math.min((w - 24) / bw, (h - 48) / bh);
        zoom = Math.max(ZOOM_MIN, Math.min(ZOOM_MAX, k));
    }

    // ════════════════════ 그리기 ════════════════════

    function radius(nd) {
        // FR-KG-02 크기는 연결 수 비례. 제곱근으로 눌러야 허브가 화면을 삼키지 않는다.
        return 4.2 + Math.sqrt(nd.degree || 0) * 2.6;
    }

    /** 필터 통과 여부. 통과 못 해도 **삭제하지 않고 흐리게** 둔다 (FR-KG-09). */
    function passes(nd) {
        if (typeOff[nd.type]) return false;
        if (query) {
            var hay = (nd.name + ' ' + (nd.meta || '') + ' ' + (nd.snippet || '')).toLowerCase();
            if (hay.indexOf(query) === -1) return false;
        }
        return true;
    }

    function project(nd, w, h) {
        // 요 → 피치 순차 회전
        var cy = Math.cos(ry), sy = Math.sin(ry);
        var x1 = nd.x * cy - nd.z * sy;
        var z1 = nd.x * sy + nd.z * cy;
        var cx = Math.cos(rx), sx = Math.sin(rx);
        var y1 = nd.y * cx - z1 * sx;
        var z2 = nd.y * sx + z1 * cx;
        var f = FOCAL / (FOCAL + z2) * zoom;
        return { sx: w / 2 + x1 * f, sy: h / 2 + y1 * f, f: f, z: z2 };
    }

    function draw() {
        if (!ctx) return;
        var w = cv.width / (window.devicePixelRatio || 1);
        var h = cv.height / (window.devicePixelRatio || 1);
        ctx.clearRect(0, 0, w, h);

        var P = {};
        nodes.forEach(function (nd) { P[nd.id] = project(nd, w, h); });
        window.__kgP = P;                     // 히트 테스트가 이 스냅샷을 쓴다

        var neigh = {};
        var focus = hoverId || selId;
        if (focus) (adj[focus] || []).forEach(function (o) { neigh[o.id] = true; });

        // ── 엣지 ──
        edges.forEach(function (e) {
            var a = P[e.source], b = P[e.target];
            if (!a || !b) return;
            var na = byId(e.source), nb = byId(e.target);
            var on = passes(na) && passes(nb);
            var lit = focus && (e.source === focus || e.target === focus);   // FR-KG-06 연결 강조
            ctx.beginPath();
            ctx.moveTo(a.sx, a.sy); ctx.lineTo(b.sx, b.sy);
            // 선은 이 화면의 **정보 그 자체**다(무엇이 무엇과 이어져 있는가).
            // 경계선 토큰(--line2)은 불투명해도 배경 대비 1.5:1 이라 아무리 진하게 그려도
            // 안 보인다 — 색부터 --tx-off 로 올린다. WCAG 1.4.11(의미있는 그래픽 3:1) 기준.
            ctx.strokeStyle = lit ? css('--ai') : css('--tx3');
            ctx.globalAlpha = (on ? 1 : 0.3) * (lit ? 1 : 0.85) * edgeDepth(Math.min(a.f, b.f));
            ctx.lineWidth = lit ? 2 : 1.2;
            ctx.stroke();
        });

        // ── 노드: z 역순(먼 것 먼저) ── FR-KG-04
        var order = nodes.slice().sort(function (a, b) { return P[b.id].z - P[a.id].z; });
        order.forEach(function (nd) {
            var p = P[nd.id];
            var on = passes(nd);
            var r = radius(nd) * p.f;
            var isFocus = (nd.id === focus);
            var alpha = (on ? 1 : 0.16) * depth(p.f);

            ctx.globalAlpha = alpha;
            ctx.beginPath();
            ctx.arc(p.sx, p.sy, Math.max(1.5, r), 0, Math.PI * 2);
            ctx.fillStyle = css((TYPE[nd.type] || TYPE.concept).v);
            ctx.fill();

            if (isFocus || neigh[nd.id]) {
                ctx.globalAlpha = alpha;
                ctx.lineWidth = isFocus ? 2.4 : 1.4;
                ctx.strokeStyle = css('--tx');
                ctx.stroke();
            }

            // 라벨 — 가까이 있고 큰 것만. 전부 쓰면 글자 죽이 된다.
            if (showLabels && on && (isFocus || p.f > 0.86) && r > 4) {
                ctx.globalAlpha = alpha * (isFocus ? 1 : 0.78);
                ctx.fillStyle = css('--tx');
                ctx.font = Math.max(10, Math.min(13, 11 * p.f)) + 'px ' + css('--sans');
                ctx.textAlign = 'center';
                // 가장자리에서 글자가 잘려 나가지 않게 안쪽으로 민다.
                var label = clip(nd.name, 18);
                var half = ctx.measureText(label).width / 2 + 4;
                var lx = Math.max(half, Math.min(w - half, p.sx));
                ctx.fillText(label, lx, p.sy - r - 5);
            }
        });
        ctx.globalAlpha = 1;
    }

    /** 깊이 페이드 (FR-KG-04). 노드는 크기·색이 함께 거리를 말해 주므로 더 흐려도 되지만,
     *  선은 흐려지는 순간 '연결이 없는 것'처럼 보인다 — 하한을 따로 높게 잡는다. */
    function depth(f) { return Math.max(0.35, Math.min(1, (f - 0.42) / 0.7)); }
    function edgeDepth(f) { return Math.max(0.70, Math.min(1, (f - 0.42) / 0.7)); }
    function byId(id) { for (var i = 0; i < nodes.length; i++) if (nodes[i].id === id) return nodes[i]; return null; }
    function clip(t, n) { t = String(t || ''); return t.length <= n ? t : t.slice(0, n - 1) + '…'; }

    // ════════════════════ 루프 ════════════════════

    function start() {
        if (raf) return;
        var tick = function (ts) {
            raf = requestAnimationFrame(tick);
            // 이 패널이 안 보이면 아무것도 하지 않는다 — 상주 앱의 유휴 CPU 예산.
            var view = $('view-know');
            if (!view || view.hidden) { dirty = true; return; }
            if (autoRotate) { ry += 0.0032; dirty = true; }
            if (!dirty) return;
            if (ts - last < 1000 / IDLE_FPS) return;
            last = ts;
            dirty = false;
            resize();
            if (needFit && cv.clientWidth > 80 && cv.clientHeight > 80) {
                needFit = false;
                fitToView();
            }
            draw();
        };
        raf = requestAnimationFrame(tick);
    }

    function resize() {
        if (!cv) return;
        var dpr = window.devicePixelRatio || 1;
        var r = cv.parentNode.getBoundingClientRect();
        var w = Math.max(80, Math.round(r.width)), h = Math.max(80, Math.round(r.height));
        if (cv.width !== w * dpr || cv.height !== h * dpr) {
            cv.width = w * dpr; cv.height = h * dpr;
            cv.style.width = w + 'px'; cv.style.height = h + 'px';
            ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        }
    }

    // ════════════════════ 상호작용 ════════════════════

    function hitTest(mx, my) {
        var P = window.__kgP;
        if (!P) return null;
        var best = null, bestD = 1e9;
        nodes.forEach(function (nd) {
            var p = P[nd.id];
            if (!p || !passes(nd)) return;
            var r = Math.max(6, radius(nd) * p.f) + 4;
            var d = Math.hypot(mx - p.sx, my - p.sy);
            // 앞에 있는 것(z 작은 것)을 우선한다
            if (d < r && (d + p.z * 0.01) < bestD) { bestD = d + p.z * 0.01; best = nd; }
        });
        return best;
    }

    function bindCanvas() {
        var drag = null;

        cv.addEventListener('pointerdown', function (e) {
            drag = { x: e.clientX, y: e.clientY, rx: rx, ry: ry, moved: false };
            cv.setPointerCapture(e.pointerId);
        });
        cv.addEventListener('pointermove', function (e) {
            var r = cv.getBoundingClientRect();
            if (drag) {
                var dx = e.clientX - drag.x, dy = e.clientY - drag.y;
                if (Math.abs(dx) + Math.abs(dy) > 3) drag.moved = true;
                ry = drag.ry + dx * 0.006;
                // FR-KG-05 — X 회전은 ±1.2rad 로 묶는다. 안 묶으면 뒤집혀서 방향을 잃는다.
                rx = Math.max(-RX_CLAMP, Math.min(RX_CLAMP, drag.rx + dy * 0.006));
                dirty = true;
                return;
            }
            var hit = hitTest(e.clientX - r.left, e.clientY - r.top);
            var id = hit ? hit.id : null;
            if (id !== hoverId) { hoverId = id; dirty = true; showTip(hit, e.clientX - r.left, e.clientY - r.top); }
            else if (hit) showTip(hit, e.clientX - r.left, e.clientY - r.top);
            cv.style.cursor = hit ? 'pointer' : 'grab';
        });
        cv.addEventListener('pointerup', function (e) {
            var wasDrag = drag && drag.moved;
            drag = null;
            if (wasDrag) return;
            var r = cv.getBoundingClientRect();
            var hit = hitTest(e.clientX - r.left, e.clientY - r.top);
            select(hit ? hit.id : null);
        });
        cv.addEventListener('pointerleave', function () {
            drag = null; hoverId = null; hideTip(); dirty = true;
        });
        cv.addEventListener('wheel', function (e) {
            e.preventDefault();
            zoom = Math.max(ZOOM_MIN, Math.min(ZOOM_MAX, zoom * (e.deltaY < 0 ? 1.08 : 0.92)));
            dirty = true;
        }, { passive: false });

        // 키보드만으로도 회전·줌 (NFR-A11Y: 키보드 전 기능 도달)
        cv.addEventListener('keydown', function (e) {
            var k = e.key;
            if (k === 'ArrowLeft') ry -= 0.12;
            else if (k === 'ArrowRight') ry += 0.12;
            else if (k === 'ArrowUp') rx = Math.max(-RX_CLAMP, rx - 0.1);
            else if (k === 'ArrowDown') rx = Math.min(RX_CLAMP, rx + 0.1);
            else if (k === '+' || k === '=') zoom = Math.min(ZOOM_MAX, zoom * 1.12);
            else if (k === '-') zoom = Math.max(ZOOM_MIN, zoom * 0.89);
            else if (k === 'Escape') { select(null); return; }
            else return;
            e.preventDefault(); dirty = true;
        });
    }

    // ── hover 툴팁 (FR-KG-06) ──
    function showTip(nd, x, y) {
        if (!tip) return;
        if (!nd) { hideTip(); return; }
        tip.hidden = false;
        tip.textContent = '';
        var t = document.createElement('b');
        t.textContent = nd.name;
        var s = document.createElement('span');
        s.textContent = (TYPE[nd.type] || {}).ko + (nd.meta ? ' · ' + nd.meta : '') +
                        ' · 연결 ' + (nd.degree || 0);
        tip.appendChild(t); tip.appendChild(s);
        var w = cv.clientWidth, h = cv.clientHeight;
        tip.style.left = Math.min(x + 14, w - 220) + 'px';
        tip.style.top = Math.min(y + 14, h - 60) + 'px';
    }
    function hideTip() { if (tip) tip.hidden = true; }

    // ── 클릭 상세 카드 + 연결 노드 순회 (FR-KG-07) ──
    function select(id) {
        selId = id;
        dirty = true;
        if (!det) return;
        if (!id) { det.hidden = true; return; }
        var nd = byId(id);
        if (!nd) { det.hidden = true; return; }

        det.hidden = false;
        det.textContent = '';

        var hd = document.createElement('div');
        hd.className = 'kgd-h';
        var tg = document.createElement('span');
        tg.className = 'kgd-tag';
        tg.style.setProperty('--tone', 'var(' + (TYPE[nd.type] || TYPE.concept).v + ')');
        tg.textContent = (TYPE[nd.type] || {}).ko || nd.type;
        var nm = document.createElement('span');
        nm.className = 'kgd-n';
        nm.textContent = nd.name;
        var cl = document.createElement('button');
        cl.type = 'button'; cl.className = 'kgd-x'; cl.textContent = '✕';
        cl.setAttribute('aria-label', '닫기');
        cl.addEventListener('click', function () { select(null); });
        hd.appendChild(tg); hd.appendChild(nm); hd.appendChild(cl);
        det.appendChild(hd);

        if (nd.snippet && nd.snippet !== nd.name) {
            var sn = document.createElement('div');
            sn.className = 'kgd-s'; sn.textContent = nd.snippet;
            det.appendChild(sn);
        }
        if (nd.meta) {
            var mt = document.createElement('div');
            mt.className = 'kgd-m'; mt.textContent = nd.meta;
            det.appendChild(mt);
        }

        var ns = (adj[id] || []);
        var lb = document.createElement('div');
        lb.className = 'kgd-l'; lb.textContent = '연결 ' + ns.length + '개';
        det.appendChild(lb);

        var wrap = document.createElement('div');
        wrap.className = 'kgd-ns';
        ns.slice(0, 12).forEach(function (o) {
            var t = byId(o.id);
            if (!t) return;
            var b = document.createElement('button');
            b.type = 'button'; b.className = 'kgd-nb';
            b.style.setProperty('--tone', 'var(' + (TYPE[t.type] || TYPE.concept).v + ')');
            b.textContent = clip(t.name, 16);
            b.title = o.rel + ' · ' + t.name;
            b.addEventListener('click', function () { select(t.id); });   // 순회
            wrap.appendChild(b);
        });
        det.appendChild(wrap);
    }

    // ── 범례 · 필터 (FR-KG-08/09) ──
    function renderLegend() {
        if (!legend) return;
        legend.textContent = '';
        var counts = {};
        nodes.forEach(function (n) { counts[n.type] = (counts[n.type] || 0) + 1; });
        Object.keys(TYPE).forEach(function (k) {
            if (!counts[k]) return;
            var b = document.createElement('button');
            b.type = 'button';
            b.className = 'kgl' + (typeOff[k] ? ' off' : '');
            b.setAttribute('aria-pressed', String(!typeOff[k]));
            b.style.setProperty('--tone', 'var(' + TYPE[k].v + ')');
            var d = document.createElement('i');
            b.appendChild(d);
            b.appendChild(document.createTextNode(TYPE[k].ko + ' ' + counts[k]));
            b.addEventListener('click', function () {
                typeOff[k] = !typeOff[k];
                renderLegend(); dirty = true;
            });
            legend.appendChild(b);
        });
    }

    function renderSource() {
        var e = $('kg-source');
        if (!e || !meta) return;
        var txt = meta.source === 'neo4j' ? 'Neo4j' : '로컬 기억';
        txt += ' · 노드 ' + nodes.length + ' · 관계 ' + edges.length;
        if (meta.truncated) txt += ' · ' + meta.truncated + '개 생략';
        e.textContent = txt;
        e.title = meta.fallback_reason || '';
        var warn = $('kg-fallback');
        if (warn) {
            warn.hidden = !meta.fallback_reason;
            warn.textContent = meta.fallback_reason || '';
        }
    }

    // ════════════════════ 초기화 ════════════════════

    document.addEventListener('DOMContentLoaded', function () {
        cv = $('kg-canvas');
        if (!cv) return;
        ctx = cv.getContext('2d');
        tip = $('kg-tip');
        det = $('kg-detail');
        legend = $('kg-legend');

        bindCanvas();

        var q = $('kg-q');
        if (q) q.addEventListener('input', function () {
            // 조합 중에도 검색은 즉시 반영해도 안전하다(확정 동작이 없다).
            query = q.value.trim().toLowerCase();
            dirty = true;
        });

        var ar = $('kg-auto');
        if (ar) ar.addEventListener('click', function () {
            autoRotate = !autoRotate;
            ar.setAttribute('aria-pressed', String(autoRotate));
            dirty = true;
        });
        var lb = $('kg-labels');
        if (lb) lb.addEventListener('click', function () {
            showLabels = !showLabels;
            lb.setAttribute('aria-pressed', String(showLabels));
            dirty = true;
        });
        var rs = $('kg-reset');
        if (rs) rs.addEventListener('click', function () {
            rx = -0.22; ry = 0.5; select(null); fitToView(); dirty = true;
        });
        var rf = $('kg-refresh');
        if (rf) rf.addEventListener('click', function () { loaded = false; load(); });

        window.addEventListener('resize', function () {
            if (loaded) fitToView();
            dirty = true;
        });

        // 지식 탭에 처음 들어올 때 불러온다 — 안 볼 화면을 위해 DB 를 훑지 않는다.
        var prevSet = window.setChatView;
        window.setChatView = function (name) {
            if (typeof prevSet === 'function') prevSet(name);
            if (name === 'know') {
                dirty = true;
                // 비어 있던 그래프(시작 때 빈 결과·시간 초과)면 들어올 때 다시 받는다 — 그 사이 대화가 기억을 쌓았을 수 있다.
                if (!loaded || !nodes.length) { loaded = false; setTimeout(load, 60); }
            }
        };
        start();
    });

    // ── 외부 공개 API ────────────────────────────────────────────────────────
    // 기억 패널(panels.js)이 같은 데이터를 쓰고, 카드를 누르면 그래프의 그 노드로
    // 이동한다(FR-MEM-03). 데이터를 두 번 긁지 않도록 여기 한 곳만 백엔드를 부른다.
    // 대기자가 두 종류다 — 성격이 정반대라 섞으면 안 된다.
    //   subs        : **매 로드마다** 다시 부른다. 같은 데이터를 그리는 화면(기억 패널)이
    //                 등록한다. 예전엔 이것도 1회성 큐에 넣어서, '새로고침' 을 누르면
    //                 그래프만 최신이 되고 기억 패널은 옛 카드를 그대로 들고 있었다.
    //                 데이터가 깨지는 건 아니지만 **새로고침을 눌렀는데 안 바뀌는** 상태다.
    //   loadWaiters : 한 번 쓰고 버린다. focus(id) 처럼 '이번 한 번'인 동작 전용 —
    //                 여기 남겨 두면 앞으로 모든 재로드마다 노드가 다시 강조된다.
    var loadWaiters = [];
    var subs = [];
    window.MivisGraph = {
        /** 로드된 노드/관계. 아직이면 null. */
        data: function () { return loaded ? { nodes: nodes, edges: edges, meta: meta } : null; },
        /** 아직 안 불렀으면 지금 부른다(지식 탭에 안 들어가 봤어도 패널은 채워야 한다). */
        ensure: function () { if (!loaded) load(); },
        /** 로드될 때마다 호출(상시 구독). 이미 로드됐으면 즉시 한 번 부르고 계속 구독한다. */
        onLoad: function (fn) {
            if (typeof fn !== 'function') return;
            subs.push(fn);
            if (loaded) { try { fn(); } catch (e) { /* noop */ } }
        },
        /** 지식 탭으로 전환하고 그 노드를 선택·강조한다. */
        focus: function (id) {
            if (window.setChatView) window.setChatView('know');
            var go = function () { select(id); needFit = false; dirty = true; };
            if (loaded) go(); else loadWaiters.push(go);
        }
    };
    function flushWaiters() {
        var ws = loadWaiters; loadWaiters = [];      // 1회성은 비우고
        ws.forEach(function (f) { try { f(); } catch (e) { /* noop */ } });
        subs.slice().forEach(function (f) {          // 구독자는 남긴다(콜백이 등록을 바꿔도 안전하게 사본으로)
            try { f(); } catch (e) { /* noop */ }
        });
    }
    // renderSource 는 로드 **성공** 경로에서만 불린다 — 대기자를 여기에 얹으면
    // 별도의 완료 플래그를 하나 더 들고 다니지 않아도 된다.
    var _origRenderSource = renderSource;
    renderSource = function () { _origRenderSource(); flushWaiters(); };
})();
