/**
 * MIVIS — Health (빠른 도구)
 *
 * ⚠ **지금은 버튼만 있다.** 패널·데이터·연동은 아직 없다.
 *
 * 이 파일이 지금 존재하는 이유는 두 가지다.
 *   1) 빠른 도구 타일의 `action` 이 가리킬 함수가 실제로 있어야 한다. apps.js 의
 *      launchApp 은 `window[app.action]` 이 함수가 아니면 **조용히 아무것도 안 한다**
 *      — 사용자에게는 고장난 버튼으로 보인다. 그래서 아직 할 일이 없더라도
 *      "아직 준비 중" 이라고 말하는 함수를 둔다.
 *   2) 실제 구현이 들어올 자리를 못박아 둔다. 패널을 만들 때 이 파일 안에서
 *      openHealth 를 진짜 동작으로 바꾸면 되고, 등록부(apps.js)는 건드릴 필요가 없다.
 */
'use strict';

(function () {

    /** 빠른 도구 'Health' 타일 클릭 (apps.js action). */
    window.openHealth = function () {
        // MivisNotify 는 notify.js 가 늦게 로드될 수 있으므로 호출 시점에 찾는다.
        if (typeof window.MivisNotify === 'function') {
            window.MivisNotify('info', 'Health', '아직 준비 중입니다. 버튼만 만들어 둔 상태예요.');
            return;
        }
        // 알림이 없으면 최소한 콘솔에는 남긴다 — 흔적 없는 클릭을 만들지 않는다.
        if (window.console) console.info('[health] 아직 준비 중입니다(버튼만 구현됨).');
    };
}());
