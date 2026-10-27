/**
 * MIVIS — 시스템 / 리소스 / 네트워크 패널 실시간 모니터
 *
 * Electron 메인(Node, systeminformation)의 api.sys_stats() 를 주기적으로 폴링해
 * 좌측 컬럼의 시계·네트워크 패널을 실제 값으로 갱신한다.
 *
 * ⚠ CPU·메모리·상위 프로세스는 **메인에서 렌더하지 않는다** — 설계서 §1.2 역할 분리상
 *   시스템 지표는 세컨드 스크린 전담이고, 두 화면이 같은 것을 보여 주면 P-6 위반이다.
 *   다만 **폴링과 스냅샷 배포는 유지**한다: 네트워크 값이 같은 응답에서 나오고,
 *   추천 작업(FR-PNL-06)이 근거로 쓰는 관측값이 이 스냅샷뿐이기 때문이다.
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
    var netHist = [];

    function api() { return (window.pywebview && window.pywebview.api) || null; }
    function $(id) { return document.getElementById(id); }
    function set(id, text) { var e = $(id); if (e) e.textContent = text; }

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

    function tick() {
        var a = api();
        if (!a || typeof a.sys_stats !== 'function') return;
        a.sys_stats().then(function (s) {
            if (!s || !s.ok) return;

            // ── 네트워크 (FR-NET-03/04) ──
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

            // 추천 작업(FR-PNL-06)이 근거로 쓸 실측 스냅샷
            if (window.__mivisSysSnapshot) window.__mivisSysSnapshot(s);
        }).catch(function () { /* noop */ });
    }

    document.addEventListener('DOMContentLoaded', function () {
        tick();
        setInterval(tick, POLL_MS);
    });
})();
