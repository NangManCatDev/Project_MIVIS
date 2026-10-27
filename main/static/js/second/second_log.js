/**
 * MIVIS 세컨드 스크린 — 로그 (§3.4 FR-LOG)
 *
 * 요구사항 대응
 *   FR-LOG-01  레코드에 출처 기기 필드(deviceId). 시스템 이벤트는 null
 *   FR-LOG-02  전체 로그에 기기명 알약 태그를 메시지 앞에 배치 (S-12 해소)
 *   FR-LOG-03  레벨 4종 색 구분 + 텍스트 라벨 병기
 *   FR-LOG-04  검색 — 메시지 + 기기명, 입력 즉시
 *   FR-LOG-05  레벨 필터 — 전체 / 경고 / 오류
 *   FR-LOG-06  결과 0건 처리
 *   FR-LOG-07  신규 로그 자동 스크롤, 위로 스크롤 중이면 중단
 *   FR-LOG-08  보존 정책 — D-4 = 세션 한정 + 링버퍼(MAX 건). 디스크에 남기지 않는다.
 *   NFR-PRF-03 1만 건에서 필터 응답 100ms — 고정 행 높이 가상 스크롤
 *
 * 렌더는 innerHTML 이 아니라 DOM 노드로 만든다. 기기명·메시지가 외부(백엔드/기기)에서
 * 오므로 문자열 결합은 주입 경로가 된다.
 */
'use strict';

window.JS2 = window.JS2 || {};

(function () {
    var MAX = 5000;          // FR-LOG-08 링버퍼 상한 (D-4: 세션 한정)
    // .lg2 행 높이 — **CSS(--lg2-h)가 정본**이다. 여기 숫자를 다시 적지 않는다.
    // 두 곳에 적어 두면 글자 크기를 바꿀 때 반드시 어긋나고, 가상 스크롤이라
    // 어긋나면 행이 잘리거나 스크롤 위치가 밀린다(실제로 그렇게 됐었다).
    var ROW_H = (function () {
        try {
            var v = parseFloat(getComputedStyle(document.documentElement)
                .getPropertyValue('--lg2-h'));
            if (isFinite(v) && v > 0) return v;
        } catch (e) { /* 폴백 */ }
        return 34;
    })();
    var OVERSCAN = 6;

    var LEVELS = {
        INFO:  { cls: 'i',  label: 'INFO'  },
        OK:    { cls: 'ok', label: 'OK'    },
        WARN:  { cls: 'w',  label: 'WARN'  },
        ERROR: { cls: 'e',  label: 'ERROR' }
    };

    var all = [];            // {ts, level, message, deviceId, deviceName, hay}
    var view = [];           // 필터 통과 레코드 (참조 배열)
    var listeners = [];

    var q = '', lv = 'all';
    var stick = true;        // FR-LOG-07 자동 스크롤 여부
    var raf = 0, fallback = 0;

    var elViewport, elSpacer, elWindow, elEmpty, elCount, elTail, elSearch;

    function $(id) { return document.getElementById(id); }

    function hhmmss(ts) {
        var d = new Date(ts), p = function (n) { return String(n).padStart(2, '0'); };
        return p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds());
    }

    // ── 저장 ────────────────────────────────────────────────────────────────
    function add(level, message, deviceId, deviceName) {
        var rec = {
            ts: Date.now(),
            level: LEVELS[level] ? level : 'INFO',
            message: String(message == null ? '' : message),
            deviceId: deviceId || null,
            deviceName: deviceName || null
        };
        // 검색 대상 = 메시지 + 기기명 (FR-LOG-04)
        rec.hay = (rec.message + ' ' + (rec.deviceName || '')).toLowerCase();
        all.push(rec);
        if (all.length > MAX) all.splice(0, all.length - MAX);

        if (passes(rec)) {
            view.push(rec);
            if (view.length > MAX) view.splice(0, view.length - MAX);
            schedule();
        }
        listeners.forEach(function (fn) { try { fn(rec); } catch (e) { /* noop */ } });
        return rec;
    }

    function passes(rec) {
        if (lv === 'warn' && rec.level !== 'WARN') return false;
        if (lv === 'err' && rec.level !== 'ERROR') return false;
        if (q && rec.hay.indexOf(q) === -1) return false;
        return true;
    }

    function reindex() {
        // 1만 건 전수 스캔 — 문자열 비교만이라 수 ms. (NFR-PRF-03)
        view = q || lv !== 'all' ? all.filter(passes) : all.slice();
        render();
    }

    // ── 가상 스크롤 렌더 ─────────────────────────────────────────────────────
    // rAF 만으로 예약하면 창이 아직 첫 페인트 전이거나 가려져 있을 때 콜백이 밀려서
    // 부팅 직후 쌓인 로그가 화면에 안 나온다(저장소엔 있는데 목록은 0건). 타이머를
    // 폴백으로 함께 걸고 먼저 오는 쪽이 그린다.
    function schedule() {
        if (raf || fallback) return;
        raf = requestAnimationFrame(flush);
        fallback = setTimeout(flush, 120);
    }
    function flush() {
        if (raf) { cancelAnimationFrame(raf); raf = 0; }
        if (fallback) { clearTimeout(fallback); fallback = 0; }
        render();
    }

    function row(rec, forDevice) {
        var d = document.createElement('div');
        d.className = 'lg2 ' + LEVELS[rec.level].cls;

        var t = document.createElement('span');
        t.className = 't';
        t.textContent = hhmmss(rec.ts);

        var v = document.createElement('span');
        v.className = 'v';
        v.textContent = LEVELS[rec.level].label;      // 색 + 텍스트 병기 (FR-LOG-03)

        var m = document.createElement('span');
        m.className = 'm';
        // FR-LOG-02 기기명 알약 태그 — 기기별 로그 섹션에선 중복이라 생략
        if (!forDevice && rec.deviceName) {
            var s = document.createElement('span');
            s.className = 'dsrc';
            s.textContent = rec.deviceName;
            m.appendChild(s);
        }
        m.appendChild(document.createTextNode(rec.message));
        m.title = (rec.deviceName ? rec.deviceName + ' · ' : '') + rec.message;

        d.appendChild(t); d.appendChild(v); d.appendChild(m);
        return d;
    }

    function render() {
        if (!elViewport) return;

        var n = view.length;
        if (elCount) elCount.textContent = n + '건';

        // FR-LOG-06
        if (elEmpty) elEmpty.hidden = n !== 0;
        if (n === 0) {
            elSpacer.style.height = '0px';
            elWindow.textContent = '';
            return;
        }

        elSpacer.style.height = (n * ROW_H) + 'px';

        // 스크롤 위치는 **이번 목록 기준으로 clamp** 한다. 필터로 목록이 줄어든 직후
        // elViewport.scrollTop 은 아직 이전(더 긴) 목록의 값이라, 그대로 쓰면 first 가
        // last 를 넘어 화면에 한 줄도 안 그려진다 — '1428건인데 목록이 텅 빔' 증상.
        var h = elViewport.clientHeight || 1;
        // 바닥은 scrollHeight 로 잰다 — 뷰포트의 위아래 패딩(6px+6px)이 더해져서, 행 수로만 재면 바닥까지 12px 이
        // 남아 '따라가기'가 첫 넘침에 풀리고 '새 로그 ▼'를 눌러도 다시 떴다(감사).
        var maxTop = Math.max(0, Math.max(n * ROW_H, elViewport.scrollHeight) - h);
        if (stick) elViewport.scrollTop = maxTop;

        var top = Math.max(0, Math.min(elViewport.scrollTop, maxTop));
        var first = Math.max(0, Math.floor(top / ROW_H) - OVERSCAN);
        var last = Math.min(n, Math.ceil((top + h) / ROW_H) + OVERSCAN);

        var frag = document.createDocumentFragment();
        for (var i = first; i < last; i++) frag.appendChild(row(view[i], false));

        elWindow.textContent = '';
        elWindow.appendChild(frag);
        elWindow.style.transform = 'translateY(' + (first * ROW_H) + 'px)';
    }

    // ── 조회 ────────────────────────────────────────────────────────────────
    function forDevice(deviceId, limit) {
        var out = [];
        for (var i = all.length - 1; i >= 0 && (!limit || out.length < limit); i--) {
            if (all[i].deviceId === deviceId) out.push(all[i]);
        }
        return out;                                   // 최신순
    }
    function countFor(deviceId) {
        var c = 0;
        for (var i = 0; i < all.length; i++) if (all[i].deviceId === deviceId) c++;
        return c;
    }

    // ── 초기화 ──────────────────────────────────────────────────────────────
    function init() {
        elViewport = $('log-viewport');
        elSpacer   = $('log-spacer');
        elWindow   = $('log-window');
        elEmpty    = $('log-empty');
        elCount    = $('log-count');
        elTail     = $('log-tail');
        elSearch   = $('log-search');

        if (!elViewport) return;

        elViewport.addEventListener('scroll', function () {
            // 바닥에서 4px 이내면 '따라가기' 유지 (FR-LOG-07)
            var atBottom = elViewport.scrollHeight - elViewport.scrollTop - elViewport.clientHeight < 4;
            if (stick !== atBottom) {
                stick = atBottom;
                if (elTail) elTail.hidden = atBottom;
            }
            schedule();
        }, { passive: true });

        if (elTail) elTail.addEventListener('click', function () {
            stick = true; elTail.hidden = true;
            elViewport.scrollTop = elViewport.scrollHeight;
            render();
        });

        // FR-LOG-04 입력 즉시 필터
        if (elSearch) elSearch.addEventListener('input', function () {
            q = elSearch.value.trim().toLowerCase();
            reindex();
        });

        // FR-LOG-05 레벨 필터
        Array.prototype.forEach.call(document.querySelectorAll('.logtools [data-lv]'), function (b) {
            b.addEventListener('click', function () {
                lv = b.getAttribute('data-lv');
                Array.prototype.forEach.call(document.querySelectorAll('.logtools [data-lv]'), function (x) {
                    x.setAttribute('aria-pressed', String(x === b));
                });
                reindex();
            });
        });

        window.addEventListener('resize', schedule);
        render();
    }

    window.JS2.log = {
        init: init,
        add: add,
        forDevice: forDevice,
        countFor: countFor,
        levels: LEVELS,
        row: row,                                     // 기기 상세 섹션이 재사용
        size: function () { return all.length; },
        /** 로그 뷰로 돌아왔을 때 — 숨어 있는 동안(높이 0) 몇 줄만 그려 두었던 것을 다시 그린다. */
        refresh: function () { render(); },
        /** '전체 로그에서 보기' — 검색창에 기기명을 넣고 로그 뷰로 (FR-DTL-04) */
        searchFor: function (text) {
            if (elSearch) { elSearch.value = text || ''; q = String(text || '').trim().toLowerCase(); }
            reindex();
        },
        onAdd: function (fn) { listeners.push(fn); }
    };
})();
