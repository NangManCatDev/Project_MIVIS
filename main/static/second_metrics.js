/**
 * JARVIS 세컨드 스크린 — 시스템 지표 (§3.5 FR-MET)
 *
 * 요구사항 대응
 *   FR-MET-01  CPU·메모리·디스크 원형 게이지 — 반경/굵기 동일 규격 (S-4 해소)
 *   FR-MET-02  임계 색상 3단 + 텍스트 배지 병기 (S-3 해소)
 *   FR-MET-03  부제에 실측값
 *   FR-MET-04  네트워크 상하행 + 지연 + 스파크라인
 *   FR-MET-05  상위 프로세스 3행
 *   FR-MET-06  갱신 주기 1초
 *   FR-MET-07  '▶' 없음 — 행 hover 로 대체 (CSS, S-5 해소)
 *   NFR-CMN-01 값 없는 필드는 빈 바 금지 → '—' (S-2 해소)
 *
 * 데이터는 Electron 메인 프로세스가 **단일 수집**해 두 창에 브로드캐스트한다(IPC-01).
 * 이 모듈은 폴링하지 않는다 — apply(stats) 를 받아 그리기만 한다.
 */
'use strict';

window.JS2 = window.JS2 || {};

(function () {
    var R = 31;
    var C = 2 * Math.PI * R;
    var SPARK_N = 40;

    // D-3 = §3.5 기본안 사용. config.json 의 ui.second.thresholds 로 덮어쓸 수 있다.
    var TH = {
        cpu:  { warn: 75, crit: 90 },
        mem:  { warn: 80, crit: 90 },
        disk: { warn: 85, crit: 95 }
    };

    var LABEL = { ok: '정상', warn: '주의', crit: '위험' };
    var NAME  = { cpu: 'CPU', mem: '메모리', disk: '디스크' };

    var lvlNow = { cpu: null, mem: null, disk: null };
    var lastShown = { cpu: null, mem: null, disk: null };   // 마지막으로 그린 정수 %
    var netHist = [];
    var lastNet = null, lastProcSig = null;
    var cpuStatic = null;            // {cores, ghz} — 변하지 않아 첫 수신 값을 보관
    var thresholdListeners = [];

    function $(id) { return document.getElementById(id); }
    // 100 GiB 이상은 소수점을 버린다 — '880.0 / 1024.0 GiB · C:' 는 부제 한 줄을 넘긴다.
    function gib(b) {
        var v = b / 1073741824;
        return v >= 100 ? String(Math.round(v)) : v.toFixed(1);
    }

    function rate(bps) {
        if (bps == null) return '—';
        if (bps >= 1048576) return (bps / 1048576).toFixed(1) + ' MB/s';
        if (bps >= 1024) return Math.round(bps / 1024) + ' KB/s';
        return Math.round(bps) + ' B/s';
    }

    function levelOf(key, pct) {
        var t = TH[key];
        if (pct >= t.crit) return 'crit';
        if (pct >= t.warn) return 'warn';
        return 'ok';
    }

    /** 게이지 한 줄 갱신. pct 가 null 이면 '—' 로 두고 게이지를 비운다(NFR-CMN-01).
     *  값이 그대로면 DOM 을 건드리지 않는다 — 1초마다 같은 문자열을 다시 쓰면 레이아웃·페인트가
     *  계속 돌아 유휴 CPU 예산(NFR-PRF-01)을 갉아먹는다. */
    function gauge(key, pct, detail) {
        var rowEl = $('m-' + key);
        if (!rowEl) return;

        var arc = rowEl.querySelector('.vl');
        var val = rowEl.querySelector('.val');
        var det = rowEl.querySelector('.det');
        var tag = rowEl.querySelector('.mtag');

        var detText = detail || '—';
        if (det.textContent !== detText) det.textContent = detText;

        if (pct == null || isNaN(pct)) {
            if (lastShown[key] !== null) {
                lastShown[key] = null;
                arc.setAttribute('stroke-dasharray', C);
                arc.setAttribute('stroke-dashoffset', C);
                val.textContent = '—';
                tag.textContent = '—';
                rowEl.removeAttribute('data-lvl');
            }
            lvlNow[key] = null;
            return;
        }

        pct = Math.max(0, Math.min(100, pct));
        var shown = Math.round(pct);
        if (shown !== lastShown[key]) {                // 정수 %가 그대로면 호 길이도 그대로다
            lastShown[key] = shown;
            arc.setAttribute('stroke-dasharray', C);
            arc.setAttribute('stroke-dashoffset', C * (1 - shown / 100));
            val.textContent = shown + '%';
        }

        var lv = levelOf(key, pct);
        if (rowEl.getAttribute('data-lvl') !== lv) {
            rowEl.setAttribute('data-lvl', lv);
            tag.textContent = LABEL[lv];              // 색 + 텍스트 병기 (FR-MET-02)
        }

        // 임계 단계가 올라간 순간에만 통지 — 캐릭터 능동 발화(FR-CHR-04)의 트리거.
        // 첫 관측(prev=null)은 'ok' 기준으로 본다: 켤 때 이미 91% 인 기계도 한 번은 알려야
        // 한다(§8 "임계 초과 시 색·배지·캐릭터 발화 3중 통지"). 반복은 셸의 쿨다운이 막는다.
        var order = { ok: 0, warn: 1, crit: 2 };
        var prev = lvlNow[key] || 'ok';
        lvlNow[key] = lv;
        if ((lv === 'warn' || lv === 'crit') && order[lv] > order[prev]) {
            thresholdListeners.forEach(function (fn) {
                try { fn({ key: key, name: NAME[key], level: lv, label: LABEL[lv], pct: Math.round(pct) }); }
                catch (e) { /* noop */ }
            });
        }
    }

    function spark(values) {
        var el = $('net-spark');
        if (!el || !values.length) return;
        var max = Math.max.apply(null, values.concat([1]));
        var n = values.length;
        el.setAttribute('points', values.map(function (v, i) {
            var x = n === 1 ? 0 : (i / (n - 1)) * 100;
            var y = 33 - Math.max(0, Math.min(1, v / max)) * 32;
            return x.toFixed(1) + ',' + y.toFixed(1);
        }).join(' '));
    }

    function renderProcs(list) {
        var box = $('proc-list');
        if (!box) return;
        var rows = (list || []).slice(0, 3);          // FR-MET-05 상위 3행
        // 프로세스 스냅샷은 6초마다 바뀐다. 1초마다 같은 3행을 다시 만들 이유가 없다.
        var sig = rows.map(function (p) { return p.name + '|' + p.cpu + '|' + (p.memBytes || p.mem); }).join(';');
        if (sig === lastProcSig) return;
        lastProcSig = sig;
        box.textContent = '';
        if (!rows.length) {
            var e = document.createElement('div');
            e.className = 'prow empty-inline';
            e.textContent = '—';
            box.appendChild(e);
            return;
        }
        rows.forEach(function (p) {
            var r = document.createElement('div');
            r.className = 'prow';
            var n = document.createElement('span');
            n.className = 'pn'; n.textContent = p.name || '—'; n.title = p.name || '';
            var c = document.createElement('span');
            c.className = 'pv'; c.textContent = (p.cpu != null ? p.cpu.toFixed(1) : '—') + '%';
            var m = document.createElement('span');
            m.className = 'pv';
            m.textContent = p.memBytes != null ? (gib(p.memBytes) + ' GiB')
                          : (p.mem != null ? p.mem.toFixed(1) + '%' : '—');
            r.appendChild(n); r.appendChild(c); r.appendChild(m);
            box.appendChild(r);
        });
    }

    /** 메인 프로세스 스냅샷 1건 반영 (1초 주기 — FR-MET-06) */
    function apply(s) {
        if (!s || !s.ok) return;

        // ── CPU ── FR-MET-03: '8코어 · 3.8 GHz · 54℃'
        if (s.cpuCores) cpuStatic = { cores: s.cpuCores, ghz: s.cpuGhz };
        var cpuBits = [];
        if (cpuStatic && cpuStatic.cores) cpuBits.push(cpuStatic.cores + '코어');
        if (cpuStatic && cpuStatic.ghz) cpuBits.push(cpuStatic.ghz.toFixed(1) + ' GHz');
        // 온도 센서가 없는 환경(대부분의 데스크톱 Windows)에서 '온도 —' 를 붙이면 부제가
        // 한 줄을 넘겨 '… 온…' 으로 잘린다. NFR-CMN-01 은 '— 표기 또는 **섹션 숨김**'을
        // 허용하므로, 값이 아예 없으면 항목을 빼는 쪽이 읽기 좋다.
        if (s.cpuTemp != null) cpuBits.push(Math.round(s.cpuTemp) + '℃');
        gauge('cpu', s.cpu, cpuBits.join(' · '));

        // ── 메모리 ──
        gauge('mem',
            s.memTotal ? (s.memUsed / s.memTotal) * 100 : null,
            s.memTotal ? gib(s.memUsed) + ' / ' + gib(s.memTotal) + ' GiB' : null);

        // ── 디스크 ──
        gauge('disk',
            s.diskTotal ? (s.diskUsed / s.diskTotal) * 100 : null,
            s.diskTotal ? gib(s.diskUsed) + ' / ' + gib(s.diskTotal) + ' GiB · ' + (s.diskMount || '') : null);

        // ── 네트워크 (FR-MET-04) ──
        // 표본은 3초마다 갱신된다(메인 프로세스). 같은 값으로 스파크라인을 다시 그리면
        // polyline 재계산 + SVG 리페인트만 1초마다 반복된다.
        var netSig = s.netUp + '|' + s.netDown + '|' + s.ping;
        if (netSig !== lastNet) {
            lastNet = netSig;
            $('net-up').textContent = '↑ ' + rate(s.netUp);
            $('net-down').textContent = '↓ ' + rate(s.netDown);
            $('net-lat').textContent = s.ping != null ? s.ping + ' ms' : '지연 —';
            netHist.push((s.netUp || 0) + (s.netDown || 0));
            if (netHist.length > SPARK_N) netHist.shift();
            spark(netHist);
        }

        renderProcs(s.procs);
    }

    /** 자리만 먼저 잡는다(레이아웃 점프 방지). 값이 오기 전에는 '—'. */
    function init() {
        ['cpu', 'mem', 'disk'].forEach(function (k) { gauge(k, null, null); });
        renderProcs([]);
    }

    /** config.json 의 ui.second.thresholds 로 임계값 덮어쓰기 (D-3). 지표 수신과 독립. */
    function configure(cfg) {
        if (!(cfg && cfg.thresholds)) return;
        ['cpu', 'mem', 'disk'].forEach(function (k) {
            var t = cfg.thresholds[k];
            if (!t) return;
            if (t.warn != null) TH[k].warn = Number(t.warn);
            if (t.crit != null) TH[k].crit = Number(t.crit);
        });
    }

    window.JS2.metrics = {
        init: init,
        configure: configure,
        apply: apply,
        thresholds: function () { return TH; },
        onThreshold: function (fn) { thresholdListeners.push(fn); }
    };
})();
