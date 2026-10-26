/**
 * MIVIS — 인앱 브라우저 탭 (Electron `<webview>` 백엔드)
 *
 * 중앙 #shell-tabs 탭 시스템(fs_browser.js)을 재사용한다. 브라우저 탭 = 툴바(주소창/
 * 뒤로·앞으로·새로고침) + 진짜 `<webview>` 요소. Electron 의 풀 크로미움이라 유튜브 등
 * 모든 사이트가 탭 안에서 안정적으로 동작한다. (오버레이/좌표동기화/외부라우팅 불필요)
 *
 * webviewTag:true 가 활성화된 Electron 렌더러에서만 동작. (pywebview 에선 window.
 * openBrowserTab 이 정의되지만 <webview> 가 없어 apps.js 가 외부 실행으로 폴백)
 */
'use strict';

(function () {
    if (!('activatePane' in window)) {
        // fs_browser.js 가 먼저 로드되어 window.activatePane 을 노출해야 한다.
        console.warn('[browser] window.activatePane 미정의 — fs_browser.js 로드 순서 확인');
    }

    var seq = 0;
    var tabs = {};   // tabId -> { tab, pane, wv, label, addr }

    function mkbtn(txt) {
        var b = document.createElement('button');
        b.className = 'browser-btn';
        b.textContent = txt;
        return b;
    }

    function normalize(u) {
        u = String(u || '').trim();
        if (!u) return '';
        if (!/^[a-z]+:\/\//i.test(u)) u = 'https://' + u;
        return u;
    }

    window.openBrowserTab = function (url, label) {
        url = normalize(url) || 'https://www.google.com';
        seq += 1;
        var tabId = 'br-' + seq;
        var pid = 'pane-' + tabId;

        // ── pane: 툴바 + webview ──
        var pane = document.createElement('div');
        pane.className = 'pane browser-pane';
        pane.id = pid;

        var bar = document.createElement('div');
        bar.className = 'browser-bar';
        var back = mkbtn('◀'), fwd = mkbtn('▶'), rel = mkbtn('⟳');
        var addr = document.createElement('input');
        addr.className = 'browser-addr';
        addr.type = 'text';
        addr.spellcheck = false;
        addr.value = url;
        var ext = mkbtn('⤴');
        ext.title = '외부 Chrome 에서 열기 (구글 로그인 · 크롬 설정 등)';
        bar.appendChild(back); bar.appendChild(fwd); bar.appendChild(rel); bar.appendChild(addr); bar.appendChild(ext);

        var wv = document.createElement('webview');
        wv.className = 'browser-webview';
        wv.setAttribute('src', url);
        wv.setAttribute('allowpopups', '');
        wv.setAttribute('partition', 'persist:mivis-browser');   // 로그인/세션 영구 유지(재시작 후에도)

        pane.appendChild(bar);
        pane.appendChild(wv);
        document.getElementById('panes').appendChild(pane);

        // ── 탭 ──
        var tab = document.createElement('button');
        tab.className = 'shell-tab';
        tab.dataset.pane = pid;
        tab.title = url;
        var lbl = document.createElement('span');
        lbl.className = 'tab-label';
        lbl.textContent = label || 'Browser';
        var close = document.createElement('span');
        close.className = 'tab-close';
        close.textContent = '×';
        tab.appendChild(lbl); tab.appendChild(close);
        document.getElementById('shell-tabs').appendChild(tab);

        tabs[tabId] = { tab: tab, pane: pane, wv: wv, label: lbl, addr: addr };

        // ── 이벤트 ──
        tab.addEventListener('click', function (ev) {
            if (ev.target === close) return;
            window.activatePane(pid);
        });
        close.addEventListener('click', function (ev) { ev.stopPropagation(); closeTab(tabId); });
        back.addEventListener('click', function () { try { if (wv.canGoBack()) wv.goBack(); } catch (e) {} });
        fwd.addEventListener('click', function () { try { if (wv.canGoForward()) wv.goForward(); } catch (e) {} });
        rel.addEventListener('click', function () { try { wv.reload(); } catch (e) {} });
        ext.addEventListener('click', function () {
            var u = url;
            try { u = wv.getURL() || url; } catch (e) {}
            var a = (window.pywebview && window.pywebview.api) || null;
            if (a && a.open_url_external) a.open_url_external(u);   // 현재 페이지를 진짜 Chrome 으로
        });
        addr.addEventListener('keydown', function (ev) {
            if (ev.key !== 'Enter') return;
            var u = normalize(addr.value);
            if (u) { addr.value = u; wv.src = u; }
        });
        wv.addEventListener('did-navigate', function (e) {
            if (document.activeElement !== addr && e.url) addr.value = e.url;
        });
        wv.addEventListener('page-title-updated', function (e) {
            if (e.title) lbl.textContent = e.title;
        });

        // 오디오 소스로 등록(§3.12) — 이 탭에서 소리가 나면 오디오 패널이 실측으로 잡는다.
        if (window.MivisAudio) window.MivisAudio.register(wv, 'web', label || 'Browser');

        window.activatePane(pid);
        return pid;   // 같은 탭을 다시 보여주려는 호출부(예: VS Code)가 쓴다
    };

    function closeTab(tabId) {
        var t = tabs[tabId];
        if (!t) return;
        var wasActive = t.tab.classList.contains('active');
        if (window.MivisAudio) window.MivisAudio.unregister(t.wv);
        t.tab.remove();
        t.pane.remove();
        delete tabs[tabId];
        if (wasActive) window.activatePane('pane-shell');
    }
})();
