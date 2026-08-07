/**
 * MIVIS — 알림 (§3.3 FR-NTF) + 상단 상태 표시 우선순위 (§3.2 FR-STA)
 *
 * ── 알림을 무엇으로 만드는가 ──
 * 발생원을 지어내지 않는다(P-2). 렌더러가 **실제로 받는 사건**만 알림이 된다:
 *
 *   응답 완료      finishStreaming        — 창이 비활성일 때만(보고 있으면 알림이 소음)
 *   작업 완료/실패  ttsTrainDone / ttsTrainError
 *   기기·임계      (세컨드 스크린 이벤트가 중계될 때 notify() 로 들어온다)
 *   목표 초기화    자정 롤오버 시 widgets.js 가 호출
 *
 * ── 창이 비활성일 때 (FR-NTF-06) ──
 * 인앱 알림과 **OS 알림을 함께** 띄운다. '보고 있지 않다'는 판정은 렌더러가 하지 않는다 —
 * 이 앱은 메인 창이 <webview> 브라우저 탭을 품고 있어서 포커스가 그 안에 있으면
 * document.hasFocus() 가 false 를 돌려준다(앱을 보고 있는데 알림이 뜬다).
 * 메인 프로세스가 창 상태를 window.__mivisWinFocused 로 알려 주고, 최종 판정은
 * api.os_notify 안에서 mainWin.isFocused() 로 한 번 더 한다.
 *
 * ── 상단 상태 (§3.2) ──
 * 4단 사다리로 고른다. 근거가 없으면 아래 단으로 내려가고, 마지막은 시간대 인사말이다.
 * 집중 모드 중에는 `집중 모드 · {현재 의도}` 가 전부를 대체한다.
 */
'use strict';

(function () {

    var MAX = 50;
    var items = [];          // {id, level, title, sub, ts, read}
    var seq = 1;

    function $(id) { return document.getElementById(id); }
    function el(tag, cls, text) {
        var e = document.createElement(tag);
        if (cls) e.className = cls;
        if (text != null) e.textContent = text;
        return e;
    }
    function hhmm(ts) {
        var d = new Date(ts), p = function (n) { return String(n).padStart(2, '0'); };
        return p(d.getHours()) + ':' + p(d.getMinutes());
    }

    // ════════════════════ 알림 ════════════════════

    function notify(level, title, sub) {
        var rec = {
            id: seq++,
            level: (['info', 'ok', 'warn', 'err'].indexOf(level) >= 0) ? level : 'info',
            title: String(title || ''),
            sub: sub ? String(sub) : '',
            ts: Date.now(),
            read: false
        };
        items.unshift(rec);
        if (items.length > MAX) items.length = MAX;
        renderBell();
        if (!$('npop').hidden) renderPop();
        mirrorToOs(rec);
        // 알림음(audio_chime.js) — 소리는 등급별로 다르다. 음소거·볼륨은 오디오 패널에서
        // 사용자가 정하고, 여기서는 판단하지 않는다(꺼져 있으면 조용히 false 를 돌려준다).
        if (window.MivisChime) { try { window.MivisChime.play(rec.level); } catch (e) { /* noop */ } }
        return rec.id;
    }

    /** 창이 보이고 있는가. 메인 프로세스가 알려 준 값이 진실이고, 없을 때만 폴백한다. */
    function windowFocused() {
        if (typeof window.__mivisWinFocused === 'boolean') return window.__mivisWinFocused;
        return document.hasFocus();
    }

    /** 창을 보고 있지 않을 때만 OS 알림을 함께 띄운다(FR-NTF-06).
     *  최종 게이트는 메인 프로세스에도 있다 — 여기서 새더라도 거기서 걸린다. */
    function mirrorToOs(rec) {
        if (windowFocused()) return;
        var a = (window.pywebview && window.pywebview.api) || null;
        if (!a || typeof a.os_notify !== 'function') return;
        try { a.os_notify('MIVIS · ' + rec.title, rec.sub || ''); } catch (e) { /* noop */ }
    }
    window.MivisNotify = notify;

    function unread() { return items.filter(function (i) { return !i.read; }).length; }

    function renderBell() {
        var bell = $('bell'), bdg = $('bell-badge');
        if (!bell) return;
        var n = unread();
        bell.classList.toggle('has', n > 0);
        // FR-NTF-02 — 쌓이면 경고색. 색 단독이 아니라 개수 배지와 함께다(P-3).
        bell.classList.toggle('many', n >= 5);
        if (bdg) {
            bdg.textContent = n > 99 ? '99+' : String(n);   // FR-NTF-01
            bdg.hidden = n === 0;
        }
        // FR-NTF-01 / NFR-A11Y-04 — 개수를 라벨에 반영
        bell.setAttribute('aria-label', n ? ('알림 ' + n + '건') : '알림 없음');
    }

    function renderPop() {
        var box = $('npop-list');
        if (!box) return;
        box.textContent = '';
        if (!items.length) {
            box.appendChild(el('div', 'empty', '알림이 없습니다'));
            return;
        }
        items.forEach(function (it) {
            var row = el('div', 'ni ' + it.level + (it.read ? ' read' : ''));
            row.appendChild(el('span', 'ni-dot'));
            var t = el('div', 'ni-t');
            t.appendChild(el('span', 'ni-h', it.title));
            if (it.sub) t.appendChild(el('span', 'ni-s', it.sub));
            row.appendChild(t);
            row.appendChild(el('span', 'ni-m mono', hhmm(it.ts)));
            var x = el('button', 'ni-x', '✕');            // FR-NTF-04 개별 제거
            x.type = 'button';
            x.setAttribute('aria-label', '이 알림 지우기');
            x.addEventListener('click', function (e) {
                e.stopPropagation();
                items = items.filter(function (o) { return o.id !== it.id; });
                renderBell(); renderPop();
            });
            row.appendChild(x);
            box.appendChild(row);
        });
    }

    function openPop(open) {
        var pop = $('npop'), bell = $('bell');
        if (!pop) return;
        pop.hidden = !open;
        if (bell) bell.setAttribute('aria-expanded', String(open));
        if (open) {
            renderPop();
            items.forEach(function (i) { i.read = true; });   // 열면 확인 처리
            setTimeout(renderBell, 60);
        }
    }

    // ════════════════════ 상단 상태 (§3.2) ════════════════════

    function greeting() {
        var h = new Date().getHours();
        if (h < 5)  return '늦은 시간입니다. 무리하지 마세요';
        if (h < 12) return '좋은 아침입니다';
        if (h < 18) return '오후에도 힘내세요';
        if (h < 23) return '저녁입니다';
        return '늦은 시간입니다. 무리하지 마세요';
    }

    /** 4단 사다리 — 위에서부터 근거가 있는 첫 항목을 쓴다. 없는 사실을 만들지 않는다. */
    function pickStatus() {
        // — 집중 모드는 전부를 대체 (§3.2 마지막 행 / FR-FOC-11)
        if (document.body.classList.contains('focus')) {
            var chip = $('stage-char');
            return { text: (chip && chip.textContent) || '집중 모드', level: 'info' };
        }
        // 1순위 — 경보(임계 초과·기기 장애·작업 실패). 미확인 오류 알림이 곧 경보다.
        var err = items.filter(function (i) { return !i.read && i.level === 'err'; });
        if (err.length) return { text: err[0].title, level: 'err' };
        var warn = items.filter(function (i) { return !i.read && i.level === 'warn'; });
        if (warn.length) return { text: warn[0].title, level: 'warn' };

        // 2순위 — 30분 내 일정. widgets.js 가 캘린더에서 채운다(없으면 null).
        if (window.MivisNextEvent) {
            var ev = window.MivisNextEvent();
            if (ev && ev.min != null && ev.min <= 30) {
                return { text: ev.title + '까지 ' + ev.min + '분', level: 'warn' };
            }
        }

        // 3순위 — 진행 중 작업 / 남은 할 일
        var bits = [];
        if (window.MivisBDI && window.MivisBDI.isRunning()) bits.push('AI 작업 실행 중');
        if (window.MivisTaskCount) {
            var n = window.MivisTaskCount();
            if (n) bits.push('할 일 ' + n + '건');
        }
        if (bits.length) return { text: bits.join(' · '), level: 'info' };

        // 4순위 — 인사말
        return { text: greeting(), level: 'idle' };
    }

    function renderStatus() {
        var e = $('status-text');
        if (!e) return;
        var s = pickStatus();
        if (e.textContent !== s.text) e.textContent = s.text;
        var area = $('status-area');
        if (area) area.setAttribute('data-level', s.level);
    }
    window.MivisRefreshStatus = renderStatus;

    // ════════════════════ 실제 신호에 연결 ════════════════════

    function wrap(name, after) {
        var orig = window[name];
        window[name] = function () {
            var r;
            if (typeof orig === 'function') r = orig.apply(this, arguments);
            try { after.apply(null, arguments); } catch (e) { /* noop */ }
            return r;
        };
    }

    function bind() {
        // 응답 완료 — 보고 있을 땐 알리지 않는다. 알림은 '놓친 것'을 위한 것이다.
        wrap('finishStreaming', function () {
            if (!windowFocused()) notify('ok', '응답이 도착했습니다', '메인 대화');
            renderStatus();
        });
        wrap('setThinking', function () { renderStatus(); });
        wrap('ttsTrainDone', function () { notify('ok', '음성 학습 완료', 'TTS 모델이 준비됐습니다'); });
        wrap('ttsTrainError', function (msg) { notify('err', '음성 학습 실패', msg || ''); });
    }

    document.addEventListener('DOMContentLoaded', function () {
        var bell = $('bell'), pop = $('npop');
        if (bell) {
            bell.addEventListener('click', function (e) {
                e.stopPropagation();
                openPop(pop.hidden);
            });
        }
        var clr = $('npop-clear');
        if (clr) clr.addEventListener('click', function () {   // FR-NTF-04 모두 지우기
            items = []; renderBell(); renderPop();
        });
        document.addEventListener('click', function (e) {
            if (pop && !pop.hidden && !pop.contains(e.target) && e.target !== bell) openPop(false);
        });
        document.addEventListener('keydown', function (e) {
            if (e.key === 'Escape' && pop && !pop.hidden) { openPop(false); if (bell) bell.focus(); }
        });

        setTimeout(bind, 140);        // chat.js 전역이 준비된 뒤에 감싼다
        renderBell(); renderStatus();
        setInterval(renderStatus, 20000);
    });
})();
