/* bridge.js — preload(격리 world) ↔ 페이지(page world) 사이의 유일한 통로.
 *
 * **왜 이 파일이 생겼나.** 메인 창은 오래 `contextIsolation:false` 로 돌았다. 그러면
 * preload 가 페이지의 `window` 를 그대로 만질 수 있어서 편하지만, 대가는 치명적이다 —
 * 창이 다른 문서로 이동하는 순간 **그 문서가 `window.pywebview.api.term_run`
 * (PowerShell 실행)·`fs_save` 를 그대로 물려받는다.** 대화 속 링크 문자열은 LLM 이
 * 쓰고, 스킴 없는 마크다운 링크는 sanitize 를 통과해 file:// 로 풀린다(실측).
 * 이동은 가드로 막았지만, 거부 목록은 언젠가 새는 쪽이다. 그래서 격리를 켠다.
 *
 * 격리를 켜면 preload 가 `window[fn](...)` 로 페이지 함수를 못 부른다. Py→JS 푸시가
 * 전부 그 형태라(`{fn, args}` → 전역 함수) 통로가 필요하다. 이 파일이 그 통로다:
 * 페이지가 **디스패처 하나**를 등록하고, preload 는 그것만 부른다.
 *
 * ⚠ **index.html 에서 가장 먼저 로드해야 한다.** 등록 전에 도착한 푸시는 preload 가
 *    큐에 담았다가 등록 순간 흘려보내므로 유실되지는 않지만, 늦을수록 첫 화면이 늦다.
 */
(function () {
    'use strict';

    // 창 포커스 상태 — 예전에는 preload 가 `window.__mivisWinFocused` 를 직접 썼다.
    // 격리 뒤로는 preload 가 이 함수를 부른다. 읽는 쪽(notify.js)은 그대로다.
    window.__mivisSetWinFocused = function (v) { window.__mivisWinFocused = !!v; };

    var b = window.__mivisBridge;
    if (!b || typeof b.register !== 'function') {
        // 격리가 꺼진 옛 preload 와도 같이 돈다 — 그쪽은 window[fn] 을 직접 부르므로
        // 여기서 할 일이 없다. 조용히 물러난다(오류를 내면 부팅이 멈춘다).
        return;
    }

    // 진단용 — 어떤 푸시가 실제로 페이지에 닿았는지. 격리 전환에서 '조용히 유실'을
    // 눈으로 볼 방법이 없으면 회귀를 못 잡는다(실측에서 대화 복원이 그렇게 사라졌다).
    window.__mivisBridgeLog = [];
    b.register(function (fn, args) {
        if (window.__mivisBridgeLog.length < 200) window.__mivisBridgeLog.push(fn);
        var f = window[fn];
        if (typeof f !== 'function') {
            throw new Error('no such fn: ' + fn);
        }
        // 반환값은 contextBridge 를 넘어가므로 **구조화 복제 가능**해야 한다.
        // 지금 반환-메서드들은 문자열/평범한 객체만 돌려준다(readAgentWebPage 등).
        return f.apply(window, args || []);
    });
}());
