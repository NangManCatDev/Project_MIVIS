/**
 * MIVIS — 하단 CONSOLE (실제 명령 실행 터미널)
 *
 * 입력 줄에서 명령을 치고 Enter → Python(JsApi.term_run)이 PowerShell 로 실행하고
 * 출력 + 실행 후 디렉터리(cwd)를 돌려준다. cwd 는 여기서 보관해 매 호출 전달하므로
 * cd / Set-Location 등이 세션처럼 유지된다. (clear/cls 는 화면만 정리)
 */
'use strict';

(function () {
    var cwd = '';
    var history = [];
    var histIdx = -1;
    var running = false;

    function api() { return (window.pywebview && window.pywebview.api) || null; }
    // 느린 초기화(풀스크린 등) 대비 — term_run 메서드가 함수로 준비될 때까지 대기.
    function waitApi(cb) {
        var a = api();
        if (a && typeof a.term_run === 'function') { cb(); return; }
        setTimeout(function () { waitApi(cb); }, 60);
    }
    function $(id) { return document.getElementById(id); }

    function setCwd(p) {
        cwd = p || cwd;
        var el = $('term-cwd');
        if (el) el.textContent = cwd;
    }

    function write(text, cls) {
        var out = $('term-output');
        if (!out) return null;
        var line = document.createElement('div');
        line.className = 'term-line' + (cls ? ' ' + cls : '');
        line.textContent = text;
        out.appendChild(line);
        out.scrollTop = out.scrollHeight;
        return line;
    }

    function run(cmd) {
        var a = api();
        if (!a || !a.term_run) { write('콘솔 백엔드를 사용할 수 없습니다.', 'term-err'); return; }

        write('PS ' + cwd + '> ' + cmd, 'term-echo');
        var inp = $('term-input');
        running = true;
        inp.disabled = true;
        var runningLine = write('실행 중…', 'term-running');

        a.term_run(cmd, cwd).then(function (res) {
            if (runningLine) runningLine.remove();
            running = false;
            inp.disabled = false;
            inp.focus();
            if (!res) { write('(응답 없음)', 'term-err'); return; }
            if (res.cwd) setCwd(res.cwd);
            if (res.output) write(res.output);
            if (res.error) write(res.error, 'term-err');
        }).catch(function () {
            if (runningLine) runningLine.remove();
            running = false;
            inp.disabled = false;
            write('명령 실행 중 오류가 발생했습니다.', 'term-err');
        });
    }

    document.addEventListener('DOMContentLoaded', function () {
        var inp = $('term-input');
        if (!inp) return;

        inp.addEventListener('keydown', function (ev) {
            // 조합 중 Enter 에 칸을 비우면 확정되는 음절이 빈 칸에 다시 들어가 다음 명령 앞에 붙었다(감사).
            if (ev.isComposing || ev.keyCode === 229) return;   // 한글 조합 중의 Enter/Esc 는 IME 몫
            if (ev.key === 'Enter') {
                ev.preventDefault();
                if (running) return;
                var raw = inp.value;
                inp.value = '';
                var cmd = raw.trim();
                if (!cmd) return;
                history.push(raw);
                histIdx = history.length;
                if (cmd === 'clear' || cmd === 'cls') {
                    $('term-output').innerHTML = '';
                    return;
                }
                run(cmd);
            } else if (ev.key === 'ArrowUp') {
                if (!history.length) return;
                ev.preventDefault();
                histIdx = Math.max(0, histIdx - 1);
                inp.value = history[histIdx] || '';
            } else if (ev.key === 'ArrowDown') {
                if (!history.length) return;
                ev.preventDefault();
                histIdx = Math.min(history.length, histIdx + 1);
                inp.value = history[histIdx] || '';
            }
        });

        // Tab 자동완성 (포커스 이동 차단 + PowerShell 완성)
        if (window.mivisAttachComplete) {
            window.mivisAttachComplete(inp, {
                getCwd: function () { return cwd; },
                writeOut: function (t, c) { write(t, c); },
            });
        }

        // 콘솔 영역 아무 곳이나 클릭하면 입력에 포커스
        var pane = $('term-pane');
        if (pane) pane.addEventListener('click', function () { inp.focus(); });

        waitApi(function () {
            var a = api();
            if (a && a.term_init) {
                a.term_init().then(function (res) {
                    if (res && res.cwd) setCwd(res.cwd);
                    write('MIVIS Console (PowerShell) — 명령을 입력하세요. (clear: 화면 정리)', 'term-banner');
                });
            }
        });
    });
})();
