/**
 * JARVIS — 인앱 브라우저 탭 (Qt/QtWebEngine 백엔드 전용)
 *
 * 중앙 #shell-tabs 탭 시스템(fs_browser.js)을 재사용한다. 브라우저 탭은:
 *   - HTML: 주소창/탐색 버튼 툴바 + 빈 슬롯(.browser-slot)
 *   - 실제 웹 콘텐츠: Python(qt_gui)이 슬롯 위치에 QWebEngineView 를 겹쳐 표시
 * 그래서 구글/유튜브 등 임의 사이트가 "탭 안에서" 열린다(iframe X-Frame 제약 회피).
 *
 * pywebview 백엔드에는 api.browser_* 가 없으므로 openBrowserTab 은 동작하지 않는다
 * (apps.js 가 그 경우 외부 앱 실행으로 폴백).
 */
'use strict';

(function () {
    function api() { return (window.pywebview && window.pywebview.api) || null; }
    function $(id) { return document.getElementById(id); }

    var tabs = {};   // tabId -> { tab, pane, slot, addr, label }
    var seq = 0;

    // 인앱 QtWebEngine 이 크래시하는 무거운 사이트 → 외부 실제 Chrome 으로 연다.
    // 키워드 "부분일치" 라 'youtube' 만 쳐도 잡힌다. (추가 시 키워드 한 줄)
    var EXTERNAL_KEYWORDS = ['youtube', 'youtu.be'];
    function isExternal(url) {
        var s = String(url || '').toLowerCase();
        var h = s;
        try { h = new URL(s).hostname.toLowerCase(); } catch (e) { /* full URL 아님 */ }
        return EXTERNAL_KEYWORDS.some(function (k) {
            return h.indexOf(k) !== -1 || s.indexOf(k) !== -1;
        });
    }
    // 외부로 열 때 URL 정규화: 정상 유튜브 URL 은 그대로(영상 id 보존), 'youtube' 만 친 경우 홈으로.
    function externalUrlFor(url) {
        var s = String(url || '');
        if (/youtube\.com|youtu\.be/i.test(s)) return s;
        if (/youtube/i.test(s)) return 'https://www.youtube.com';
        return s;
    }
    // 외부로 처리했으면 true. (api.open_url_external 우선, 없으면 open_app('chrome') 폴백)
    function openedExternally(url) {
        if (!isExternal(url)) return false;
        var a = api();
        var target = externalUrlFor(url);
        if (a && a.open_url_external) { a.open_url_external(target); return true; }
        if (a && a.open_app) { a.open_app('chrome'); return true; }
        return false;
    }

    function btn(txt) {
        var b = document.createElement('button');
        b.className = 'browser-btn';
        b.textContent = txt;
        return b;
    }

    function sendRect(tabId) {
        var t = tabs[tabId];
        var a = api();
        if (!t || !a || !a.browser_set_rect) return;
        var r = t.slot.getBoundingClientRect();
        a.browser_set_rect(r.left, r.top, r.width, r.height);
    }

    window.openBrowserTab = function (url, label) {
        var a = api();
        if (!a || !a.browser_open) return;   // Qt 백엔드 아니면 무시(apps.js 가 폴백)
        if (openedExternally(url)) return;   // 유튜브 등 무거운 사이트 → 외부 Chrome (크래시 회피)

        seq += 1;
        var tabId = 'br-' + seq;
        var pid = 'pane-' + tabId;

        // ── pane: 툴바 + 슬롯 ──
        var pane = document.createElement('div');
        pane.className = 'pane browser-pane';
        pane.id = pid;

        var bar = document.createElement('div');
        bar.className = 'browser-bar';
        var back = btn('◀'), fwd = btn('▶'), rel = btn('⟳');
        var addr = document.createElement('input');
        addr.className = 'browser-addr';
        addr.type = 'text';
        addr.spellcheck = false;
        addr.value = url || '';
        bar.appendChild(back); bar.appendChild(fwd); bar.appendChild(rel); bar.appendChild(addr);

        var slot = document.createElement('div');
        slot.className = 'browser-slot';

        pane.appendChild(bar);
        pane.appendChild(slot);
        $('panes').appendChild(pane);

        // ── 탭 ──
        var tab = document.createElement('button');
        tab.className = 'shell-tab';
        tab.dataset.pane = pid;
        tab.title = url || label || 'Browser';
        var lbl = document.createElement('span');
        lbl.className = 'tab-label';
        lbl.textContent = label || 'Browser';
        var close = document.createElement('span');
        close.className = 'tab-close';
        close.textContent = '×';
        tab.appendChild(lbl);
        tab.appendChild(close);
        $('shell-tabs').appendChild(tab);

        tabs[tabId] = { tab: tab, pane: pane, slot: slot, addr: addr, label: lbl };

        // ── 이벤트 ──
        tab.addEventListener('click', function (ev) {
            if (ev.target === close) return;
            window.activatePane(pid);
        });
        close.addEventListener('click', function (ev) { ev.stopPropagation(); closeTab(tabId); });
        back.addEventListener('click', function () { a.browser_back && a.browser_back(tabId); });
        fwd.addEventListener('click', function () { a.browser_forward && a.browser_forward(tabId); });
        rel.addEventListener('click', function () { a.browser_reload && a.browser_reload(tabId); });
        addr.addEventListener('keydown', function (ev) {
            if (ev.key !== 'Enter') return;
            var u = addr.value.trim();
            if (u && !/^https?:\/\//i.test(u)) u = 'https://' + u;
            addr.value = u;
            if (!u) return;
            if (openedExternally(u)) { addr.blur(); return; }   // 유튜브 등 → 외부 Chrome
            if (a.browser_navigate) a.browser_navigate(tabId, u);
        });

        a.browser_open(tabId, url || 'about:blank');
        window.activatePane(pid);   // → __onPaneChange → browser_set_active + sendRect
    };

    function closeTab(tabId) {
        var t = tabs[tabId];
        if (!t) return;
        var wasActive = t.tab.classList.contains('active');
        var a = api();
        if (a && a.browser_close) a.browser_close(tabId);
        t.tab.remove();
        t.pane.remove();
        delete tabs[tabId];
        if (wasActive) window.activatePane('pane-shell');
    }

    // 탭 전환 훅 (fs_browser.activatePane 이 호출) — 브라우저 탭이면 Qt 뷰 표시·위치, 아니면 전부 숨김.
    window.__onPaneChange = function (pid) {
        var a = api();
        if (!a || !a.browser_set_active) return;
        var found = null;
        for (var id in tabs) { if (tabs[id].pane.id === pid) { found = id; break; } }
        if (found) {
            a.browser_set_active(found);
            sendRect(found);
        } else {
            a.browser_set_active('');   // 채팅/파일 탭 → 모든 브라우저 뷰 숨김
        }
    };

    // Python → JS : 페이지 제목 / URL 동기화
    window.setBrowserTabTitle = function (tabId, title) {
        var t = tabs[tabId];
        if (t && title) t.label.textContent = title;
    };
    window.setBrowserTabUrl = function (tabId, url) {
        var t = tabs[tabId];
        if (t && document.activeElement !== t.addr) t.addr.value = url;
    };

    // 창 크기 변경 시 활성 브라우저 탭의 슬롯 위치 재전송
    window.addEventListener('resize', function () {
        for (var id in tabs) {
            if (tabs[id].tab.classList.contains('active')) { sendRect(id); break; }
        }
    });
})();
