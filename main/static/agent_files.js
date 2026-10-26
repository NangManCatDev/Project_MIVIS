/**
 * MIVIS — AI 에이전트 파일 워크스페이스 (로컬 파일 읽기 시각화).
 *
 * 웹 에이전트(agent_browser.js)의 로컬 파일판. AI 가 list_directory / read_file 도구를
 * 호출하면 백엔드(agent_tools.py)가 _send 로 아래 함수들을 호출해, 한 탭 안에서
 *   위 = 파일 트리/내용 뷰어(지금 보는 폴더 목록 또는 파일 내용),
 *   아래 = 활동 로그(📁 폴더 열기 · 📄 파일 읽기)
 * 가 가시적으로 흐른다. 파일 내용은 '타이핑하듯' 빠르게 스크롤되며, AI 가 근거로 쓴 줄은
 * 강조 표시된다(웹의 highlight_evidence 대응). 읽기 전용 — 쓰기/실행 없음.
 *
 * 백엔드(agent_tools)가 _send 로 호출:
 *   agentFileList(payload)  — {root, path, label, entries:[{name,type,size}]}
 *   agentFileRead(payload)  — {root, path, label, content, denied}
 *   agentFileReset()        — 새 작업 시작(로그/내용 비움)
 *   agentFileHighlight(items) — 근거 줄 강조(선택)  items:[{line|quote}]
 */
'use strict';

(function () {
    var seq = 0;
    var ws = null;   // { pid, lbl, log, viewer, title }
    var TYPING_MS = 14;   // 줄당 타이핑 간격(스크롤 연출)
    var _typingTimer = null;

    function el(tag, cls, text) {
        var e = document.createElement(tag);
        if (cls) e.className = cls;
        if (text != null) e.textContent = text;
        return e;
    }

    // ── 탭 + pane 생성(없으면) ────────────────────────────────────────────────
    function ensureWorkspace() {
        if (ws && document.getElementById(ws.pid)) return ws;
        var pid = 'pane-agentfiles-' + (++seq);

        var pane = el('div', 'pane agentfiles-pane');
        pane.id = pid;

        // 상단 바: 현재 경로 표시
        var bar = el('div', 'agentfiles-bar');
        var badge = el('span', 'agent-badge', 'FILE AGENT');
        var addr = el('input', 'agentfiles-addr');
        addr.type = 'text';
        addr.readOnly = true;
        bar.appendChild(badge);
        bar.appendChild(addr);

        // 뷰어(트리 또는 파일 내용)
        var viewer = el('div', 'agentfiles-viewer');
        viewer.appendChild(el('div', 'agentfiles-empty', 'AI 가 파일을 읽기 시작하면 여기에 표시됩니다…'));

        // 활동 로그
        var act = el('div', 'agent-activity');
        act.appendChild(el('div', 'agent-act-head', 'FILE AGENT ACTIVITY'));
        var log = el('div', 'agent-act-log');
        act.appendChild(log);

        pane.appendChild(bar);
        pane.appendChild(viewer);
        pane.appendChild(act);
        document.getElementById('panes').appendChild(pane);

        // 탭
        var stab = el('button', 'shell-tab');
        stab.dataset.pane = pid;
        var lbl = el('span', 'tab-label', 'AI 파일 읽기');
        var close = el('span', 'tab-close', '×');
        stab.appendChild(lbl);
        stab.appendChild(close);
        document.getElementById('shell-tabs').appendChild(stab);

        ws = { pid: pid, lbl: lbl, log: log, viewer: viewer, addr: addr };

        stab.addEventListener('click', function (ev) {
            if (ev.target === close) return;
            window.activatePane(pid);
        });
        close.addEventListener('click', function (ev) {
            ev.stopPropagation();
            if (_typingTimer) { clearInterval(_typingTimer); _typingTimer = null; }
            try { stab.remove(); pane.remove(); } catch (e) {}
            ws = null;
            window.activatePane('pane-shell');
        });
        return ws;
    }

    function addStep(icon, text) {
        if (!ws) return;
        var row = el('div', 'agent-act-step');
        row.appendChild(el('span', 'agent-act-icon', icon));
        row.appendChild(el('span', 'agent-act-text', text));
        ws.log.appendChild(row);
        ws.log.scrollTop = ws.log.scrollHeight;
    }

    function setAddr(label) {
        if (ws && label != null) ws.addr.value = label;
    }

    function clearViewer() {
        if (!ws) return;
        if (_typingTimer) { clearInterval(_typingTimer); _typingTimer = null; }
        ws.viewer.innerHTML = '';
    }

    // ── 백엔드가 호출하는 함수들 ──────────────────────────────────────────────

    // 새 작업 시작 — 로그/뷰어 초기화.
    //
    // ⚠ **없으면 만들지 않고, 포커스도 뺏지 않는다.** 예전에는 ensureWorkspace()로
    //   pane 을 만들고 activatePane 으로 화면을 가져갔다. 그 상태로 매 턴 부르면
    //   파일을 안 읽는 턴에도 빈 파일 탭이 튀어나오고 사용자가 보던 곳을 빼앗는다.
    //   그래서 아무도 부르지 못했고, 결과적으로 이 탭은 **몇 시간 전 내용을 그대로**
    //   달고 있었다(실측). 부작용을 없애야 부를 수 있다.
    window.agentFileReset = function () {
        if (!ws || !document.getElementById(ws.pid)) return true;
        clearViewer();
        ws.log.innerHTML = '';
        return true;
    };

    // 디렉터리 목록 표시. payload = {label, path, entries:[{name,type,size}]}
    window.agentFileList = function (payload) {
        ensureWorkspace();
        if (!ws) return true;
        var p = payload || {};
        if (!p.background) window.activatePane(ws.pid);   // 예약·BDI 는 뒤에서 — 보던 화면을 빼앗지 않는다
        setAddr(p.label || p.path || '');
        addStep('📁', '폴더 열기: ' + (p.label || p.path || '(루트 목록)'));
        clearViewer();

        var wrap = el('div', 'agentfiles-tree');
        var entries = Array.isArray(p.entries) ? p.entries : [];
        if (!entries.length) {
            wrap.appendChild(el('div', 'agentfiles-empty', '(빈 폴더)'));
        } else {
            entries.forEach(function (it) {
                var isDir = it && it.type === 'dir';
                var row = el('div', 'agentfiles-node' + (isDir ? ' is-dir' : ' is-file'));
                row.appendChild(el('span', 'agentfiles-node-icon', isDir ? '📁' : '📄'));
                row.appendChild(el('span', 'agentfiles-node-name', it.name + (isDir ? '/' : '')));
                if (!isDir && it.size != null) {
                    row.appendChild(el('span', 'agentfiles-node-size', _fmtSize(it.size)));
                }
                wrap.appendChild(row);
            });
        }
        ws.viewer.appendChild(wrap);
        return true;
    };

    // 파일 내용 표시(타이핑하듯 줄 단위로 흐름). payload = {label, path, content, denied}
    window.agentFileRead = function (payload) {
        ensureWorkspace();
        if (!ws) return true;
        var p = payload || {};
        if (!p.background) window.activatePane(ws.pid);
        setAddr(p.label || p.path || '');

        if (p.denied) {
            addStep('🚫', '접근 거부: ' + (p.label || p.path || ''));
            clearViewer();
            ws.viewer.appendChild(el('div', 'agentfiles-empty', String(p.content || '접근이 거부되었습니다.')));
            return true;
        }

        addStep('📄', '파일 읽기: ' + (p.label || p.path || ''));
        clearViewer();

        var pre = el('div', 'agentfiles-content');
        ws.viewer.appendChild(pre);

        var lines = String(p.content || '').split('\n');
        // 너무 길면 앞부분만 연출(전체 내용은 LLM 이 이미 받음). 화면 연출 상한.
        var MAX_LINES = 400;
        var shown = lines.slice(0, MAX_LINES);
        var truncated = lines.length > MAX_LINES;

        var i = 0;
        if (_typingTimer) { clearInterval(_typingTimer); _typingTimer = null; }
        _typingTimer = setInterval(function () {
            if (!ws || !document.getElementById(ws.pid)) {
                clearInterval(_typingTimer); _typingTimer = null; return;
            }
            if (i >= shown.length) {
                clearInterval(_typingTimer); _typingTimer = null;
                if (truncated) {
                    var more = el('div', 'agentfiles-line agentfiles-more',
                        '… (이하 ' + (lines.length - MAX_LINES) + '줄 생략 — AI 는 전체를 읽었습니다)');
                    pre.appendChild(more);
                }
                return;
            }
            var ln = el('div', 'agentfiles-line');
            ln.dataset.line = String(i + 1);
            ln.appendChild(el('span', 'agentfiles-ln', String(i + 1)));
            ln.appendChild(el('span', 'agentfiles-lt', shown[i] === '' ? ' ' : shown[i]));
            pre.appendChild(ln);
            pre.scrollTop = pre.scrollHeight;   // 타이핑하듯 따라 내려감
            i++;
        }, TYPING_MS);
        return true;
    };

    // 근거 줄 강조(선택) — items:[{line:번호} 또는 {quote:"본문조각"}]
    window.agentFileHighlight = function (items) {
        if (!ws) return true;
        var pre = ws.viewer.querySelector('.agentfiles-content');
        if (!pre || !Array.isArray(items)) return true;
        var firstHit = null;
        items.forEach(function (it) {
            if (!it) return;
            if (it.line != null) {
                var node = pre.querySelector('.agentfiles-line[data-line="' + it.line + '"]');
                if (node) { node.classList.add('hl'); if (!firstHit) firstHit = node; }
            } else if (it.quote) {
                var q = String(it.quote).trim();
                if (q.length < 2) return;
                var rows = pre.querySelectorAll('.agentfiles-line');
                for (var k = 0; k < rows.length; k++) {
                    var lt = rows[k].querySelector('.agentfiles-lt');
                    if (lt && lt.textContent.indexOf(q) !== -1) {
                        rows[k].classList.add('hl'); if (!firstHit) firstHit = rows[k];
                    }
                }
            }
        });
        if (firstHit) { try { firstHit.scrollIntoView({ behavior: 'smooth', block: 'center' }); } catch (e) {} }
        addStep('🖍', '근거 ' + items.length + '곳 표시');
        return true;
    };

    function _fmtSize(n) {
        n = Number(n) || 0;
        if (n < 1024) return n + ' B';
        if (n < 1024 * 1024) return (n / 1024).toFixed(1) + ' KB';
        return (n / 1048576).toFixed(1) + ' MB';
    }
})();
