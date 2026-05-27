/**
 * JARVIS — SYSTEM 패널 하단 APPS 런처
 *
 * 버튼은 아래 JARVIS_APPS 배열로 관리됩니다. 앱을 추가하려면:
 *   1) 이 배열에 { id, label, icon } 한 줄 추가
 *   2) 백엔드 main/webview_gui.py 의 _APPS 에 같은 id 로 실행 경로 추가
 * (현재는 외부 앱 실행. Qt 이식 후 launchApp 만 "인앱 탭 열기"로 바꾸면 됨)
 */
'use strict';

window.JARVIS_APPS = [
    { id: 'chrome', label: 'Chrome', icon: '🌐' },
    // 예) { id: 'code', label: 'VS Code', icon: '🧩' },
];

(function () {
    function api() { return (window.pywebview && window.pywebview.api) || null; }

    function render() {
        var grid = document.getElementById('app-launcher');
        if (!grid) return;
        grid.innerHTML = '';
        (window.JARVIS_APPS || []).forEach(function (app) {
            var t = document.createElement('button');
            t.className = 'fs-tile app-tile';
            t.title = app.label;

            var ico = document.createElement('div');
            ico.className = 'fs-ico';
            ico.textContent = app.icon || '▥';

            var lbl = document.createElement('div');
            lbl.className = 'fs-label';
            lbl.textContent = app.label;

            t.appendChild(ico);
            t.appendChild(lbl);
            t.addEventListener('click', function () { window.launchApp(app.id, t); });
            grid.appendChild(t);
        });
    }

    window.launchApp = function (id, el) {
        var a = api();
        if (!a || !a.open_app) return;
        if (el) el.classList.add('launching');
        a.open_app(id).then(function (res) {
            if (el) setTimeout(function () { el.classList.remove('launching'); }, 600);
            if (res && !res.ok && window.console) console.warn('[apps] open_app 실패:', res.error);
        }).catch(function () {
            if (el) el.classList.remove('launching');
        });
    };

    // 버튼은 백엔드 없이도 즉시 렌더 (실행은 클릭 시 api 사용)
    document.addEventListener('DOMContentLoaded', render);
})();
