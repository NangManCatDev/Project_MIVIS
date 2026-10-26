/**
 * MIVIS — BDI 실행 진행바 (§3.8 FR-BDI)
 *
 * 에이전트가 BDI 구조라 실행 계획이 사전에 확정되지 않는다. 그래서 설계서는
 * **고정 단계 스테퍼를 금지**한다(FR-BDI-01/02): 진행은 부정형(indeterminate)이고,
 * 액션 큐는 실행 중에 늘었다 줄었다 한다.
 *
 * ── 무엇을 근거로 그리는가 ──
 * 백엔드에는 아직 runStart/actAdd/actGo 같은 **액션 큐 이벤트가 없다**. 그래서 이 모듈은
 * 단계를 추론하거나 지어내지 않고, 렌더러가 이미 받고 있는 실제 푸시에만 반응한다:
 *
 *   setThinking(true)        → 실행 시작
 *   bdiUpdate(state)         → B/D/I 태그 · 현재 의도
 *   agent* 푸시(도구 호출)    → 액션 하나 추가/진행
 *   startMivisStreaming      → '응답 생성' 액션
 *   finishStreaming          → 실행 종료
 *
 * 신호가 없으면 '대기 중'이라고 쓴다. 없는 진행을 그리는 것보다 낫다(P-2).
 * 아래 actLoop/actFail/actReplan 은 **백엔드가 그 이벤트를 갖게 되면 바로 켜지도록**
 * 공개해 둔 진입점이다. 지금은 아무도 호출하지 않으므로 화면에 나타나지 않는다.
 */
'use strict';

(function () {

    var MAX_VISIBLE = 6;          // FR-BDI-07 — 초과하면 완료분을 '완료 N' 으로 접는다
    var END_HOLD_MS = 2600;       // 끝난 뒤 결과를 잠깐 남겨 둔다

    var ACT = [];                 // {name, state:'queue'|'cur'|'done'|'fail', loop, kind, ms}
    var curA = -1;
    var running = false;
    var t0 = 0, tick = 0, endTimer = 0;
    var bdi = { b: null, d: null, i: null };

    function $(id) { return document.getElementById(id); }
    function el(tag, cls, text) {
        var e = document.createElement(tag);
        if (cls) e.className = cls;
        if (text != null) e.textContent = text;
        return e;
    }

    // ── 실행 수명주기 ────────────────────────────────────────────────────────

    function runStart(intent) {
        if (endTimer) { clearTimeout(endTimer); endTimer = 0; }
        // 백그라운드 작업이 도는 중이면 그 진행(큐·경과 시간)을 지우지 않는다 — runEnd 에만 있던 보호를
        // 여기에도. 아무 말이나 한 번 하면 작업 진행이 사라지고 시간이 0 부터 다시 셌다(감사).
        if (!(running && bgCount() > 0)) {
            ACT = []; curA = -1;
            t0 = Date.now();
        }
        running = true;
        setIntent(intent || null);
        var bar = $('stbar');
        if (bar) bar.setAttribute('data-run', '1');
        if (!tick) tick = setInterval(paintElapsed, 100);   // FR-BDI-08 0.1초 단위
        render();
    }

    // 지금 돌고 있는 백그라운드 run 들. {run_id: goal}
    // **왜 필요한가.** 액션 큐는 전역 하나뿐이고 이미 채팅 턴에 결박돼 있다
    // (setThinking→runStart, finishStreaming→runEnd). 백그라운드 run 이 도는 중에
    // 사용자가 아무 말이나 한 번 하면, 그 턴이 끝나며 runEnd 가 큐를 비워
    // **돌고 있는 작업의 진행이 화면에서 사라진다.** 그래서 채팅 턴발 runEnd 는
    // 백그라운드가 남아 있으면 정리하지 않는다 (ORC-513-c).
    var BG = {};
    function bgCount() { var n = 0; for (var k in BG) if (BG.hasOwnProperty(k)) n++; return n; }

    function runEnd(text, force) {
        if (!running) return;
        if (!force && bgCount() > 0) return;   // 백그라운드가 아직 돈다 — 큐를 비우지 않는다
        running = false;
        if (tick) { clearInterval(tick); tick = 0; }
        // 남은 큐를 완료로 닫는다 — 실패는 그대로 둔다(FR-BDI-06: 경고색으로 잔존).
        ACT.forEach(function (a) { if (a.state === 'queue' || a.state === 'cur') a.state = 'done'; });
        curA = -1;
        render();
        if (text) setIntent(text);
        endTimer = setTimeout(function () {
            var bar = $('stbar');
            if (bar) bar.setAttribute('data-run', '0');
            ACT = []; render(); setIntent(null);
        }, END_HOLD_MS);
    }

    // ── 액션 큐 (FR-BDI-02~06) ───────────────────────────────────────────────

    function actAdd(name) {
        ACT.push({ name: String(name || '작업'), state: 'queue', loop: 1 });
        render();
        return ACT.length - 1;
    }
    /** 같은 이름이 이미 큐에 있으면 새 항목 대신 ×N 을 올린다 (FR-BDI-03). */
    function actGo(name) {
        if (!running) runStart(null);
        var idx = -1;
        for (var i = ACT.length - 1; i >= 0; i--) {
            if (ACT[i].name === name && ACT[i].state !== 'fail') { idx = i; break; }
        }
        if (idx === -1) idx = actAdd(name);
        else if (ACT[idx].state === 'done') ACT[idx].loop++;
        if (curA >= 0 && ACT[curA] && ACT[curA].state === 'cur') {
            ACT[curA].state = 'done';
            ACT[curA].ms = ((Date.now() - t0) / 1000).toFixed(1);
        }
        ACT[idx].state = 'cur';
        curA = idx;
        render();
        return idx;
    }
    function actFail(idx, msg) {
        var a = (typeof idx === 'number') ? ACT[idx] : ACT[curA];
        if (!a) return;
        a.state = 'fail';
        if (msg) a.msg = String(msg);
        if (ACT[curA] === a) curA = -1;
        render();
    }
    function actLoop(idx) {
        var a = (typeof idx === 'number') ? ACT[idx] : ACT[curA];
        if (a) { a.loop = (a.loop || 1) + 1; render(); }
    }
    /** 재계획은 1급 이벤트다 (FR-BDI-04) — 큐에 사유와 함께 남는다. */
    function actReplan(reason) {
        ACT.push({ name: reason ? ('재계획 · ' + reason) : '재계획', state: 'done', loop: 1, kind: 'replan' });
        render();
    }

    // ── 의도 · B/D/I 태그 (FR-BDI-05) ────────────────────────────────────────

    function setIntent(text) {
        var e = $('stbar-intent');
        if (e) e.textContent = text || (running ? '실행 중' : '대기 중');
        // 집중 모드에선 캐릭터가 없어 이 문구가 유일한 진행 신호다 (FR-FOC-11)
        if (window.MivisFocusIntent) window.MivisFocusIntent(running ? (text || '실행 중') : null);
    }

    function setBDI(state) {
        if (!state) return;
        var facts = (state.beliefs && state.beliefs.facts) || [];
        var items = (state.desires && state.desires.items) || [];
        bdi.b = facts.length ? (facts.length + '개') : null;
        bdi.d = items.length ? (items[0].text || items[0]) : null;
        bdi.i = (state.intention && state.intention.action) || null;
        renderTags();
        if (bdi.i && running) setIntent(bdi.i);
    }

    function renderTags() {
        var box = $('stbar-bdi');
        if (!box) return;
        box.textContent = '';
        [['B', bdi.b, '기억'], ['D', bdi.d, '목표'], ['I', bdi.i, '의도']].forEach(function (p) {
            var t = el('span', 'bdit' + (p[1] ? '' : ' off'));
            t.appendChild(el('b', null, p[0]));
            t.appendChild(el('span', null, p[1] ? String(p[1]) : '—'));
            t.title = p[2] + (p[1] ? ': ' + p[1] : ' 없음');
            box.appendChild(t);
        });
    }

    // ── 렌더 ────────────────────────────────────────────────────────────────

    function paintElapsed() {
        var e = $('stbar-ms');
        if (e) e.textContent = ((Date.now() - t0) / 1000).toFixed(1) + 's';
    }

    function render() {
        var q = $('stbar-q');
        if (!q) return;
        q.textContent = '';

        // FR-BDI-07 — 6개를 넘으면 앞쪽 완료분을 접는다. 현재 액션은 절대 접지 않는다.
        var list = ACT, folded = 0;
        if (ACT.length > MAX_VISIBLE) {
            var keepFrom = Math.max(0, ACT.length - MAX_VISIBLE);
            if (curA >= 0 && curA < keepFrom) keepFrom = curA;
            folded = keepFrom;
            list = ACT.slice(keepFrom);
        }
        if (folded > 0) q.appendChild(el('div', 'act fold', '완료 ' + folded));

        list.forEach(function (a) {
            var row = el('div', 'act ' + a.state + (a.kind ? ' ' + a.kind : ''));
            row.appendChild(el('span', 'act-i', a.kind === 'replan' ? '↻'
                : a.state === 'done' ? '✓' : a.state === 'fail' ? '!' : a.state === 'cur' ? '▸' : '·'));
            row.appendChild(el('span', 'act-n', a.name));
            if (a.loop > 1) row.appendChild(el('span', 'act-x', '×' + a.loop));
            // durMs = 그 도구 **한 번**의 실행 시간(백엔드 on_tool_call 제공).
            // a.ms = run 시작 이후 **누적 초**(프런트 자체 계산). 둘은 다른 값이다.
            if (a.durMs != null) row.appendChild(el('span', 'act-t', a.durMs + 'ms'));
            else if (a.ms) row.appendChild(el('span', 'act-t', a.ms + 's'));
            if (a.msg) row.title = a.msg;
            q.appendChild(row);
        });

        if (!ACT.length) q.appendChild(el('div', 'act empty-inline', running ? '액션 대기' : '대기 중'));
    }

    // ── 백엔드 bdiAct 어댑터 ─────────────────────────────────────────────────
    // 설계서 §13.3 은 payload {run_id, name, state, elapsed_ms} 를 보내지만
    // 이 모듈의 실물 시그니처는 actGo(name) / actFail(idx, msg) / actLoop(idx) 다.
    // actFail·actLoop 는 **숫자 인덱스**를 받고, 숫자가 아니면 엉뚱한 현재 액션을
    // 칠한다. 그래서 이름->인덱스 변환을 여기서 해 준다 (ORC-513-b).

    function actIndexOf(name) {
        for (var i = ACT.length - 1; i >= 0; i--) {
            if (ACT[i].name === name) return i;
        }
        return -1;
    }

    function onBdiAct(rec) {
        if (!rec || !rec.name) return;
        var st = rec.state || 'go';
        var idx;
        if (st === 'fail' || st === 'loop') {
            idx = actIndexOf(rec.name);
            if (idx === -1) idx = actGo(rec.name);      // 없으면 만들고 나서 표시
            if (st === 'fail') actFail(idx, rec.msg);
            else actLoop(idx);
        } else {
            idx = actGo(rec.name);
        }
        if (idx >= 0 && ACT[idx] && rec.elapsed_ms != null) {
            ACT[idx].durMs = rec.elapsed_ms;
            render();
        }
    }

    // ── 실제 신호에 연결 ─────────────────────────────────────────────────────
    // 기존 전역 핸들러를 감싼다. 원본을 반드시 먼저 호출한다 — 우리가 실패해도
    // 채팅이 멈추면 안 된다.
    function wrap(name, before, after) {
        var orig = window[name];
        window[name] = function () {
            if (before) { try { before.apply(null, arguments); } catch (e) { /* noop */ } }
            var r;
            if (typeof orig === 'function') r = orig.apply(this, arguments);
            if (after) { try { after.apply(null, arguments); } catch (e) { /* noop */ } }
            return r;
        };
    }

    function bind() {
        // 턴의 끝은 finishStreaming 만이 아니다 — 첫 글자 전에 실패하면(429·예외) 백엔드는 setThinking(false) 만
        // 보낸다. 그때도 끝내야 진행바가 '실행 중'으로 굳어 시간이 계속 오르지 않는다(감사).
        wrap('setThinking', function (isThinking) {
            if (isThinking) runStart(null); else runEnd(null);
        });
        wrap('startMivisStreaming', function () { actGo('응답 생성'); });
        wrap('finishStreaming', function () { runEnd(null); });
        wrap('bdiUpdate', function (state) { setBDI(state); });

        // 도구 호출 = 실제 액션. 각 푸시가 곧 근거다.
        [['agentWrite', '에이전트 작업'],
         ['agentFileList', '파일 목록'],
         ['agentFileRead', '파일 읽기'],
         ['agentFileHighlight', '파일 강조'],
         ['openAgentWebPage', '웹 페이지 열기'],
         ['navigateAgentWebPage', '웹 이동'],
         ['readAgentWebPage', '웹 본문 읽기'],
         ['agentHighlight', '본문 강조'],
         ['playYoutube', '영상 재생']
        ].forEach(function (p) { wrap(p[0], function () { actGo(p[1]); }); });
    }

    // ── 백엔드 bdiRun / bdiReplan 어댑터 ────────────────────────────────────
    // ⚠ start 와 end 는 **다른 함수**다. runStart 는 시작 전용이라 ACT=[]·curA=-1 로
    //   큐를 비운다 — end 를 runStart 로 보내면 방금 끝난 실행이 리셋된다(ORC-513-a).
    //   그리고 runStart/runEnd 는 payload 객체가 아니라 **화면에 그대로 찍히는
    //   문자열 1개**를 받는다. 객체를 넘기면 [object Object] 가 표시된다.
    function onBdiRun(rec) {
        if (!rec || !rec.run_id) return;
        var phase = rec.phase || 'start';
        // 'AI 작업' 패널에도 같은 사건을 넘긴다. 그 패널은 공급원이 없어 늘
        // "실행 중인 AI 작업이 없습니다" 였는데, 백그라운드 run 이 바로 그 데이터다.
        if (window.MivisPanels && MivisPanels.aiJob) {
            try {
                MivisPanels.aiJob(rec.run_id, {
                    name: rec.goal || rec.intention_id || '작업',
                    state: phase === 'start' ? 'run'
                         : phase === 'end' ? 'done'
                         : phase === 'cancelled' ? 'wait' : 'fail',
                    stage: phase === 'start' ? '진행 중…' : (rec.summary || ''),
                });
            } catch (e) { /* noop */ }
        }
        if (phase === 'start') {
            BG[rec.run_id] = rec.goal || '작업';
            if (!running) runStart(rec.goal || '작업');
            else setIntent(rec.goal || '작업');
            return;
        }
        delete BG[rec.run_id];
        var label = (phase === 'cancelled') ? '중단됨'
                  : (phase === 'failed') ? ('실패 · ' + (rec.summary || ''))
                  : (rec.summary || '완료');
        if (phase === 'failed' && curA >= 0) actFail(curA, rec.summary || '실패');
        // 백그라운드가 다 끝났을 때만 큐를 정리한다.
        if (bgCount() === 0) runEnd(label, true);
        else setIntent(label);
    }

    function onBdiReplan(rec) {
        if (!rec) return;
        actReplan(typeof rec === 'string' ? rec : (rec.reason || ''));
    }

    // 백엔드 푸시 진입점. preload 가 window[fn] 을 그대로 부르므로 allowlist 불필요.
    window.bdiAct = onBdiAct;
    window.bdiRun = onBdiRun;
    window.bdiReplan = onBdiReplan;

    window.MivisBDI = {
        runStart: runStart, runEnd: runEnd,
        actAdd: actAdd, actGo: actGo, actFail: actFail,
        actLoop: actLoop, actReplan: actReplan,
        actIndexOf: actIndexOf,          // 이름->인덱스 (ORC-513-b)
        isRunning: function () { return running; },
        bgRuns: function () { return bgCount(); }
    };

    document.addEventListener('DOMContentLoaded', function () {
        // chat.js 등이 전역을 정의한 뒤에 감싼다.
        setTimeout(function () { bind(); renderTags(); render(); setIntent(null); }, 120);
    });
})();
