/**
 * MIVIS — 인앱 브라우저 탭 (Electron `<webview>` 백엔드)
 *
 * 중앙 #shell-tabs 탭 시스템(fs_browser.js)을 재사용한다. 브라우저 탭 하나 = 크롬 창 하나:
 *   페이지 탭 줄(+ 새 탭) / 툴바(뒤로·앞으로·새로고침·주소창) / 진짜 `<webview>` 들.
 * Electron 의 풀 크로미움이라 유튜브 등 모든 사이트가 탭 안에서 안정적으로 동작한다.
 *
 * 페이지 탭 줄이 있는 이유: 예전엔 페이지 하나 = MIVIS 탭 하나라 크롬처럼 한 창 안에서 여러
 * 페이지를 오갈 수 없었고, 새 창 링크는 여는 쪽 페이지를 덮거나(VS Code 의 GitHub 로그인이
 * 기기 코드 화면을 덮었다) MIVIS 탭을 하나 더 만들었다. 이제 새 창은 **여는 쪽 옆 페이지 탭**으로
 * 열린다(main.js webviewOpenWindow → window.openBrowserPopup).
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

    var NEW_TAB_URL = 'https://www.google.com';
    var seq = 0;
    var wins = {};   // tabId -> { tabId, pid, tab, pane, label, strip, plus, stack, addr, pages: [], active }

    function mk(tag, cls, text) {
        var n = document.createElement(tag);
        if (cls) n.className = cls;
        if (text != null) n.textContent = text;
        return n;
    }
    function mkbtn(txt) { return mk('button', 'browser-btn', txt); }

    function normalize(u) {
        u = String(u || '').trim();
        if (!u) return '';
        if (!/^[a-z]+:\/\//i.test(u)) u = 'https://' + u;
        return u;
    }

    function urlOf(p) {
        try { return p.wv.getURL() || p.src; } catch (e) { return p.src; }
    }

    window.openBrowserTab = function (url, label) {
        url = normalize(url) || NEW_TAB_URL;
        seq += 1;
        var tabId = 'br-' + seq;
        var pid = 'pane-' + tabId;

        // ── pane: 페이지 탭 줄 + 툴바 + webview 더미 ──
        var pane = mk('div', 'pane browser-pane');
        pane.id = pid;

        var strip = mk('div', 'browser-tabs');
        strip.setAttribute('role', 'tablist');
        var plus = mk('button', 'browser-newtab', '+');
        plus.title = '새 탭';
        strip.appendChild(plus);

        var bar = mk('div', 'browser-bar');
        var back = mkbtn('◀'), fwd = mkbtn('▶'), rel = mkbtn('⟳');
        var addr = mk('input', 'browser-addr');
        addr.type = 'text';
        addr.spellcheck = false;
        addr.value = url;
        var ext = mkbtn('⤴');
        ext.title = '외부 Chrome 에서 열기 (구글 로그인 · 크롬 설정 등)';
        bar.appendChild(back); bar.appendChild(fwd); bar.appendChild(rel); bar.appendChild(addr); bar.appendChild(ext);

        var stack = mk('div', 'browser-stack');

        pane.appendChild(strip);
        pane.appendChild(bar);
        pane.appendChild(stack);
        document.getElementById('panes').appendChild(pane);

        // ── MIVIS 탭 ── 이름은 지금 보고 있는 페이지의 제목을 따라간다.
        var tab = mk('button', 'shell-tab');
        tab.dataset.pane = pid;
        tab.title = url;
        var lbl = mk('span', 'tab-label', label || 'Browser');
        var close = mk('span', 'tab-close', '×');
        tab.appendChild(lbl); tab.appendChild(close);
        document.getElementById('shell-tabs').appendChild(tab);

        var w = { tabId: tabId, pid: pid, tab: tab, pane: pane, label: lbl, strip: strip, plus: plus,
                  stack: stack, addr: addr, pages: [], active: null, audioLabel: label || 'Browser' };
        wins[tabId] = w;

        // ── 이벤트 ── 툴바는 **보고 있는 페이지**에 작용한다.
        tab.addEventListener('click', function (ev) {
            if (ev.target === close) return;
            window.activatePane(pid);
        });
        close.addEventListener('click', function (ev) { ev.stopPropagation(); closeWindow(w); });
        plus.addEventListener('click', function () { addPage(w, NEW_TAB_URL, true); });
        back.addEventListener('click', function () { var p = w.active; try { if (p && p.wv.canGoBack()) p.wv.goBack(); } catch (e) {} });
        fwd.addEventListener('click', function () { var p = w.active; try { if (p && p.wv.canGoForward()) p.wv.goForward(); } catch (e) {} });
        rel.addEventListener('click', function () { var p = w.active; try { if (p) p.wv.reload(); } catch (e) {} });
        ext.addEventListener('click', function () {
            var p = w.active;
            var a = (window.pywebview && window.pywebview.api) || null;
            if (p && a && a.open_url_external) a.open_url_external(urlOf(p));   // 현재 페이지를 진짜 Chrome 으로
        });
        addr.addEventListener('keydown', function (ev) {
            if (ev.key !== 'Enter' || !w.active) return;
            var u = normalize(addr.value);
            if (u) { addr.value = u; w.active.wv.src = u; }
        });

        addPage(w, url, true, label);
        window.activatePane(pid);
        return pid;   // 같은 탭을 다시 보여주려는 호출부(예: VS Code)가 쓴다
    };

    function addPage(w, url, activate, label) {
        var wv = document.createElement('webview');
        wv.className = 'browser-webview';
        wv.setAttribute('src', url);
        wv.setAttribute('allowpopups', '');
        wv.setAttribute('partition', 'persist:mivis-browser');   // 로그인/세션 영구 유지(재시작 후에도)
        w.stack.appendChild(wv);

        var el = mk('div', 'browser-page-tab');
        el.setAttribute('role', 'tab');
        var icon = mk('img', 'bpt-icon');
        icon.alt = '';
        icon.hidden = true;
        var title = mk('span', 'bpt-title', label || url);
        var x = mk('span', 'bpt-close', '×');
        x.title = '탭 닫기';
        el.appendChild(icon); el.appendChild(title); el.appendChild(x);
        el.title = url;
        w.strip.insertBefore(el, w.plus);   // '+' 는 항상 끝

        var p = { wv: wv, el: el, titleEl: title, title: label || url, src: url };
        w.pages.push(p);

        el.addEventListener('click', function (ev) {
            if (ev.target === x) return;
            selectPage(w, p);
        });
        x.addEventListener('click', function (ev) { ev.stopPropagation(); closePage(w, p); });
        el.addEventListener('auxclick', function (ev) { if (ev.button === 1) closePage(w, p); });   // 휠 클릭 = 닫기

        var onNav = function (e) {
            if (e.url) el.title = e.url;
            if (w.active === p && document.activeElement !== w.addr && e.url) w.addr.value = e.url;
        };
        wv.addEventListener('did-navigate', onNav);
        wv.addEventListener('did-navigate-in-page', function (e) { if (e.isMainFrame) onNav(e); });
        wv.addEventListener('page-title-updated', function (e) {
            if (!e.title) return;
            p.title = e.title;
            title.textContent = e.title;
            if (w.active === p) w.label.textContent = e.title;
        });
        wv.addEventListener('page-favicon-updated', function (e) {
            var f = e.favicons && e.favicons[0];
            if (f && /^(https?:|data:image\/)/i.test(f)) { icon.src = f; icon.hidden = false; }
        });
        icon.addEventListener('error', function () { icon.hidden = true; });

        // 오디오 소스로 등록(§3.12) — 이 페이지에서 소리가 나면 오디오 패널이 실측으로 잡는다.
        if (window.MivisAudio) window.MivisAudio.register(wv, 'web', label || w.audioLabel);

        if (activate || !w.active) selectPage(w, p);
        return p;
    }

    function selectPage(w, p) {
        w.active = p;
        w.pages.forEach(function (q) {
            var on = q === p;
            q.wv.classList.toggle('inactive', !on);
            q.el.classList.toggle('active', on);
            q.el.setAttribute('aria-selected', on ? 'true' : 'false');
        });
        var u = urlOf(p);
        if (document.activeElement !== w.addr) w.addr.value = u;
        w.label.textContent = p.title;
        w.tab.title = u;
        try { p.el.scrollIntoView({ block: 'nearest', inline: 'nearest' }); } catch (e) { /* noop */ }
    }

    function closePage(w, p) {
        var i = w.pages.indexOf(p);
        if (i < 0) return;
        if (window.MivisAudio) window.MivisAudio.unregister(p.wv);
        p.wv.remove();
        p.el.remove();
        w.pages.splice(i, 1);
        if (!w.pages.length) { closeWindow(w); return; }   // 크롬처럼 마지막 탭을 닫으면 창이 닫힌다
        if (w.active === p) selectPage(w, w.pages[Math.min(i, w.pages.length - 1)]);
    }

    function closeWindow(w) {
        if (!wins[w.tabId]) return;
        var wasActive = w.tab.classList.contains('active');
        w.pages.forEach(function (p) { if (window.MivisAudio) window.MivisAudio.unregister(p.wv); });
        w.tab.remove();
        w.pane.remove();
        delete wins[w.tabId];
        if (wasActive) window.activatePane('pane-shell');
    }

    function findPage(test) {
        for (var k in wins) {
            var w = wins[k];
            for (var i = 0; i < w.pages.length; i++) {
                if (test(w.pages[i])) return { w: w, p: w.pages[i] };
            }
        }
        return null;
    }

    /** 웹뷰의 새 창(window.open · target=_blank)을 **여는 쪽과 같은 브라우저의 새 페이지 탭**으로.
     *  main.js(webviewOpenWindow)가 연 쪽 웹뷰의 webContents id 를 넘겨 부른다.
     *  이 브라우저의 웹뷰가 아니면(AI 에이전트 브라우저 등) false — main.js 가 새 MIVIS 탭으로 연다. */
    window.openBrowserPopup = function (openerId, url) {
        url = normalize(url);
        if (!/^https?:\/\//i.test(url)) return false;
        var hit = findPage(function (p) {
            try { return p.wv.getWebContentsId() === openerId; } catch (e) { return false; }
        });
        if (!hit) return false;
        addPage(hit.w, url, true);
        window.activatePane(hit.w.pid);
        return true;
    };

    /** 이 웹뷰가 든 브라우저 탭을 열고 그 페이지를 보여준다(예: VS Code 타일 재클릭). */
    window.focusBrowserWebview = function (wv) {
        var hit = findPage(function (p) { return p.wv === wv; });
        if (!hit) return false;
        selectPage(hit.w, hit.p);
        window.activatePane(hit.w.pid);
        return true;
    };
})();
