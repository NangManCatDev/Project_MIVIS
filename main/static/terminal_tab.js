/**
 * MIVIS — 중앙 셸 터미널 탭 (APPS → Terminal)
 *
 * 하단 CONSOLE(terminal.js, 싱글톤) 과 별개로, APPS 런처의 Terminal 을 누르면 중앙
 * #shell-tabs 에 풀사이즈 터미널 탭이 열린다. 탭마다 독립 세션(cwd/히스토리)을 가지며
 * 백엔드는 동일하게 Python(JsApi.term_init / term_run, PowerShell). browser.js 와 같은
 * 탭 시스템(window.activatePane / #panes / #shell-tabs)을 재사용한다.
 */
'use strict';

(function () {
    var seq = 0;

    function api() { return (window.pywebview && window.pywebview.api) || null; }

    function writeLine(out, text, cls) {
        var line = document.createElement('div');
        line.className = 'term-line' + (cls ? ' ' + cls : '');
        line.textContent = text;
        out.appendChild(line);
        out.scrollTop = out.scrollHeight;
        return line;
    }

    window.openTerminalTab = function (label) {
        seq += 1;
        var tabId = 'term-' + seq;
        var pid = 'pane-' + tabId;

        // ── 페인: cwd 헤더 + 출력 + 입력줄 ──
        var pane = document.createElement('div');
        pane.className = 'pane terminal-pane';
        pane.id = pid;

        var bar = document.createElement('div');
        bar.className = 'editor-bar';
        var cwdEl = document.createElement('span');
        cwdEl.className = 'ed-path';
        cwdEl.textContent = '…';
        bar.appendChild(cwdEl);

        var out = document.createElement('div');
        out.className = 'term-output';

        var inputline = document.createElement('div');
        inputline.className = 'term-inputline';
        var prompt = document.createElement('span');
        prompt.className = 'term-prompt';
        prompt.textContent = 'PS>';
        var input = document.createElement('input');
        input.className = 'term-input';
        input.type = 'text';
        input.autocomplete = 'off';
        input.spellcheck = false;
        input.placeholder = '명령을 입력하고 Enter (clear: 화면 정리)';
        inputline.appendChild(prompt);
        inputline.appendChild(input);

        pane.appendChild(bar);
        pane.appendChild(out);
        pane.appendChild(inputline);
        document.getElementById('panes').appendChild(pane);

        // ── 탭 ──
        var tab = document.createElement('button');
        tab.className = 'shell-tab';
        tab.dataset.pane = pid;
        var lbl = document.createElement('span');
        lbl.className = 'tab-label';
        lbl.textContent = label || 'Terminal';
        var close = document.createElement('span');
        close.className = 'tab-close';
        close.textContent = '×';
        tab.appendChild(lbl);
        tab.appendChild(close);
        document.getElementById('shell-tabs').appendChild(tab);

        // ── 세션 상태 (탭마다 독립) ──
        var cwd = '';
        var hist = [];
        var histIdx = -1;
        var running = false;

        function setCwd(p) { cwd = p || cwd; cwdEl.textContent = cwd; cwdEl.title = cwd; }

        function run(cmd) {
            var a = api();
            if (!a || !a.term_run) { writeLine(out, '콘솔 백엔드를 사용할 수 없습니다.', 'term-err'); return; }
            writeLine(out, 'PS ' + cwd + '> ' + cmd, 'term-echo');
            running = true;
            input.disabled = true;
            var runningLine = writeLine(out, '실행 중…', 'term-running');
            a.term_run(cmd, cwd).then(function (res) {
                if (runningLine) runningLine.remove();
                running = false; input.disabled = false; input.focus();
                if (!res) { writeLine(out, '(응답 없음)', 'term-err'); return; }
                if (res.cwd) setCwd(res.cwd);
                if (res.output) writeLine(out, res.output);
                if (res.error) writeLine(out, res.error, 'term-err');
            }).catch(function () {
                if (runningLine) runningLine.remove();
                running = false; input.disabled = false;
                writeLine(out, '명령 실행 중 오류가 발생했습니다.', 'term-err');
            });
        }

        input.addEventListener('keydown', function (ev) {
            // 조합 중 Enter 에 칸을 비우면 확정되는 음절이 빈 칸에 다시 들어가 다음 명령 앞에 붙었다(감사).
            if (ev.isComposing || ev.keyCode === 229) return;   // 한글 조합 중의 Enter/Esc 는 IME 몫
            if (ev.key === 'Enter') {
                ev.preventDefault();
                if (running) return;
                var raw = input.value;
                input.value = '';
                var cmd = raw.trim();
                if (!cmd) return;
                hist.push(raw);
                histIdx = hist.length;
                if (cmd === 'clear' || cmd === 'cls') { out.innerHTML = ''; return; }
                run(cmd);
            } else if (ev.key === 'ArrowUp') {
                if (!hist.length) return;
                ev.preventDefault();
                histIdx = Math.max(0, histIdx - 1);
                input.value = hist[histIdx] || '';
            } else if (ev.key === 'ArrowDown') {
                if (!hist.length) return;
                ev.preventDefault();
                histIdx = Math.min(hist.length, histIdx + 1);
                input.value = hist[histIdx] || '';
            }
        });
        pane.addEventListener('click', function () { input.focus(); });

        // Tab 자동완성 (포커스 이동 차단 + PowerShell 완성)
        if (window.mivisAttachComplete) {
            window.mivisAttachComplete(input, {
                getCwd: function () { return cwd; },
                writeOut: function (t, c) { writeLine(out, t, c); },
            });
        }

        // ── 탭 전환/닫기 ──
        tab.addEventListener('click', function (ev) {
            if (ev.target === close) return;
            window.activatePane(pid);
            input.focus();
        });
        close.addEventListener('click', function (ev) {
            ev.stopPropagation();
            var wasActive = tab.classList.contains('active');
            tab.remove();
            pane.remove();
            if (wasActive) window.activatePane('pane-shell');
        });

        window.activatePane(pid);

        // ── 백엔드 세션 시작 (term_init 으로 시작 cwd 획득) ──
        (function start() {
            var a = api();
            if (a && typeof a.term_init === 'function') {
                a.term_init().then(function (res) {
                    if (res && res.cwd) setCwd(res.cwd);
                    writeLine(out, 'MIVIS Terminal (PowerShell) — 명령을 입력하세요. (clear: 화면 정리)', 'term-banner');
                    input.focus();
                }).catch(function () {
                    writeLine(out, 'MIVIS Terminal — 백엔드를 사용할 수 없습니다.', 'term-err');
                });
            } else {
                setTimeout(start, 80);   // 풀스크린 등 느린 초기화 대비
            }
        })();
    };
})();
