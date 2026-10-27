/**
 * MIVIS — 빠른 도구 (FR-PNL-07)
 *
 * 버튼은 아래 MIVIS_APPS 배열로 관리됩니다. 앱을 추가하려면:
 *   1) 이 배열에 { id, label, icon, tone } 한 줄 추가 (icon 은 아래 APP_ICON 키)
 *   2) 외부 실행이라면 같은 id 로 실행 경로를 **두 곳에** 추가 —
 *      electron_poc/main.js 의 EXTERNAL_APPS(지금 쓰는 경로) + main/gui/webview_gui.py 의 _APPS(pywebview)
 *
 * 아이콘은 라인아트 SVG 로 통일 — 이모지/스큐어모픽 혼용 금지 (설계서 NFR-VIS-03, P-6).
 */
'use strict';

// 라인아트 아이콘 — shell.js / fs_browser.js 와 같은 계열(stroke 1.7, 24 그리드).
window.MIVIS_ICONS = window.MIVIS_ICONS || {};
window.MIVIS_ICONS.apps = {
    globe:   '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3a15 15 0 0 1 0 18 15 15 0 0 1 0-18Z"/>',
    term:    '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="m7 9 3 3-3 3M13 15h4"/>',
    chat:    '<path d="M21 12a8 8 0 0 1-8 8H7l-4 3v-5.6A8 8 0 0 1 13 4a8 8 0 0 1 8 8Z"/>',
    gear:    '<circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3M4.9 4.9 7 7M17 17l2.1 2.1M19.1 4.9 17 7M7 17l-2.1 2.1"/>',
    archive: '<rect x="3" y="4" width="18" height="4" rx="1"/><path d="M5 8v11a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V8M10 12h4"/>',
    user:    '<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>',
    // 영상 — 둥근 화면 + 재생 삼각형. 브랜드 로고를 베끼지 않는다(라인아트 통일 규칙).
    video:   '<rect x="2.5" y="5" width="19" height="14" rx="4"/><path d="m10 9.4 5.2 2.6-5.2 2.6Z"/>',
    // 음악 — 원 안의 음표. video 와 실루엣이 확실히 달라 작게 줄여도 구분된다.
    note:    '<circle cx="12" cy="12" r="9"/><circle cx="10.2" cy="14.6" r="1.9"/>'
           + '<path d="M12.1 14.6V8.2l3.9-1v5.2"/>',
    // 파일 — 폴더 실루엣 + 안쪽 줄. 빈 폴더만 두면 작게 줄였을 때 archive(상자)와 헷갈린다.
    folder:  '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"/><path d="M7 13h10"/>',
    app:     '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>',
    // 건강 — 하트 실루엣 + 맥박선. 하트만 두면 '즐겨찾기' 로 읽히고, 맥박선만 두면
    // 작게 줄였을 때 term(터미널) 아이콘의 프롬프트 기호와 헷갈린다. 둘을 겹친다.
    heart:   '<path d="M12 20.3S4.3 15.5 4.3 10.4A4.1 4.1 0 0 1 12 8.2a4.1 4.1 0 0 1 7.7 2.2c0 5.1-7.7 9.9-7.7 9.9Z"/>'
           + '<path d="M5.2 12.6h2.9l1.4-2.5 2.1 4.4 1.5-2.8 1 .9h4.7"/>',
    // 코드 편집기 — 꺾쇠 + 사선(</>). 브랜드 로고를 베끼지 않는다. term 은 사각 화면 안의
    // 프롬프트라 실루엣이 다르다.
    code:    '<path d="m8 7-5 5 5 5M16 7l5 5-5 5M14 4l-4 16"/>'
};

// type:'browser' → 인앱 브라우저 탭(<webview>). type:'terminal' → 인앱 터미널 탭.
// type:'action' → 내부 동작(window[action]() 호출, 외부 실행 아님). 그 외 → 외부 앱 실행(open_app).
// tone: 타일 아이콘 색 — 파스텔 6색 중 하나 (NFR-VIS-02 패널별 고유 색).
window.MIVIS_APPS = [
    { id: 'chrome', label: 'Chrome', icon: 'globe', tone: 'sky', type: 'browser', url: 'https://www.google.com' },
    { id: 'terminal', label: '터미널', icon: 'term', tone: 'mint', type: 'terminal' },
    // 파일 — 창 하나 크기의 파일 탭(files_tab.js). 빅픽처에선 하단 파일 패널이 걷히므로 여기가 파일을 만지는 곳이다.
    { id: 'files', label: '파일', icon: 'folder', tone: 'butter', type: 'action', action: 'openFilesTab' },
    // Discord 웹앱 — 인앱 브라우저 탭(persist 세션이라 로그인 유지). 데스크톱 앱 대신 웹 클라이언트.
    { id: 'discord', label: 'Discord', icon: 'chat', tone: 'lav', type: 'browser', url: 'https://discord.com/app' },
    // 설정 — 클릭 시 설정 탭(settings_tab.js) 열기.
    { id: 'settings', label: '설정', icon: 'gear', tone: 'butter', type: 'action', action: 'handleSettings' },
    // 대화 기록 — 검색·요약·전문·컨텍스트 (archive_panel.js 기록 오버레이).
    { id: 'archive', label: '대화 기록', icon: 'archive', tone: 'peach', type: 'action', action: 'openHistory' },
    // 캐릭터 생성/편집 — 기본정보·감정이미지·TTS학습·참조오디오 마법사. (char_create_tab.js)
    { id: 'char_create', label: '캐릭터', icon: 'user', tone: 'rose', type: 'action', action: 'handleCharacterCreate' },
    // YouTube / YouTube Music — 인앱 브라우저 탭(persist 세션이라 로그인 유지).
    // 둘 다 일반 콘텐츠는 DRM 이 걸려 있지 않아 이 Electron 빌드에서 재생된다
    // (Widevine 은 유료 영화 대여·구매에만 쓰인다 — Spotify 가 막혔던 것과 다른 경우).
    // ⚠ 브라우저 탭에는 autoplayPolicy 를 풀어 두지 않았다(browser.js). 페이지를 열자마자
    //   저절로 소리가 나지 않고, 재생 버튼을 눌러야 시작된다 — 의도된 동작이다.
    { id: 'youtube', label: 'YouTube', icon: 'video', tone: 'coral',
      type: 'browser', url: 'https://www.youtube.com' },
    // YT Music 만 'browser' 가 아니다. ytmusic.js 가 기동 직후 배경에 웹뷰를 하나 띄워
    // 두고(오디오 패널이 그걸 조작한다), 이 타일은 **그 웹뷰를 탭으로 보여줄** 뿐이다.
    // openBrowserTab 으로 새로 열면 플레이어가 둘이 되어 어느 쪽이 소리를 내는지 알 수 없다.
    { id: 'ytmusic', label: 'YT Music', icon: 'note', tone: 'green',
      type: 'action', action: 'openYtMusic' },
    // Health — **지금은 버튼만.** 패널·데이터는 health.js 에 들어온다.
    // tone 은 rose 를 재사용한다: 파스텔 8색이 이미 앞의 8개 타일에 하나씩 배정돼
    // 남는 색이 없고, 건강/심박에 가장 자연스러운 색이 핑크다(--coral 은 PALETTE.md
    // 에서 '실패·경보' 라 건강 도구에 쓰면 경고로 읽힌다).
    { id: 'health', label: 'Health', icon: 'heart', tone: 'rose',
      type: 'action', action: 'openHealth' },
    // VS Code — **탭 안에서** 연다(openVscodeTab → main.js api:vscode_web 이 code serve-web
    // 을 띄운다). 데스크톱 VS Code 창은 탭에 끼울 수 없어서 웹 서버 방식을 쓴다.
    { id: 'vscode', label: 'VS Code', icon: 'code', tone: 'sky',
      type: 'action', action: 'openVscodeTab' },
];

(function () {
    function api() { return (window.pywebview && window.pywebview.api) || null; }

    function iconSvg(key) {
        var set = window.MIVIS_ICONS.apps;
        var path = set[key] || set.app;
        return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" ' +
               'stroke-linecap="round" stroke-linejoin="round">' + path + '</svg>';
    }

    function render() {
        var grid = document.getElementById('app-launcher');
        if (!grid) return;
        grid.textContent = '';
        (window.MIVIS_APPS || []).forEach(function (app) {
            var t = document.createElement('button');
            t.type = 'button';
            t.className = 'app-tile';
            t.title = app.label;

            var ico = document.createElement('div');
            ico.className = 'ai_';
            if (app.tone) ico.style.setProperty('--tone', 'var(--' + app.tone + ')');
            ico.innerHTML = iconSvg(app.icon);   // 신뢰된 정적 SVG (위 APP_ICON 상수)

            var lbl = document.createElement('div');
            lbl.className = 'lb';
            lbl.textContent = app.label;

            t.appendChild(ico);
            t.appendChild(lbl);
            t.addEventListener('click', function () { window.launchApp(app.id, t); });
            grid.appendChild(t);
        });
    }

    function appById(id) {
        var list = window.MIVIS_APPS || [];
        for (var i = 0; i < list.length; i++) { if (list[i].id === id) return list[i]; }
        return null;
    }

    window.launchApp = function (id, el) {
        var a = api();
        var app = appById(id);
        // 사용 기록(FR-PNL-09) — 앱 실행도 '자주 연 항목'이다.
        if (window.mivisNoteUsage) window.mivisNoteUsage('app', id, (app && app.label) || id);

        // 내부 동작 → 외부 실행이 아니라 지정된 window 함수 호출(예: 설정 탭 열기 handleSettings)
        if (app && app.type === 'action') {
            var fn = app.action && window[app.action];
            if (typeof fn === 'function') { try { fn(); } catch (e) { /* noop */ } }
            return;
        }

        // 브라우저 앱 → 무대에 인앱 브라우저 탭 (Electron <webview>)
        if (app && app.type === 'browser' && typeof window.openBrowserTab === 'function') {
            window.openBrowserTab(app.url || 'https://www.google.com', app.label || 'Browser');
            return;
        }

        // 터미널 앱 → 무대에 인앱 터미널 탭 (PowerShell, 독립 세션)
        if (app && app.type === 'terminal' && typeof window.openTerminalTab === 'function') {
            window.openTerminalTab(app.label || 'Terminal');
            return;
        }

        // 그 외(또는 pywebview 백엔드: browser_* 없음) → 외부 앱 실행 폴백.
        // 설계서 §6.3: 외부 프로세스는 탭을 만들지 않는 '런처 동작'이다.
        if (!a || !a.open_app) return;
        if (el) el.classList.add('launching');
        a.open_app(id).then(function (res) {
            if (el) setTimeout(function () { el.classList.remove('launching'); }, 600);
            if (res && !res.ok && window.console) console.warn('[apps] open_app 실패:', res.error);
        }).catch(function () {
            if (el) el.classList.remove('launching');
        });
    };

    // VS Code 탭. 탭은 하나만 — 이미 열려 있으면 그 탭을 보여준다(서버도 하나다).
    // 첫 실행은 서버를 내려받느라 탭에 "내려받는 중" 이 잠시 뜨고 스스로 넘어간다.
    // pywebview 백엔드엔 인앱 탭이 없어 외부 창(open_app → webview_gui._APPS)으로 폴백한다.
    var vscodeView = null, vscodeOpening = false;
    window.openVscodeTab = function () {
        // 브라우저 탭 안에 페이지 탭이 여럿일 수 있다(예: GitHub 로그인 창이 옆 탭으로 열림).
        // 탭 단위가 아니라 **VS Code 웹뷰**를 찾아 그 페이지를 보여준다. 닫혔으면 새로 연다.
        if (vscodeView && vscodeView.isConnected && typeof window.focusBrowserWebview === 'function'
                && window.focusBrowserWebview(vscodeView)) {
            return;
        }
        var a = api();
        if (!a || typeof a.vscode_web !== 'function' || typeof window.openBrowserTab !== 'function') {
            if (a && a.open_app) a.open_app('vscode');
            return;
        }
        if (vscodeOpening) return;           // 서버 기동 중 연타
        vscodeOpening = true;
        Promise.resolve(a.vscode_web()).then(function (res) {
            if (res && res.ok && res.url) {
                var pid = window.openBrowserTab(res.url, 'VS Code');
                var pane = pid && document.getElementById(pid);
                vscodeView = pane && pane.querySelector('webview');   // 새 브라우저의 첫 페이지 = VS Code
                seedMenuBar(vscodeView);
            } else if (window.MivisNotify) {
                window.MivisNotify('err', 'VS Code', (res && res.error) || '열지 못했습니다');
            }
        }).catch(function (e) {
            if (window.MivisNotify) window.MivisNotify('err', 'VS Code', String(e));
        }).then(function () { vscodeOpening = false; });
    };

    // 상단 메뉴 바(File · Edit · Selection · View …)를 켠다. VS Code **웹판의 기본값은 'compact'**
    // — 메뉴가 왼쪽 위 ≡ 하나로 접힌다(데스크톱은 'classic').
    // 이 설정은 '애플리케이션' 범위라 서버 쪽 설정 파일로는 줄 수 없고(Machine 은 무시, User 는
    // 서버 파일이 아니라 **브라우저 IndexedDB** 에 있다 — 둘 다 실측), 그래서 탭 안에서 직접 쓴다.
    // 값이 **없을 때만** 넣는다 — 사용자가 나중에 ≡ 로 되돌리면 그 선택을 덮지 않는다.
    // 넣었으면 한 번 새로고침한다(VS Code 는 기동할 때 설정을 읽었다). 다음 로드는 'kept' 라 멈춘다.
    function seedMenuBar(wv) {
        if (!wv) return;
        var done = false;
        wv.addEventListener('did-finish-load', function () {
            if (done) return;
            done = true;
            wv.executeJavaScript('(' + vscodeMenuBarSeed.toString() + ')()').then(function (r) {
                if (r === 'set') wv.reload();
            }).catch(function () { /* 메뉴가 접혀 있을 뿐 — 쓰는 데는 지장 없다 */ });
        });
    }

    // ⚠ 이 함수는 VS Code 탭(웹뷰) **안에서** 돈다 — 바깥 변수를 쓰지 말 것.
    // 저장 형식은 VS Code 의 IndexedDB 파일 시스템 그대로: DB 'vscode-web-db' / 저장소
    // 'vscode-userdata-store' / 키 = 경로 '/User/settings.json' / 값 = UTF-8 바이트.
    function vscodeMenuBarSeed() {
        return new Promise(function (resolve) {
            var STORE = 'vscode-userdata-store', KEY = '/User/settings.json', t0 = Date.now();
            (function tryOpen() {
                // DB 는 VS Code 가 기동하며 만든다. 우리가 먼저 열면 빈 DB 를 만들어 버리므로 기다린다.
                indexedDB.databases().then(function (list) {
                    if (!list.some(function (d) { return d.name === 'vscode-web-db'; })) {
                        if (Date.now() - t0 > 15000) return resolve('nodb');
                        return setTimeout(tryOpen, 300);
                    }
                    var req = indexedDB.open('vscode-web-db');
                    req.onerror = function () { resolve('err'); };
                    req.onsuccess = function () {
                        var db = req.result;
                        if (!db.objectStoreNames.contains(STORE)) { db.close(); return resolve('nostore'); }
                        var tx = db.transaction(STORE, 'readwrite'), os = tx.objectStore(STORE);
                        var get = os.get(KEY);
                        get.onsuccess = function () {
                            var obj = {};
                            var text = get.result ? new TextDecoder().decode(get.result) : '';
                            if (text.trim()) {
                                // 주석·끝 쉼표가 있는 파일(JSONC)은 건드리지 않는다 — 망가뜨리느니 접힌 메뉴가 낫다.
                                try { obj = JSON.parse(text); } catch (e) { db.close(); return resolve('jsonc'); }
                            }
                            if (!obj || typeof obj !== 'object' || Array.isArray(obj)) { db.close(); return resolve('odd'); }
                            if (Object.prototype.hasOwnProperty.call(obj, 'window.menuBarVisibility')) {
                                db.close(); return resolve('kept');
                            }
                            obj['window.menuBarVisibility'] = 'classic';
                            os.put(new TextEncoder().encode(JSON.stringify(obj, null, 4)), KEY);
                            tx.oncomplete = function () { db.close(); resolve('set'); };
                            tx.onerror = function () { db.close(); resolve('err'); };
                        };
                        get.onerror = function () { db.close(); resolve('err'); };
                    };
                }, function () { resolve('err'); });
            })();
        });
    }

    // 버튼은 백엔드 없이도 즉시 렌더 (실행은 클릭 시 api 사용)
    document.addEventListener('DOMContentLoaded', render);
})();
