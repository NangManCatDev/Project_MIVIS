/**
 * JARVIS — AI 에이전트 전용 브라우저 (격리 프로필).
 *
 * Main Chat 에이전트가 open_web_page / navigate_web_page / read_web_page 도구로 제어한다.
 * 사용자용 브라우저(browser.js, partition="persist:jarvis-browser")와 달리 partition 을
 * "jarvis-agent"(persist 아님 = 인메모리)로 둬 기존 로그인·쿠키를 공유하지 않는다(격리).
 * 에이전트 탭은 하나만 두고 재사용. 보기/읽기 전용 — 클릭·폼·다운로드·로그인 기능은 없다.
 */
'use strict';

(function () {
    var seq = 0;
    var tab = null;   // { pid, wv, addr, lbl }

    function normalize(u) {
        u = String(u || '').trim();
        if (!u) return 'about:blank';
        if (!/^[a-z]+:\/\//i.test(u)) u = 'https://' + u;
        return u;
    }

    function ensureTab(initialUrl) {
        if (tab && document.getElementById(tab.pid)) return tab;
        seq += 1;
        var pid = 'pane-agent-' + seq;

        var pane = document.createElement('div');
        pane.className = 'pane browser-pane';
        pane.id = pid;

        var bar = document.createElement('div');
        bar.className = 'browser-bar';
        var badge = document.createElement('span');
        badge.className = 'agent-badge';
        badge.textContent = '🤖 AGENT';
        var addr = document.createElement('input');
        addr.className = 'browser-addr';
        addr.type = 'text';
        addr.readOnly = true;                 // 에이전트가 제어 — 사용자 입력 불가(보기 전용)
        bar.appendChild(badge);
        bar.appendChild(addr);

        var wv = document.createElement('webview');
        wv.className = 'browser-webview';
        wv.setAttribute('partition', 'jarvis-agent');   // persist 아님 → 격리(쿠키/로그인 비공유)
        wv.setAttribute('src', initialUrl || 'about:blank');   // 초기 src 로 로드(생성 직후 .src 변경은 타이밍 이슈)

        pane.appendChild(bar);
        pane.appendChild(wv);
        document.getElementById('panes').appendChild(pane);

        var stab = document.createElement('button');
        stab.className = 'shell-tab';
        stab.dataset.pane = pid;
        var lbl = document.createElement('span');
        lbl.className = 'tab-label';
        lbl.textContent = 'AI Agent';
        var close = document.createElement('span');
        close.className = 'tab-close';
        close.textContent = '×';
        stab.appendChild(lbl);
        stab.appendChild(close);
        document.getElementById('shell-tabs').appendChild(stab);

        tab = { pid: pid, wv: wv, addr: addr, lbl: lbl, ready: false };

        stab.addEventListener('click', function (ev) {
            if (ev.target === close) return;
            window.activatePane(pid);
        });
        close.addEventListener('click', function (ev) {
            ev.stopPropagation();
            try { stab.remove(); pane.remove(); } catch (e) {}
            tab = null;
            window.activatePane('pane-shell');
        });
        wv.addEventListener('dom-ready', function () { if (tab) tab.ready = true; });
        wv.addEventListener('did-navigate', function (e) { if (e.url) addr.value = e.url; });
        wv.addEventListener('page-title-updated', function (e) { if (e.title) lbl.textContent = e.title; });
        return tab;
    }

    // 에이전트 도구 → 이 함수들 (preload 가 WS 메시지로 호출)
    window.openAgentWebPage = function (url) {
        var u = normalize(url);
        if (tab && document.getElementById(tab.pid)) {
            try { tab.wv.loadURL(u); } catch (e) { try { tab.wv.src = u; } catch (e2) {} }   // 기존 탭 이동
        } else {
            ensureTab(u);                       // 새 탭은 초기 src 로 로드
        }
        if (tab) { tab.addr.value = u; window.activatePane(tab.pid); }
        return true;
    };
    window.navigateAgentWebPage = function (url) {
        return window.openAgentWebPage(url);   // 단일 탭 재사용 → 열기와 동일
    };
    // 현재 페이지 텍스트 반환 (Promise). dom-ready + 로드완료까지 기다린 뒤 읽는다.
    window.readAgentWebPage = function () {
        return new Promise(function (resolve) {
            if (!tab || !tab.wv) { resolve(''); return; }
            var wv = tab.wv, tries = 0;
            function tryRead() {
                tries += 1;
                var loading = true;
                try { loading = wv.isLoading(); } catch (e) { loading = false; }
                if ((!tab.ready || loading) && tries < 40) { setTimeout(tryRead, 200); return; }  // ~8초 대기
                try {
                    wv.executeJavaScript(
                        '(document.title||"") + "\\n\\n" + ((document.body && document.body.innerText) || "")',
                        false
                    ).then(function (txt) {
                        resolve(String(txt || '').slice(0, 20000));   // 과도한 길이 컷
                    }).catch(function () { resolve(''); });
                } catch (e) { resolve(''); }
            }
            tryRead();
        });
    };
})();
