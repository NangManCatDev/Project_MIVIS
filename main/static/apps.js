/**
 * JARVIS — SYSTEM 패널 하단 APPS 런처
 *
 * 버튼은 아래 JARVIS_APPS 배열로 관리됩니다. 앱을 추가하려면:
 *   1) 이 배열에 { id, label, icon } 한 줄 추가
 *   2) 백엔드 main/webview_gui.py 의 _APPS 에 같은 id 로 실행 경로 추가
 * (현재는 외부 앱 실행. Qt 이식 후 launchApp 만 "인앱 탭 열기"로 바꾸면 됨)
 */
'use strict';

// type:'browser' → 인앱 브라우저 탭(<webview>). type:'terminal' → 인앱 터미널 탭.
// type:'action' → 내부 동작(window[action]() 호출, 외부 실행 아님). 그 외 → 외부 앱 실행(open_app).
window.JARVIS_APPS = [
    { id: 'chrome', label: 'Chrome', icon: '🌐', type: 'browser', url: 'https://www.google.com' },
    { id: 'terminal', label: 'Terminal', icon: '🖥', type: 'terminal' },
    // Discord 웹앱 — 인앱 브라우저 탭(persist 세션이라 로그인 유지). 데스크톱 앱 대신 웹 클라이언트.
    { id: 'discord', label: 'Discord', icon: '💬', type: 'browser', url: 'https://discord.com/app' },
    // 설정 — 상단 툴바에서 PANEL 로 이동. 클릭 시 설정 탭(settings_tab.js) 열기.
    { id: 'settings', label: 'Settings', icon: '⚙', type: 'action', action: 'handleSettings' },
    // 대화 보관소 — 보관(닫은)·활성 대화 목록. 다시 열기/삭제. (archive_panel.js)
    { id: 'archive', label: '보관소', icon: '🗂', type: 'action', action: 'openArchive' },
    // 캐릭터 생성/편집 — 기본정보·감정이미지·TTS학습·참조오디오 마법사. (char_create_tab.js)
    { id: 'char_create', label: '캐릭터 생성/편집', icon: '👤', type: 'action', action: 'handleCharacterCreate' },
    // 예) { id: 'code', label: 'VS Code', icon: '🧩' },               // 외부 실행
    // 예) { id: 'yt', label: 'YouTube', icon: '▶', type: 'browser', url: 'https://www.youtube.com' },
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

    function appById(id) {
        var list = window.JARVIS_APPS || [];
        for (var i = 0; i < list.length; i++) { if (list[i].id === id) return list[i]; }
        return null;
    }

    window.launchApp = function (id, el) {
        var a = api();
        var app = appById(id);

        // 내부 동작 → 외부 실행이 아니라 지정된 window 함수 호출(예: 설정 탭 열기 handleSettings)
        if (app && app.type === 'action') {
            var fn = app.action && window[app.action];
            if (typeof fn === 'function') { try { fn(); } catch (e) { /* noop */ } }
            return;
        }

        // 브라우저 앱 → 중앙 셸에 인앱 브라우저 탭 (Electron <webview>)
        if (app && app.type === 'browser' && typeof window.openBrowserTab === 'function') {
            window.openBrowserTab(app.url || 'https://www.google.com', app.label || 'Browser');
            return;
        }

        // 터미널 앱 → 중앙 셸에 인앱 터미널 탭 (PowerShell, 독립 세션)
        if (app && app.type === 'terminal' && typeof window.openTerminalTab === 'function') {
            window.openTerminalTab(app.label || 'Terminal');
            return;
        }

        // 그 외(또는 pywebview 백엔드: browser_* 없음) → 외부 앱 실행 폴백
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
