/**
 * localStorage 키 접두사 이전 — 'jarvis.' → 'mivis.' (앱 이름 변경 1회성)
 *
 * 앱 이름을 MIVIS 로 바꾸면서 UI 상태 키의 접두사도 바뀌었다. 그런데 localStorage 는
 * 이미 사용자 기계에 'jarvis.*' 로 쌓여 있다 — 그대로 두면 즐겨찾기·핀·열린 탭·독
 * 배치가 전부 초기화된 것처럼 보인다(데이터는 남아 있는데 아무도 안 읽음).
 *
 * 그래서 **다른 어떤 스크립트보다 먼저** 한 번 훑어서 키 이름만 바꿔 둔다. 이후 모듈들은
 * 새 이름만 알면 되고, 이전 코드를 각 모듈에 흩뿌릴 필요가 없다.
 *   · 새 키가 이미 있으면 건드리지 않는다(새 값이 정본).
 *   · 옮긴 뒤 옛 키는 지운다 — 두 벌이 남아 어느 쪽이 정본인지 헷갈리는 상태를 안 만든다.
 *   · 완료 표식을 남겨 두 번째 실행부터는 스캔도 하지 않는다.
 *
 * index.html 의 스크립트 목록 **맨 앞**에 있어야 한다.
 */
'use strict';

(function () {
    var DONE = 'mivis.ls.renamed';
    var OLD = 'jarvis.', NEW = 'mivis.';

    try {
        if (localStorage.getItem(DONE)) return;

        // 순회 중에 지우면 인덱스가 밀린다 — 키 목록을 먼저 뜬다.
        var keys = [];
        for (var i = 0; i < localStorage.length; i++) {
            var k = localStorage.key(i);
            if (k && k.indexOf(OLD) === 0) keys.push(k);
        }

        keys.forEach(function (k) {
            var to = NEW + k.slice(OLD.length);
            try {
                if (localStorage.getItem(to) == null) localStorage.setItem(to, localStorage.getItem(k));
                localStorage.removeItem(k);
            } catch (e) { /* 개별 키 실패는 나머지를 막지 않는다 */ }
        });

        localStorage.setItem(DONE, '1');
        if (keys.length && window.console) {
            console.info('[mivis] localStorage 키 ' + keys.length + '개를 jarvis.* → mivis.* 로 이전했습니다.');
        }
    } catch (e) { /* localStorage 자체가 막힌 환경 — 새 이름으로 새로 시작 */ }
})();
