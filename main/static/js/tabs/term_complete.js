/**
 * MIVIS — 터미널 Tab 자동완성 (공용)
 *
 * <input> 에서 Tab 을 누르면 (1) 브라우저 기본 동작(포커스 이동 = 레이아웃 전환)을 막고
 * (2) PowerShell CommandCompletion 으로 실제 자동완성을 수행한다.
 * 백엔드: api.term_complete(line, cwd) — Electron 메인(main.js) IPC.
 * 하단 CONSOLE(terminal.js)과 터미널 탭(terminal_tab.js)이 공유한다.
 *
 * 동작: 후보 1개 → 바로 채움 / 여러 개 → 공통 접두사까지 채우고 후보 목록을 미리보기 출력.
 */
'use strict';

(function () {
    function api() { return (window.pywebview && window.pywebview.api) || null; }

    function commonPrefix(arr) {
        if (!arr.length) return '';
        var p = arr[0];
        for (var i = 1; i < arr.length; i++) {
            var s = arr[i], j = 0;
            while (j < p.length && j < s.length && p[j] === s[j]) j++;
            p = p.slice(0, j);
            if (!p) break;
        }
        return p;
    }

    // 후보 목록 표시용 — 선행 ".\" 및 후행 구분자 제거 후 마지막 경로 세그먼트.
    function disp(s) {
        s = String(s).replace(/[\\/]+$/, '').replace(/^\.[\\/]/, '');
        var seg = s.split(/[\\/]/);
        return seg[seg.length - 1] || s;
    }

    /**
     * input  : 대상 <input>
     * opts.getCwd()        : 현재 작업 디렉터리 (완성 기준)
     * opts.writeOut(t, c)  : 후보 목록을 터미널 출력에 미리보기로 찍는 콜백 (선택)
     */
    window.mivisAttachComplete = function (input, opts) {
        opts = opts || {};
        var busy = false;

        input.addEventListener('keydown', function (ev) {
            if (ev.key !== 'Tab') return;
            ev.preventDefault();              // ★ 포커스 이동(레이아웃 전환) 차단
            if (busy) return;

            var line = input.value;
            if (!line.trim()) return;          // 빈 줄에서 전체 cmdlet 덤프 방지
            var a = api();
            if (!a || typeof a.term_complete !== 'function') return;

            var cwd = (opts.getCwd && opts.getCwd()) || '';
            busy = true;
            a.term_complete(line, cwd).then(function (res) {
                busy = false;
                if (!res || !res.ok) return;
                // 완성은 PowerShell 을 띄워 수백 ms 걸린다. 그 사이 계속 쳤거나 실행(Enter)했으면 옛 줄로 덮지 않는다 —
                // 친 글자가 사라지거나, 실행 뒤 비운 칸에 그 명령이 다시 채워졌다(감사).
                if (input.value !== line) return;
                var matches = res.matches || [];
                if (!matches.length) return;

                var ri = res.ri != null ? res.ri : 0;
                var rl = res.rl != null ? res.rl : 0;
                var head = line.slice(0, ri);
                var tail = line.slice(ri + rl);

                function setTo(token) {
                    input.value = head + token + tail;
                    var pos = (head + token).length;
                    try { input.setSelectionRange(pos, pos); } catch (e) {}
                }

                if (matches.length === 1) {
                    setTo(matches[0]);
                    return;
                }
                var cp = commonPrefix(matches);
                if (cp && cp.length > rl) setTo(cp);   // 공통 접두사까지 진전
                if (opts.writeOut) {
                    var MAX = 50;
                    var shown = matches.slice(0, MAX).map(disp).join('    ');
                    if (matches.length > MAX) shown += '    … (' + matches.length + '개)';
                    opts.writeOut(shown, 'term-banner');
                }
            }).catch(function () { busy = false; });
        });
    };
})();
