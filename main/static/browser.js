/**
 * MIVIS — 인앱 브라우저 탭 (Electron `<webview>` 백엔드)
 *
 * 중앙 #shell-tabs 탭 시스템(fs_browser.js)을 재사용한다. 브라우저 탭 하나 = 크롬 창 하나:
 *   페이지 탭 줄(+ 새 탭) / 툴바(뒤로·앞으로·새로고침·주소창·☆·찾기·⤴·⋮) / 북마크 바 / `<webview>` 들.
 * Electron 의 풀 크로미움이라 유튜브 등 모든 사이트가 탭 안에서 안정적으로 동작한다.
 *
 * ⚠ 진짜 크롬의 상단 바(크롬 프로그램 자체의 UI)는 가져올 수 없다 — <webview> 는 페이지를 그리는
 *   엔진만 있고 크롬 앱의 화면은 없다. 그래서 자주 쓰는 크롬 기능을 여기 직접 만든다.
 *
 * 페이지 탭 줄이 있는 이유: 예전엔 페이지 하나 = MIVIS 탭 하나라 크롬처럼 한 창 안에서 여러
 * 페이지를 오갈 수 없었고, 새 창 링크는 여는 쪽 페이지를 덮거나(VS Code 의 GitHub 로그인이
 * 기기 코드 화면을 덮었다) MIVIS 탭을 하나 더 만들었다. 이제 새 창은 **여는 쪽 옆 페이지 탭**으로
 * 열린다(main.js webviewOpenWindow → window.openBrowserPopup).
 *
 * 단축키: 포커스가 페이지 **안**에 있으면 키가 웹뷰로 가서 여기서 못 받는다. 그래서 main.js 가
 * before-input-event 로 가로채 window.browserShortcut 을 부른다(VS Code 탭은 제외 — Ctrl+W/F/Tab
 * 은 VS Code 자신의 단축키다). 포커스가 주소창 등 바깥이면 이 파일의 keydown 이 받는다.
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
    var SEARCH_URL = 'https://www.google.com/search?q=';
    var BM_KEY = 'mivis.browser.bookmarks', BM_BAR_KEY = 'mivis.browser.showBookmarks';
    var seq = 0;
    var wins = {};   // tabId -> 창(아래 openBrowserTab 의 w)

    function mk(tag, cls, text) {
        var n = document.createElement(tag);
        if (cls) n.className = cls;
        if (text != null) n.textContent = text;
        return n;
    }
    function mkbtn(txt, title) {
        var b = mk('button', 'browser-btn', txt);
        if (title) b.title = title;
        return b;
    }

    /** 코드가 넘기는 주소(이미 URL 이다). */
    function normalize(u) {
        u = String(u || '').trim();
        if (!u) return '';
        if (!/^[a-z]+:\/\//i.test(u)) u = 'https://' + u;
        return u;
    }

    /** 사람이 주소창에 친 것 → 주소. 주소처럼 보이면 그 사이트, 아니면 구글 검색(크롬과 같다).
     *  예전엔 무엇이든 https:// 를 붙여 "날씨" → https://날씨 로 가서 실패했다. */
    function toUrl(text) {
        var t = String(text || '').trim();
        if (!t) return '';
        if (/^[a-z][a-z0-9+.\-]*:\/\//i.test(t) || /^about:/i.test(t)) return t;
        var local = /^(localhost|127(\.\d{1,3}){3}|\d{1,3}(\.\d{1,3}){3})(:\d+)?(\/|$)/i.test(t);
        var host = !/\s/.test(t) && /^[^\/\s?#]+\.[a-z]{2,}(:\d+)?([\/?#].*)?$/i.test(t);
        if (local) return 'http://' + t;
        if (host) return 'https://' + t;
        return SEARCH_URL + encodeURIComponent(t);
    }

    function urlOf(p) {
        try { return p.wv.getURL() || p.src; } catch (e) { return p.src; }
    }

    // ── 북마크(모든 브라우저 창이 같이 쓴다) ────────────────────────────────
    // 렌더러의 localStorage 에 둔다 — Electron 앱 데이터에 남아 재시작해도 유지된다.
    // 읽기·쓰기가 막혀 있어도(손상·정책) 브라우저는 그대로 돌아야 하므로 전부 try 로 감싼다.
    function loadBookmarks() {
        try {
            var v = JSON.parse(localStorage.getItem(BM_KEY) || '[]');
            return Array.isArray(v) ? v.filter(function (b) { return b && /^https?:\/\//i.test(b.url); }) : [];
        } catch (e) { return []; }
    }
    function saveBookmarks(list) {
        try { localStorage.setItem(BM_KEY, JSON.stringify(list)); } catch (e) { /* noop */ }
        renderAllBookmarkBars();
    }
    function barShown() {
        try { return localStorage.getItem(BM_BAR_KEY) !== '0'; } catch (e) { return true; }
    }
    function setBarShown(on) {
        try { localStorage.setItem(BM_BAR_KEY, on ? '1' : '0'); } catch (e) { /* noop */ }
        renderAllBookmarkBars();
    }
    function isBookmarked(url) {
        return loadBookmarks().some(function (b) { return b.url === url; });
    }
    function toggleBookmark(w) {
        var p = w.active;
        if (!p) return;
        var u = urlOf(p);
        if (!/^https?:\/\//i.test(u)) return;
        var list = loadBookmarks();
        var i = list.findIndex(function (b) { return b.url === u; });
        if (i >= 0) list.splice(i, 1);
        else list.push({ url: u, title: p.title || u, icon: p.favicon || '' });
        saveBookmarks(list);
    }
    function renderAllBookmarkBars() {
        for (var k in wins) { renderBookmarkBar(wins[k]); updateStar(wins[k]); }
    }
    function renderBookmarkBar(w) {
        var list = loadBookmarks();
        w.bmbar.textContent = '';
        w.bmbar.hidden = !(barShown() && list.length);
        list.forEach(function (b) {
            var it = mk('div', 'browser-bm');
            it.title = b.title + '\n' + b.url;
            if (b.icon) {
                var img = mk('img', 'bpt-icon');
                img.alt = '';
                img.src = b.icon;
                img.addEventListener('error', function () { img.remove(); });
                it.appendChild(img);
            }
            it.appendChild(mk('span', 'bm-title', b.title || b.url));
            var x = mk('span', 'bm-del', '×');
            x.title = '북마크 삭제';
            it.appendChild(x);
            it.addEventListener('click', function (ev) {
                if (ev.target === x) {
                    saveBookmarks(loadBookmarks().filter(function (q) { return q.url !== b.url; }));
                    return;
                }
                if (w.active) w.active.wv.src = b.url;
            });
            it.addEventListener('auxclick', function (ev) { if (ev.button === 1) addPage(w, b.url, true); });
            w.bmbar.appendChild(it);
        });
    }
    function updateStar(w) {
        var on = !!(w.active && isBookmarked(urlOf(w.active)));
        w.star.textContent = on ? '★' : '☆';
        w.star.classList.toggle('on', on);
        w.star.title = on ? '북마크 삭제' : '북마크 추가';
    }

    // ── 창 ──────────────────────────────────────────────────────────────
    window.openBrowserTab = function (url, label) {
        url = normalize(url) || NEW_TAB_URL;
        seq += 1;
        var tabId = 'br-' + seq;
        var pid = 'pane-' + tabId;

        var pane = mk('div', 'pane browser-pane');
        pane.id = pid;

        // 페이지 탭 줄
        var strip = mk('div', 'browser-tabs');
        strip.setAttribute('role', 'tablist');
        var plus = mk('button', 'browser-newtab', '+');
        plus.title = '새 탭 (Ctrl+T)';
        strip.appendChild(plus);

        // 툴바
        var bar = mk('div', 'browser-bar');
        var back = mkbtn('◀', '뒤로 (Alt+←)'), fwd = mkbtn('▶', '앞으로 (Alt+→)'), rel = mkbtn('⟳', '새로고침 (Ctrl+R)');
        var addrWrap = mk('div', 'browser-addr-wrap');
        var addr = mk('input', 'browser-addr');
        addr.type = 'text';
        addr.spellcheck = false;
        addr.placeholder = '주소 또는 검색어';
        addr.value = url;
        var star = mk('button', 'browser-star', '☆');
        addrWrap.appendChild(addr);
        addrWrap.appendChild(star);
        var find = mk('div', 'browser-find');
        find.hidden = true;
        var findIn = mk('input', 'browser-find-in');
        findIn.type = 'text';
        findIn.placeholder = '페이지에서 찾기';
        findIn.spellcheck = false;
        var findCount = mk('span', 'browser-find-count', '');
        var findPrev = mkbtn('▲', '이전 (Shift+Enter)'), findNext = mkbtn('▼', '다음 (Enter)'), findClose = mkbtn('×', '닫기 (Esc)');
        [findIn, findCount, findPrev, findNext, findClose].forEach(function (n) { find.appendChild(n); });
        var ext = mkbtn('⤴', '진짜 Chrome 에서 열기 (구글 로그인 · 크롬 설정 등)');
        var more = mkbtn('⋮', '메뉴');
        [back, fwd, rel, addrWrap, find, ext, more].forEach(function (n) { bar.appendChild(n); });

        var bmbar = mk('div', 'browser-bookmarks');
        var stack = mk('div', 'browser-stack');
        var menu = buildMenu();

        pane.appendChild(strip);
        pane.appendChild(bar);
        pane.appendChild(bmbar);
        pane.appendChild(stack);
        pane.appendChild(menu.el);
        document.getElementById('panes').appendChild(pane);

        // MIVIS 탭 — 이름은 지금 보고 있는 페이지의 제목을 따라간다.
        var tab = mk('button', 'shell-tab');
        tab.dataset.pane = pid;
        tab.title = url;
        var lbl = mk('span', 'tab-label', label || 'Browser');
        var close = mk('span', 'tab-close', '×');
        tab.appendChild(lbl); tab.appendChild(close);
        document.getElementById('shell-tabs').appendChild(tab);

        var w = { tabId: tabId, pid: pid, tab: tab, pane: pane, label: lbl, strip: strip, plus: plus,
                  stack: stack, addr: addr, star: star, bmbar: bmbar, find: find, findIn: findIn,
                  findCount: findCount, menu: menu, pages: [], active: null, audioLabel: label || 'Browser' };
        wins[tabId] = w;

        tab.addEventListener('click', function (ev) {
            if (ev.target === close) return;
            window.activatePane(pid);
        });
        close.addEventListener('click', function (ev) { ev.stopPropagation(); closeWindow(w); });
        plus.addEventListener('click', function () { act(w, 'newTab'); });
        back.addEventListener('click', function () { act(w, 'back'); });
        fwd.addEventListener('click', function () { act(w, 'forward'); });
        rel.addEventListener('click', function () { act(w, 'reload'); });
        star.addEventListener('click', function () { toggleBookmark(w); });
        ext.addEventListener('click', function () { act(w, 'external'); });
        more.addEventListener('click', function (ev) { ev.stopPropagation(); toggleMenu(w, more); });
        menu.el.addEventListener('click', function (ev) {
            var t = ev.target.closest('[data-action]');
            if (!t) return;
            var a = t.dataset.action;
            act(w, a);
            // 확대/축소는 여러 번 누르므로 메뉴를 닫지 않는다(크롬도 그렇다)
            if (!/^zoom/.test(a)) menu.el.hidden = true;
        });
        addr.addEventListener('keydown', function (ev) {
            if (ev.isComposing || ev.keyCode === 229) return;   // 한글 조합 중의 Enter/Esc 는 IME 몫
            if (ev.key === 'Escape') { if (w.active) addr.value = urlOf(w.active); addr.blur(); return; }
            if (ev.key !== 'Enter' || !w.active) return;
            var u = toUrl(addr.value);
            if (u) { addr.value = u; w.active.wv.src = u; }
        });
        addr.addEventListener('focus', function () { addr.select(); });

        // 찾기
        findIn.addEventListener('input', function () { runFind(w, true, false); });
        findIn.addEventListener('keydown', function (ev) {
            if (ev.isComposing || ev.keyCode === 229) return;   // 한글 조합 중의 Enter/Esc 는 IME 몫
            if (ev.key === 'Enter') { ev.preventDefault(); runFind(w, !ev.shiftKey, true); }
            else if (ev.key === 'Escape') { closeFind(w); }
        });
        findNext.addEventListener('click', function () { runFind(w, true, true); });
        findPrev.addEventListener('click', function () { runFind(w, false, true); });
        findClose.addEventListener('click', function () { closeFind(w); });

        // 포커스가 주소창 등 **바깥**일 때의 단축키(페이지 안이면 main.js 가 browserShortcut 으로 보낸다)
        pane.addEventListener('keydown', function (ev) {
            var a = keyAction(ev);
            if (a && act(w, a)) { ev.preventDefault(); ev.stopPropagation(); }
        });

        addPage(w, url, true, label);
        renderBookmarkBar(w);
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
        x.title = '탭 닫기 (Ctrl+W)';
        el.appendChild(icon); el.appendChild(title); el.appendChild(x);
        el.title = url;
        w.strip.insertBefore(el, w.plus);   // '+' 는 항상 끝

        var p = { wv: wv, el: el, titleEl: title, title: label || url, src: url, favicon: '' };
        w.pages.push(p);

        el.addEventListener('click', function (ev) {
            if (ev.target === x) return;
            selectPage(w, p);
        });
        x.addEventListener('click', function (ev) { ev.stopPropagation(); closePage(w, p); });
        el.addEventListener('auxclick', function (ev) { if (ev.button === 1) closePage(w, p); });   // 휠 클릭 = 닫기

        var onNav = function (e) {
            if (e.url) el.title = e.url;
            if (w.active === p) {
                if (document.activeElement !== w.addr && e.url) w.addr.value = e.url;
                updateStar(w);
            }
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
            if (f && /^(https?:|data:image\/)/i.test(f)) { icon.src = f; icon.hidden = false; p.favicon = f; }
        });
        icon.addEventListener('error', function () { icon.hidden = true; });
        wv.addEventListener('found-in-page', function (e) {
            var r = e.result || {};
            if (w.active === p && r.finalUpdate) {
                w.findCount.textContent = r.matches ? (r.activeMatchOrdinal + '/' + r.matches) : '0/0';
            }
        });

        // 오디오 소스로 등록(§3.12) — 이 페이지에서 소리가 나면 오디오 패널이 실측으로 잡는다.
        if (window.MivisAudio) window.MivisAudio.register(wv, 'web', label || w.audioLabel);

        if (activate || !w.active) selectPage(w, p);
        return p;
    }

    function selectPage(w, p) {
        if (w.active && w.active !== p && !w.find.hidden) closeFind(w);
        w.active = p;
        w.pages.forEach(function (q) {
            var on = q === p;
            q.wv.classList.toggle('inactive', !on);
            q.el.classList.toggle('active', on);
            q.el.setAttribute('aria-selected', on ? 'true' : 'false');
        });
        // 탭을 바꾸면 주소창은 **무조건** 그 페이지 주소다(입력 중 보호는 같은 페이지의 이동에만 —
        // Ctrl+T 직후 주소창에 포커스가 있는 채로 Ctrl+Tab 하면 옛 주소가 남았었다).
        var u = urlOf(p);
        w.addr.value = u;
        w.label.textContent = p.title;
        w.tab.title = u;
        updateStar(w);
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

    // ── 동작(버튼·메뉴·단축키가 모두 여기로) ────────────────────────────────
    var ZOOM_STEP = 0.5, ZOOM_MIN = -5, ZOOM_MAX = 5;

    function zoomOf(p) { try { return p.wv.getZoomLevel() || 0; } catch (e) { return 0; } }
    function setZoom(w, level) {
        var p = w.active;
        if (!p) return;
        level = Math.max(ZOOM_MIN, Math.min(ZOOM_MAX, level));
        try { p.wv.setZoomLevel(level); } catch (e) { /* noop */ }
        w.menu.zoomLabel.textContent = Math.round(Math.pow(1.2, level) * 100) + '%';
    }

    /** 처리했으면 true. */
    function act(w, a) {
        var p = w.active;
        switch (a) {
            case 'newTab': addPage(w, NEW_TAB_URL, true); setTimeout(function () { w.addr.focus(); }, 0); return true;
            case 'closeTab': if (p) closePage(w, p); return true;
            case 'nextTab':
            case 'prevTab':
                if (w.pages.length > 1 && p) {
                    var i = w.pages.indexOf(p) + (a === 'nextTab' ? 1 : -1);
                    selectPage(w, w.pages[(i + w.pages.length) % w.pages.length]);
                }
                return true;
            case 'focusAddr': w.addr.focus(); return true;
            case 'find': openFind(w); return true;
            case 'reload': try { if (p) p.wv.reload(); } catch (e) {} return true;
            case 'back': try { if (p && p.wv.canGoBack()) p.wv.goBack(); } catch (e) {} return true;
            case 'forward': try { if (p && p.wv.canGoForward()) p.wv.goForward(); } catch (e) {} return true;
            case 'zoomIn': if (p) setZoom(w, zoomOf(p) + ZOOM_STEP); return true;
            case 'zoomOut': if (p) setZoom(w, zoomOf(p) - ZOOM_STEP); return true;
            case 'zoomReset': setZoom(w, 0); return true;
            case 'print': try { if (p) p.wv.print(); } catch (e) {} return true;
            case 'devtools': try { if (p) p.wv.openDevTools(); } catch (e) {} return true;
            case 'bookmark': toggleBookmark(w); return true;
            case 'toggleBookmarkBar': setBarShown(!barShown()); return true;
            case 'external': {
                var api = (window.pywebview && window.pywebview.api) || null;
                if (p && api && api.open_url_external) api.open_url_external(urlOf(p));   // 현재 페이지를 진짜 Chrome 으로
                return true;
            }
        }
        var m = /^tab(\d)$/.exec(a || '');
        if (m && w.pages.length) {
            var n = +m[1];
            selectPage(w, n === 9 ? w.pages[w.pages.length - 1] : (w.pages[n - 1] || w.pages[w.pages.length - 1]));
            return true;
        }
        return false;
    }

    /** 키 → 동작 이름. main.js 의 browserShortcutAction 과 같은 표다(그쪽은 페이지 안 키). */
    function keyAction(ev) {
        var ctrl = ev.ctrlKey || ev.metaKey, k = (ev.key || '').toLowerCase();
        if (ctrl && !ev.altKey) {
            if (k === 't') return 'newTab';
            if (k === 'w') return 'closeTab';
            if (k === 'tab') return ev.shiftKey ? 'prevTab' : 'nextTab';
            if (k === 'pagedown') return 'nextTab';
            if (k === 'pageup') return 'prevTab';
            if (k === 'l') return 'focusAddr';
            if (k === 'f') return 'find';
            if (k === 'r') return 'reload';
            if (k === 'd') return 'bookmark';
            if (k === 'p') return 'print';
            if (k === '=' || k === '+') return 'zoomIn';
            if (k === '-') return 'zoomOut';
            if (k === '0') return 'zoomReset';
            if (ev.shiftKey && k === 'b') return 'toggleBookmarkBar';
            if (/^[1-9]$/.test(k)) return 'tab' + k;
        }
        if (ev.altKey && !ctrl) {
            if (k === 'arrowleft') return 'back';
            if (k === 'arrowright') return 'forward';
            if (k === 'd') return 'focusAddr';
        }
        if (k === 'f5') return 'reload';
        if (k === 'f6') return 'focusAddr';
        if (k === 'f12') return 'devtools';
        return null;
    }

    // ── 찾기 ──────────────────────────────────────────────────────────────
    function openFind(w) {
        w.find.hidden = false;
        w.findIn.focus();
        w.findIn.select();
        if (w.findIn.value) runFind(w, true, false);
    }
    function runFind(w, forward, next) {
        var p = w.active, q = w.findIn.value;
        if (!p) return;
        if (!q) { try { p.wv.stopFindInPage('clearSelection'); } catch (e) {} w.findCount.textContent = ''; return; }
        try { p.wv.findInPage(q, { forward: forward, findNext: !next ? true : false }); } catch (e) { /* noop */ }
    }
    function closeFind(w) {
        w.find.hidden = true;
        w.findCount.textContent = '';
        try { if (w.active) w.active.wv.stopFindInPage('clearSelection'); } catch (e) { /* noop */ }
    }

    // ── ⋮ 메뉴 ────────────────────────────────────────────────────────────
    // 열림 상태는 el.hidden **하나**로만 본다(객체에 따로 두면 둘이 어긋난다 — 실제로 메뉴가
    // 처음부터 열린 채 만들어지고 Esc 로도 안 닫혔다).
    function buildMenu() {
        var el = mk('div', 'browser-menu');
        el.setAttribute('role', 'menu');
        el.hidden = true;
        var items = [];
        function item(text, keys, a) {
            var it = mk('button', 'bm-item');
            it.appendChild(mk('span', 'bm-text', text));
            if (keys) it.appendChild(mk('span', 'bm-keys', keys));
            it.dataset.action = a;
            el.appendChild(it);
            items.push(it);
            return it;
        }
        function sep() { el.appendChild(mk('div', 'bm-sep')); }
        item('새 탭', 'Ctrl+T', 'newTab');
        sep();
        var zoom = mk('div', 'bm-zoom');
        zoom.appendChild(mk('span', 'bm-text', '확대/축소'));
        var zOut = mk('button', 'bm-zbtn', '−'); zOut.dataset.action = 'zoomOut';
        var zLbl = mk('span', 'bm-zlabel', '100%');
        var zIn = mk('button', 'bm-zbtn', '+'); zIn.dataset.action = 'zoomIn';
        zLbl.title = '100% 로 (Ctrl+0)';
        zLbl.dataset.action = 'zoomReset';
        [zOut, zLbl, zIn].forEach(function (n) { zoom.appendChild(n); });
        el.appendChild(zoom);
        sep();
        item('페이지에서 찾기', 'Ctrl+F', 'find');
        item('인쇄', 'Ctrl+P', 'print');
        item('북마크 추가/삭제', 'Ctrl+D', 'bookmark');
        var barItem = item('북마크 바 표시', 'Ctrl+Shift+B', 'toggleBookmarkBar');
        sep();
        item('개발자 도구', 'F12', 'devtools');
        item('진짜 Chrome 에서 열기', '', 'external');
        return { el: el, zoomLabel: zLbl, barItem: barItem };
    }
    function toggleMenu(w, anchor) {
        var m = w.menu;
        if (!m.el.hidden) { m.el.hidden = true; return; }
        if (w.active) m.zoomLabel.textContent = Math.round(Math.pow(1.2, zoomOf(w.active)) * 100) + '%';
        m.barItem.classList.toggle('checked', barShown());
        var pr = w.pane.getBoundingClientRect(), ar = anchor.getBoundingClientRect();
        m.el.style.top = (ar.bottom - pr.top + 4) + 'px';
        m.el.style.right = Math.max(4, pr.right - ar.right) + 'px';
        m.el.hidden = false;
    }
    // 메뉴 바깥을 누르면 닫는다. 웹뷰 안을 누르면 이 창은 blur 를 받는다.
    function closeMenus() {
        for (var k in wins) wins[k].menu.el.hidden = true;
    }
    document.addEventListener('click', function (ev) {
        if (ev.target.closest && ev.target.closest('.browser-menu')) return;
        closeMenus();
    });
    window.addEventListener('blur', closeMenus);
    document.addEventListener('keydown', function (ev) { if (ev.key === 'Escape') closeMenus(); });

    // ── 바깥(main.js)에서 부르는 것 ─────────────────────────────────────────
    function findPage(test) {
        for (var k in wins) {
            var w = wins[k];
            for (var i = 0; i < w.pages.length; i++) {
                if (test(w.pages[i])) return { w: w, p: w.pages[i] };
            }
        }
        return null;
    }
    function byContentsId(id) {
        return findPage(function (p) {
            try { return p.wv.getWebContentsId() === id; } catch (e) { return false; }
        });
    }

    /** 웹뷰의 새 창(window.open · target=_blank)을 **여는 쪽과 같은 브라우저의 새 페이지 탭**으로.
     *  main.js(webviewOpenWindow)가 연 쪽 웹뷰의 webContents id 를 넘겨 부른다.
     *  이 브라우저의 웹뷰가 아니면(AI 에이전트 브라우저 등) false — main.js 가 새 MIVIS 탭으로 연다. */
    window.openBrowserPopup = function (openerId, url) {
        url = normalize(url);
        if (!/^https?:\/\//i.test(url)) return false;
        var hit = byContentsId(openerId);
        if (!hit) return false;
        addPage(hit.w, url, true);
        window.activatePane(hit.w.pid);
        return true;
    };

    /** 페이지 **안**에서 누른 단축키(main.js before-input-event 가 가로채 보낸다). */
    window.browserShortcut = function (contentsId, action) {
        var hit = byContentsId(contentsId);
        return hit ? act(hit.w, action) : false;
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
