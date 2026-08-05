/**
 * JARVIS — 시스템 / 리소스 / 네트워크 패널 실시간 모니터
 *
 * Electron 메인(Node, systeminformation)의 api.sys_stats() 를 주기적으로 폴링해
 * 1열(시스템·리소스)과 2열(네트워크) 패널을 실제 값으로 갱신한다.
 * (pywebview 백엔드엔 sys_stats 가 없다 → 값은 '—' 로 남는다. 설계서 P-2 규칙:
 *  값 없는 필드는 빈 바가 아니라 '—'.)
 *
 * 스냅샷은 shell.js 의 추천 작업 패널(FR-PNL-06)에도 넘긴다 — 근거 있는 추천만
 * 만들기 위해 실제 관측값이 필요하기 때문.
 */
'use strict';

(function () {
    var POLL_MS = 2500;
    var MAX = 40;                 // 스파크라인 히스토리 길이
    var SEGS = 20;                // 메모리 세그먼트 개수
    var cpuHist = [], netHist = [];

    function api() { return (window.pywebview && window.pywebview.api) || null; }
    function $(id) { return document.getElementById(id); }
    function set(id, text) { var e = $(id); if (e) e.textContent = text; }

    function gib(b) { return (b / 1073741824).toFixed(1); }
    function rate(bps) {
        if (bps >= 1048576) return (bps / 1048576).toFixed(1) + ' MB/s';
        if (bps >= 1024) return Math.round(bps / 1024) + ' KB/s';
        return Math.round(bps) + ' B/s';
    }
    function fmtUptime(s) {
        s = Math.floor(s || 0);
        var d = Math.floor(s / 86400);
        var h = Math.floor((s % 86400) / 3600);
        var m = Math.floor((s % 3600) / 60);
        if (d) return d + '일 ' + h + '시간';
        if (h) return h + '시간 ' + m + '분';
        return m + '분';
    }

    // 히스토리 → polyline points (viewBox 0..100 x, 1..39 y, 위가 큰 값)
    function spark(id, hist, maxVal) {
        var e = $(id);
        if (!e || !hist.length) return;
        var n = hist.length, mv = maxVal || 1;
        e.setAttribute('points', hist.map(function (v, i) {
            var x = (n === 1) ? 0 : (i / (n - 1)) * 100;
            var y = 39 - Math.max(0, Math.min(1, v / mv)) * 38;
            return x.toFixed(1) + ',' + y.toFixed(1);
        }).join(' '));
    }

    // 메모리 세그먼트 — 채운 칸 수로 사용률, 90% 이상이면 경고색(NFR-VIS-04 상태 전용)
    function renderMem(used, total) {
        var box = $('mem-segs');
        if (!box) return;
        if (box.children.length !== SEGS) {
            box.textContent = '';
            for (var i = 0; i < SEGS; i++) box.appendChild(document.createElement('i'));
        }
        var ratio = total ? Math.max(0, Math.min(1, used / total)) : 0;
        var on = Math.round(ratio * SEGS);
        var warn = ratio >= 0.9;
        Array.prototype.forEach.call(box.children, function (seg, i) {
            seg.className = i < on ? (warn ? 'w' : 'f') : '';
        });
    }

    function renderProcs(list) {
        var box = $('proc-list');
        if (!box) return;
        box.textContent = '';
        var head = document.createElement('div');
        head.className = 'proc-row proc-head';
        ['이름', 'CPU', 'MEM'].forEach(function (t) {
            var s = document.createElement('span'); s.textContent = t; head.appendChild(s);
        });
        box.appendChild(head);
        (list || []).slice(0, 4).forEach(function (pr) {
            var row = document.createElement('div');
            row.className = 'proc-row';
            var n = document.createElement('span');
            n.className = 'pname';
            n.textContent = pr.name || '';
            n.title = pr.name || '';
            var c = document.createElement('span'); c.textContent = (pr.cpu != null ? pr.cpu : 0) + '%';
            var m = document.createElement('span'); m.textContent = (pr.mem != null ? pr.mem : 0) + '%';
            row.appendChild(n); row.appendChild(c); row.appendChild(m);
            box.appendChild(row);
        });
    }

    function tick() {
        var a = api();
        if (!a || typeof a.sys_stats !== 'function') return;
        a.sys_stats().then(function (s) {
            if (!s || !s.ok) return;

            // ── 리소스 ──
            cpuHist.push(s.cpu || 0); if (cpuHist.length > MAX) cpuHist.shift();
            spark('cpu-spark', cpuHist, 100);
            set('cpu-val', Math.round(s.cpu || 0) + '%');

            renderMem(s.memUsed, s.memTotal);
            set('mem-text', s.memTotal ? (gib(s.memUsed) + ' / ' + gib(s.memTotal) + ' GiB') : '—');

            renderProcs(s.procs);

            // ── 네트워크 ──
            var tot = (s.netUp || 0) + (s.netDown || 0);
            netHist.push(tot); if (netHist.length > MAX) netHist.shift();
            spark('net-spark', netHist, Math.max.apply(null, netHist.concat([1])));
            set('net-up', '↑ ' + rate(s.netUp || 0));
            set('net-down', '↓ ' + rate(s.netDown || 0));

            set('net-ipv4', s.ipv4 || '—');
            set('net-iface', s.iface || '—');
            set('net-ping', s.ping != null ? (s.ping + ' ms') : '—');

            var st = $('net-state');
            if (st) {
                var online = (s.ping != null);
                st.textContent = online ? '온라인' : '오프라인';
                st.className = 'v ' + (online ? 'online' : 'offline');
            }

            // ── 시스템 ──
            set('sys-node', s.node || '—');
            set('sys-uptime', s.uptime ? fmtUptime(s.uptime) : '—');
            if (s.platform) set('sys-type', s.platform === 'win32' ? 'WINDOWS' : s.platform.toUpperCase());

            // 추천 작업(FR-PNL-06)이 근거로 쓸 실측 스냅샷
            if (window.__jarvisSysSnapshot) window.__jarvisSysSnapshot(s);
        }).catch(function () { /* noop */ });
    }

    document.addEventListener('DOMContentLoaded', function () {
        renderMem(0, 0);      // 세그먼트 자리 먼저 만들어 레이아웃 점프 방지
        tick();
        setInterval(tick, POLL_MS);
    });
})();
