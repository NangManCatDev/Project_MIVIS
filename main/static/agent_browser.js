/**
 * JARVIS — AI 에이전트 워크스페이스 (격리 브라우저 + 활동 패널).
 *
 * 한 탭에 위=격리 프로필 webview(에이전트가 연 페이지), 아래=활동 패널.
 * 에이전트가 페이지를 열고(🌐) 읽고(📖 — 추출 텍스트 일부) 작성(✍ — 요약 실시간)하는
 * 과정이 이 탭 안에서 가시적으로 흐른다. 격리 partition("jarvis-agent", persist 아님)이라
 * 기존 로그인·쿠키와 분리. 보기/읽기 전용(클릭·폼·로그인 기능 없음).
 *
 * 백엔드(ws_gui)가 _send/request 로 호출:
 *   openAgentWebPage / navigateAgentWebPage / readAgentWebPage(반환) + agentReset / agentWrite.
 */
'use strict';

(function () {
    var seq = 0;
    var ws = null;   // { pid, wv, addr, lbl, log, ready, taskActive, writeBody }

    // 페이지 안에 '가상 마우스'(에이전트가 조작하는 커서)를 띄우는 주입 스크립트.
    // pointer-events:none → 실제 클릭/입력은 일으키지 않는 순수 시각 요소(보기/읽기 전용 유지).
    var CURSOR_JS = [
        '(function(){',
        '  if (window.__jvCursor) return true;',
        '  var c = document.createElement("div");',
        '  c.id = "__jv_cursor";',
        '  c.style.cssText = "position:fixed;left:50%;top:28%;width:26px;height:26px;z-index:2147483647;pointer-events:none;transition:left .6s cubic-bezier(.34,.1,.2,1),top .6s cubic-bezier(.34,.1,.2,1);filter:drop-shadow(0 0 6px rgba(57,197,187,.9))";',
        '  c.innerHTML = \'<svg width="26" height="26" viewBox="0 0 24 24"><path d="M4 2 L4 20 L9.2 15 L12.6 22 L15.4 20.8 L12 14 L19 14 Z" fill="#39C5BB" stroke="#02181c" stroke-width="1.3" stroke-linejoin="round"/></svg>\';',
        '  (document.body||document.documentElement).appendChild(c);',
        '  window.__jvCursor = c;',
        '  window.__jvMove = function(x,y){ c.style.left=x+"px"; c.style.top=y+"px"; };',
        '  return true;',
        '})();'
    ].join('\n');

    // 페이지를 위→아래로 스크롤하며 커서가 본문을 따라 훑는 '읽기 동작'(Promise 반환).
    // 화면이 에이전트의 읽기에 따라 실제로 움직인다.
    var READ_ANIM_JS = [
        '(function(dur){',
        '  var c = window.__jvCursor; if(!c) return false;',
        '  return new Promise(function(resolve){',
        '    var winH = window.innerHeight, winW = window.innerWidth;',
        '    var bH = document.body ? document.body.scrollHeight : 0;',
        '    var docH = Math.max(bH, document.documentElement.scrollHeight);',
        '    var maxScroll = Math.max(0, docH - winH);',
        '    var steps = 12, i = 0;',
        '    function step(){',
        '      var t = steps ? i/steps : 1;',
        '      window.scrollTo({top: Math.round(maxScroll*t), behavior:"smooth"});',
        '      var cx = winW*(0.22 + 0.50*(i%2));',     // 줄을 읽듯 좌↔우 교차
        '      var cy = winH*(0.30 + 0.42*t);',         // 스크롤에 맞춰 아래로
        '      c.style.left = Math.round(cx)+"px";',
        '      c.style.top = Math.round(cy)+"px";',
        '      i++;',
        '      if(i<=steps) setTimeout(step, Math.max(130, dur/steps));',
        '      else setTimeout(resolve, 320);',
        '    }',
        '    step();',
        '  });',
        '})(2800);'
    ].join('\n');

    function ensureCursor() {
        if (!ws || !ws.wv) return;
        try { ws.wv.executeJavaScript(CURSOR_JS, false); } catch (e) {}
    }
    // 읽기 스윕(스크롤 + 커서 이동) 실행. 항상 Promise 반환.
    function readSweep() {
        if (!ws || !ws.wv) return Promise.resolve();
        try {
            var p = ws.wv.executeJavaScript(READ_ANIM_JS, true);
            return (p && p.then) ? p.catch(function () {}) : Promise.resolve();
        } catch (e) { return Promise.resolve(); }
    }

    function normalize(u) {
        u = String(u || '').trim();
        if (!u) return 'about:blank';
        if (!/^[a-z]+:\/\//i.test(u)) u = 'https://' + u;
        return u;
    }
    function scrollLog() { if (ws && ws.log) ws.log.scrollTop = ws.log.scrollHeight; }
    function addStep(icon, text) {
        if (!ws) return;
        ws.taskActive = true;                 // 브라우저 작업이 시작됨(작성 표시 허용)
        var d = document.createElement('div');
        d.className = 'agent-step';
        d.textContent = icon + '  ' + text;
        ws.log.appendChild(d);
        scrollLog();
    }

    function ensureWorkspace(initialUrl) {
        if (ws && document.getElementById(ws.pid)) return ws;
        seq += 1;
        var pid = 'pane-agent-' + seq;

        var pane = document.createElement('div');
        pane.className = 'pane agent-workspace';
        pane.id = pid;

        // ── 상단: 브라우저 바 + webview ──
        var bar = document.createElement('div');
        bar.className = 'browser-bar';
        var badge = document.createElement('span');
        badge.className = 'agent-badge';
        badge.textContent = '🤖 AGENT';
        var addr = document.createElement('input');
        addr.className = 'browser-addr';
        addr.type = 'text';
        addr.readOnly = true;
        bar.appendChild(badge);
        bar.appendChild(addr);

        var wv = document.createElement('webview');
        wv.className = 'browser-webview';
        wv.setAttribute('partition', 'jarvis-agent');           // persist 아님 → 격리
        wv.setAttribute('src', initialUrl || 'about:blank');    // 초기 src 로 로드

        // ── 하단: 활동 패널 ──
        var act = document.createElement('div');
        act.className = 'agent-activity';
        var head = document.createElement('div');
        head.className = 'agent-act-head';
        head.textContent = 'AGENT ACTIVITY';
        var log = document.createElement('div');
        log.className = 'agent-act-log';
        act.appendChild(head);
        act.appendChild(log);

        pane.appendChild(bar);
        pane.appendChild(wv);
        pane.appendChild(act);
        document.getElementById('panes').appendChild(pane);

        // ── 탭 ──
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

        ws = { pid: pid, wv: wv, addr: addr, lbl: lbl, log: log,
               ready: false, taskActive: false, writeBody: null };

        stab.addEventListener('click', function (ev) {
            if (ev.target === close) return;
            window.activatePane(pid);
        });
        close.addEventListener('click', function (ev) {
            ev.stopPropagation();
            try { stab.remove(); pane.remove(); } catch (e) {}
            ws = null;
            window.activatePane('pane-shell');
        });
        wv.addEventListener('dom-ready', function () { if (ws) ws.ready = true; ensureCursor(); });
        wv.addEventListener('did-navigate', function (e) { if (e.url) addr.value = e.url; });
        wv.addEventListener('page-title-updated', function (e) { if (e.title) lbl.textContent = e.title; });
        return ws;
    }

    // ── 백엔드가 호출하는 함수들 ──
    window.openAgentWebPage = function (url) {
        var u = normalize(url);
        if (ws && document.getElementById(ws.pid)) {
            try { ws.wv.loadURL(u); } catch (e) { try { ws.wv.src = u; } catch (e2) {} }
        } else {
            ensureWorkspace(u);
        }
        if (ws) {
            ws.addr.value = u;
            window.activatePane(ws.pid);
            addStep('🌐', '페이지 열기: ' + u);
        }
        return true;
    };
    window.navigateAgentWebPage = function (url) { return window.openAgentWebPage(url); };

    // 가상 마우스를 화면 비율(0~1)로 이동(시각 전용). 백엔드/에이전트가 호출 가능.
    window.agentPointCursor = function (xr, yr) {
        if (!ws || !ws.wv) return false;
        ensureCursor();
        var x = 'Math.round(window.innerWidth*' + (Number(xr) || 0.5) + ')';
        var y = 'Math.round(window.innerHeight*' + (Number(yr) || 0.4) + ')';
        try { ws.wv.executeJavaScript('window.__jvMove && window.__jvMove(' + x + ',' + y + ')', true); } catch (e) {}
        return true;
    };

    // 현재 페이지 텍스트 반환(Promise). 읽기 전에 화면을 따라 스크롤+커서를 움직여
    // 에이전트가 '읽는 동작'을 탭 안에서 실제로 보이게 한 뒤 텍스트를 추출한다.
    window.readAgentWebPage = function () {
        return new Promise(function (resolve) {
            if (!ws || !ws.wv) { resolve(''); return; }
            var wv = ws.wv, tries = 0;
            addStep('📖', '페이지 읽는 중…');
            function extract() {
                try {
                    wv.executeJavaScript(
                        '(document.title||"") + "\\n\\n" + ((document.body && document.body.innerText) || "")',
                        false
                    ).then(function (txt) {
                        var s = String(txt || '').slice(0, 20000);
                        var title = (s.split('\n')[0] || '').slice(0, 60);
                        addStep('📖', '읽기 완료 — ' + title + ' (' + s.length + '자)');
                        if (ws) {     // 추출 텍스트 일부를 보여줌(읽는 과정 가시화)
                            var snip = document.createElement('div');
                            snip.className = 'agent-read-snip';
                            snip.textContent = s.slice(0, 600) + (s.length > 600 ? ' …' : '');
                            ws.log.appendChild(snip);
                            scrollLog();
                        }
                        resolve(s);
                    }).catch(function () { resolve(''); });
                } catch (e) { resolve(''); }
            }
            function tryRead() {
                tries += 1;
                var loading = true;
                try { loading = wv.isLoading(); } catch (e) { loading = false; }
                if ((!ws.ready || loading) && tries < 40) { setTimeout(tryRead, 200); return; }
                ensureCursor();
                addStep('👆', '화면을 따라 읽는 중…');   // 가상 마우스로 본문을 훑음
                readSweep().then(extract);
            }
            tryRead();
        });
    };

    // 새 메시지 시작 — 활동 패널 초기화 (백엔드가 호출). 탭 없으면 no-op.
    window.agentReset = function () {
        if (!ws) return;
        ws.log.innerHTML = '';
        ws.taskActive = false;
        ws.writeBody = null;
    };
    // 에이전트 응답 텍스트를 실시간으로 활동 패널에 작성(요약 과정 가시화).
    // 이번 턴에 브라우저 작업(open/read)이 있었을 때만 표시한다.
    window.agentWrite = function (chunk) {
        if (!ws || !ws.taskActive) return;
        if (!ws.writeBody) {
            var block = document.createElement('div');
            block.className = 'agent-write';
            var h = document.createElement('div');
            h.className = 'agent-write-head';
            h.textContent = '✍ 작성';
            var body = document.createElement('div');
            body.className = 'agent-write-body';
            block.appendChild(h);
            block.appendChild(body);
            ws.log.appendChild(block);
            ws.writeBody = body;
        }
        ws.writeBody.textContent += String(chunk || '');
        scrollLog();
    };
})();
