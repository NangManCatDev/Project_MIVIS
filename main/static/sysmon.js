/**
 * JARVIS — PANEL 실시간 시스템 모니터
 *
 * Electron 메인(Node, systeminformation)의 api.sys_stats() 를 주기적으로 폴링해
 * SYSTEM/NETWORK 패널(CPU·메모리·프로세스·네트워크 트래픽·핑·업타임)을 실제 값으로 갱신.
 * (pywebview 백엔드엔 sys_stats 가 없으므로 그쪽에선 그냥 동작 안 함 = placeholder 유지)
 */
'use strict';

(function () {
    var POLL_MS = 2500;
    var MAX = 30;                 // 스파크라인 히스토리 길이
    var cpuHist = [], netHist = [];

    function api() { return (window.pywebview && window.pywebview.api) || null; }
    function $(id) { return document.getElementById(id); }
    function gib(b) { return (b / 1073741824).toFixed(1); }
    function rate(bps) {
        if (bps >= 1048576) return (bps / 1048576).toFixed(1) + ' MB/s';
        if (bps >= 1024) return Math.round(bps / 1024) + ' KB/s';
        return Math.round(bps) + ' B/s';
    }
    function fmtUptime(s) {
        s = Math.floor(s || 0);
        function p(n) { return String(n).padStart(2, '0'); }
        return p(Math.floor(s / 3600)) + ':' + p(Math.floor((s % 3600) / 60)) + ':' + p(s % 60);
    }

    // 히스토리 → polyline points (viewBox 0..100 x, 1..39 y, 위가 큰 값)
    function spark(id, hist, maxVal) {
        var el = $(id);
        if (!el || !hist.length) return;
        var n = hist.length, mv = maxVal || 1;
        var pts = hist.map(function (v, i) {
            var x = (n === 1) ? 0 : (i / (n - 1)) * 100;
            var y = 39 - Math.max(0, Math.min(1, v / mv)) * 38;
            return x.toFixed(1) + ',' + y.toFixed(1);
        });
        el.setAttribute('points', pts.join(' '));
    }

    function renderProcs(list) {
        var el = $('proc-list');
        if (!el) return;
        el.innerHTML = '';
        var head = document.createElement('div');
        head.className = 'proc-row proc-head';
        ['NAME', 'CPU', 'MEM'].forEach(function (t) {
            var s = document.createElement('span'); s.textContent = t; head.appendChild(s);
        });
        el.appendChild(head);
        (list || []).forEach(function (pr) {
            var row = document.createElement('div'); row.className = 'proc-row';
            var n = document.createElement('span'); n.className = 'pname';
            n.textContent = pr.name || ''; n.title = pr.name || '';
            var c = document.createElement('span'); c.textContent = (pr.cpu != null ? pr.cpu : 0) + '%';
            var m = document.createElement('span'); m.textContent = (pr.mem != null ? pr.mem : 0) + '%';
            row.appendChild(n); row.appendChild(c); row.appendChild(m);
            el.appendChild(row);
        });
    }

    function tick() {
        var a = api();
        if (!a || typeof a.sys_stats !== 'function') return;
        a.sys_stats().then(function (s) {
            if (!s || !s.ok) return;

            // CPU
            cpuHist.push(s.cpu || 0); if (cpuHist.length > MAX) cpuHist.shift();
            spark('cpu-spark', cpuHist, 100);
            if ($('cpu-val')) $('cpu-val').textContent = Math.round(s.cpu || 0) + '%';

            // MEMORY
            if ($('mem-bar')) $('mem-bar').style.width = (s.memTotal ? Math.round(s.memUsed / s.memTotal * 100) : 0) + '%';
            if ($('mem-text')) $('mem-text').textContent = gib(s.memUsed) + ' / ' + gib(s.memTotal) + ' GiB';

            // TOP PROCESSES
            renderProcs(s.procs);

            // NETWORK TRAFFIC
            var tot = (s.netUp || 0) + (s.netDown || 0);
            netHist.push(tot); if (netHist.length > MAX) netHist.shift();
            var peak = Math.max.apply(null, netHist.concat([1]));
            spark('net-spark', netHist, peak);
            if ($('net-up')) $('net-up').textContent = '▲ ' + rate(s.netUp || 0);
            if ($('net-down')) $('net-down').textContent = '▼ ' + rate(s.netDown || 0);

            // NETWORK STATUS
            if ($('net-ipv4')) $('net-ipv4').textContent = s.ipv4 || '--';
            if ($('net-iface')) $('net-iface').textContent = s.iface || '--';
            if ($('net-ping')) $('net-ping').textContent = (s.ping != null ? s.ping + ' ms' : '-- ms');
            if ($('net-state')) {
                var on = (s.ping != null);
                $('net-state').textContent = on ? 'ONLINE' : 'OFFLINE';
                $('net-state').className = 'v' + (on ? ' online' : '');
            }

            // SYSTEM 정보
            if ($('sys-node')) $('sys-node').textContent = s.node || '';
            if ($('sys-uptime')) $('sys-uptime').textContent = fmtUptime(s.uptime);
            if ($('sys-type') && s.platform) {
                $('sys-type').textContent = (s.platform === 'win32') ? 'WINDOWS' : s.platform.toUpperCase();
            }
        }).catch(function () { /* noop */ });
    }

    document.addEventListener('DOMContentLoaded', function () {
        tick();
        setInterval(tick, POLL_MS);
    });
})();
