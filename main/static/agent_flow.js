/**
 * MIVIS — AI 작업 과정 타임라인 (채팅 pane 인라인).
 *
 * **왜 만들었나.** 도구를 쓰는 턴은 첫 글자가 나오기까지 45~81초가 걸리는데(실측),
 * 그동안 채팅 탭에는 아무것도 없었다. 과정이 없는 게 아니라 **다른 탭에 흩어져** 있었다 —
 * 웹은 agent_browser.js 탭, 파일은 agent_files.js 탭, 상태바는 bdi_progress.js.
 * 사용자가 보고 있는 곳에는 최종 답만 떨어졌다.
 *
 * 이 모듈은 백엔드의 단일 푸시 `agentStep` 을 받아 **채팅 pane 안에** 한 줄씩 쌓는다.
 *   agentStep {cid, id, phase:'start'|'ok'|'fail', kind, name, label, detail, ms, size}
 *
 * 설계 결정 셋:
 *
 * 1. **버블 안이 아니라 버블 바깥 형제**로 붙인다. chat.js 는 스트리밍 중
 *    `.page-body` 를 textContent 로, 완료 시 innerHTML 로 **두 번 통째로 덮는다**.
 *    안에 넣으면 지워진다. 선례는 window.addHistoryDivider.
 * 2. **getElementById 금지.** chat_tab.js 가 복제 pane 의 id 를 제거하고 동명 class 로
 *    바꾸므로, id 로 찾으면 복제 탭에서 조용히 안 보인다(현행 setThinking 의 버그).
 *    cid → pane 은 chat.js 의 chatAreaOf 로 얻는다.
 * 3. 끝나면 **한 줄로 접는다.** 대화가 길어질수록 과거 턴의 과정은 잡음이라,
 *    펼침은 클릭했을 때만.
 */
'use strict';

(function () {
    var flows = {};          // cid -> {box, list, head, rows:{seq:el}, n:0, t0, done}

    function el(tag, cls, text) {
        var e = document.createElement(tag);
        if (cls) e.className = cls;
        if (text != null) e.textContent = text;
        return e;
    }

    function areaOf(cid) {
        // chat.js 가 노출한 cid→chat-area 해석기. 없으면(로드 순서 문제) 활성 pane 폴백.
        if (typeof window.chatAreaOf === 'function') {
            try { return window.chatAreaOf(cid); } catch (e) { /* noop */ }
        }
        return document.querySelector('.pane.active .chat-area, .pane.active #chat-area')
            || document.querySelector('.chat-area, #chat-area');
    }

    // 갈래별 아이콘. 색은 CSS(.fl-ic-<kind>)가 정한다.
    var ICON = {
        llm: '🧠', web: '🌐', file: '📄', cal: '🗓', map: '🧭', bdi: '◆', tool: '⚙',
    };

    function ensureFlow(cid) {
        var f = flows[cid];
        if (f && f.box && f.box.isConnected) return f;
        var area = areaOf(cid);
        if (!area) return null;

        var box = el('div', 'flow');
        var head = el('button', 'flow-head');
        head.type = 'button';
        head.appendChild(el('span', 'flow-title', '작업 중…'));
        head.appendChild(el('span', 'flow-sum', ''));
        var list = el('div', 'rc-steps flow-list');   // 아이콘칩+연결선 레일 재사용
        box.appendChild(head);
        box.appendChild(list);
        head.addEventListener('click', function () { box.classList.toggle('folded'); });

        area.appendChild(box);
        area.scrollTop = area.scrollHeight;
        f = flows[cid] = { box: box, list: list, head: head, rows: {}, n: 0,
                           t0: Date.now(), done: false, fails: 0 };
        return f;
    }

    function rowFor(f, rec) {
        var key = String(rec.id);
        var r = f.rows[key];
        if (r) return r;
        var row = el('div', 'rc-step flow-step');
        var ic = el('div', 'rc-step-ic fl-ic-' + (rec.kind || 'tool'),
                    ICON[rec.kind] || ICON.tool);
        var body = el('div', 'rc-step-body');
        body.appendChild(el('span', 'rc-step-act', rec.label || rec.name || '작업'));
        if (rec.detail) body.appendChild(el('span', 'rc-step-det', rec.detail));
        var d = el('span', 'rc-step-d', '…');
        row.appendChild(ic); row.appendChild(body); row.appendChild(d);
        f.list.appendChild(row);
        r = f.rows[key] = { row: row, d: d, body: body };
        f.n++;
        return r;
    }

    function fmtMs(ms) {
        if (ms == null) return '';
        return ms >= 1000 ? (ms / 1000).toFixed(1) + 's' : ms + 'ms';
    }

    function fmtSize(n) {
        if (!n) return '';
        return n < 1024 ? n + '자' : (n / 1024).toFixed(1) + 'KB';
    }

    /** 백엔드 푸시 진입점. Py→JS 단방향이라 allowlist 불필요(bdiUpdate 선례). */
    window.agentStep = function (rec) {
        try {
            if (!rec || !rec.name) return;
            var cid = rec.cid || null;
            var f = ensureFlow(cid);
            if (!f) return;
            if (f.done) {                       // 새 턴이 시작됐다 — 이전 것을 접고 새로 연다
                resetFlow(cid);
                f = ensureFlow(cid);
                if (!f) return;
            }
            var r = rowFor(f, rec);
            if (rec.phase === 'start') {
                r.row.classList.add('is-run');
                return;
            }
            r.row.classList.remove('is-run');
            if (rec.phase === 'fail') {
                r.row.classList.add('is-fail');
                f.fails++;
                // 실패는 이유가 보여야 한다 — "그냥 안 됐다" 는 사용자가 못 고친다.
                if (!r.body.querySelector('.flow-err')) {
                    r.body.appendChild(el('span', 'rc-step-det flow-err', '실패'));
                }
            } else {
                r.row.classList.add('is-ok');
            }
            var bits = [];
            if (rec.size) bits.push(fmtSize(rec.size));
            if (rec.ms != null) bits.push(fmtMs(rec.ms));
            r.d.textContent = bits.join(' · ');
            var area = areaOf(cid);
            if (area) area.scrollTop = area.scrollHeight;
        } catch (e) { /* 시각화가 대화를 멈추면 안 된다 */ }
    };

    /** 다른 워크스페이스(agent_browser/agent_files)가 자기 로그를 이쪽에도 비춘다. */
    window.MivisFlow = {
        mirror: function (kind, label, detail, cid) {
            window.agentStep({ cid: cid || null, id: 'm' + (Date.now() % 100000),
                               phase: 'ok', kind: kind, name: label,
                               label: label, detail: detail || '' });
        },
        finish: finishFlow,
        reset: resetFlow,
        active: function (cid) { return !!flows[cid || null]; },
    };

    /** 턴이 끝났다 — 한 줄 요약으로 접는다. 지우지는 않는다(근거를 남긴다). */
    function finishFlow(cid) {
        var f = flows[cid];
        if (!f || !f.box || f.done) return;
        f.done = true;
        var secs = ((Date.now() - f.t0) / 1000).toFixed(1);
        var t = f.head.querySelector('.flow-title');
        var s = f.head.querySelector('.flow-sum');
        if (t) t.textContent = f.fails ? '작업 완료 (실패 ' + f.fails + ')' : '작업 완료';
        if (s) s.textContent = f.n + '단계 · ' + secs + 's';
        if (f.fails) f.box.classList.add('has-fail');
        f.box.classList.add('folded');
        // 남은 진행 중 행은 닫아 준다 — 돌다 만 것처럼 보이면 안 된다.
        Object.keys(f.rows).forEach(function (k) {
            f.rows[k].row.classList.remove('is-run');
        });
    }

    function resetFlow(cid) {
        var f = flows[cid];
        if (f && f.box) finishFlow(cid);
        delete flows[cid];
    }

    // ── 채팅 수명주기에 연결 ────────────────────────────────────────────────
    // chat.js 를 고치지 않고 전역을 감싼다. 원본을 **먼저** 부르므로 우리가 실패해도
    // 채팅이 멈추지 않는다(bdi_progress.js 의 wrap 과 같은 패턴).
    function wrap(name, after) {
        var orig = window[name];
        window[name] = function () {
            var r;
            if (typeof orig === 'function') r = orig.apply(this, arguments);
            try { after.apply(null, arguments); } catch (e) { /* noop */ }
            return r;
        };
    }

    document.addEventListener('DOMContentLoaded', function () {
        // 답변이 끝나면 접는다. cid 는 chat.js 가 두 번째 인자로 준다.
        wrap('finishStreaming', function (messageId, cid) { finishFlow(cid || null); });
        // 새 사용자 메시지 = 새 턴. 이전 턴 타임라인을 닫고 다음 것을 받을 준비.
        wrap('addUserMessage', function (message, _x, cid) { resetFlow(cid || null); });
    });
})();
