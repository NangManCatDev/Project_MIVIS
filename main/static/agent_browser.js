/**
 * JARVIS — AI 에이전트 워크스페이스 (격리 브라우저 + 활동 패널).
 *
 * 한 탭에 위=격리 프로필 webview(에이전트가 연 페이지), 아래=활동 패널.
 * 에이전트가 페이지를 열고(🌐) 빠르게 훑고(🔍 — 화면 스캔) 핵심 근거 문장을 강조(🖍 —
 * 화면이 각 문장으로 스크롤되며 색으로 표시)한 뒤 응답을 작성(✍ — 실시간)하는 과정이
 * 이 탭 안에서 가시적으로 흐른다. 격리 partition("jarvis-agent", persist 아님)이라
 * 기존 로그인·쿠키와 분리. 보기/읽기 전용(클릭·폼·로그인 기능 없음).
 *
 * 백엔드(ws_gui)가 _send/request 로 호출:
 *   openAgentWebPage / navigateAgentWebPage / readAgentWebPage(반환) /
 *   agentHighlight(근거 강조) + agentReset / agentWrite.
 */
'use strict';

(function () {
    var seq = 0;
    var ws = null;   // { pid, wv, addr, lbl, log, ready, taskActive, writeBody }

    // 페이지를 위→아래로 빠르게 스크롤하며 훑은 뒤 맨 위로 돌아오는 '빠른 스캔'(Promise).
    // 화면이 에이전트의 읽기에 따라 실제로 움직인다(이후 강조 단계에서 다시 아래로 내려감).
    var SCAN_JS = [
        '(function(dur){',
        '  return new Promise(function(resolve){',
        '    var winH = window.innerHeight;',
        '    var bH = document.body ? document.body.scrollHeight : 0;',
        '    var docH = Math.max(bH, document.documentElement.scrollHeight);',
        '    var maxScroll = Math.max(0, docH - winH);',
        '    var steps = 10, i = 0;',
        '    function step(){',
        '      var t = steps ? i/steps : 1;',
        '      window.scrollTo({top: Math.round(maxScroll*t), behavior:"smooth"});',
        '      i++;',
        '      if(i<=steps) setTimeout(step, Math.max(110, dur/steps));',
        '      else { window.scrollTo({top:0, behavior:"smooth"}); setTimeout(resolve, 360); }',
        '    }',
        '    step();',
        '  });',
        '})(1800);'
    ].join('\n');

    // 페이지 안에서 '핵심 근거 문장'을 찾아 색으로 강조하고 그 위치로 스크롤하는 주입 스크립트.
    // 인라인 스타일만 사용(CSP 의 style-src 영향 없음). pointer-events 변화 없음 = 보기/읽기 전용 유지.
    var HIGHLIGHT_JS = [
        '(function(){',
        '  if (window.__jvHighlight) return true;',
        '  function norm(s){ return String(s||"").replace(/\\s+/g," ").trim(); }',
        '  function styleEl(el, imp){',
        '    var bg = imp==="high" ? "rgba(255,107,157,0.55)" : imp==="low" ? "rgba(57,197,187,0.16)" : "rgba(57,197,187,0.40)";',
        '    el.style.backgroundColor = bg;',
        '    el.style.borderRadius = "3px";',
        '    el.style.boxShadow = "0 0 0 2px " + bg;',
        '    el.style.transition = "background-color .35s ease, box-shadow .35s ease";',
        '    if(imp==="high") el.style.color = "#1a0410";',
        '  }',
        '  window.__jvHighlight = function(quote, importance){',
        '    var q = String(quote||"").trim(); if(!q) return false;',
        '    var qn = norm(q); if(qn.length < 4) return false;',
        '    try {',
        '      var walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT, null);',
        '      var node;',
        '      while((node = walker.nextNode())){',
        '        var raw = node.nodeValue; if(!raw || !raw.trim()) continue;',
        '        var p = node.parentNode; if(!p) continue;',
        '        var pn = p.nodeName; if(pn==="SCRIPT"||pn==="STYLE"||pn==="MARK") continue;',
        '        var idx = raw.indexOf(q);',
        '        if(idx === -1 && norm(raw).indexOf(qn) === -1) continue;',
        '        var mark = document.createElement("mark"); styleEl(mark, importance);',
        '        if(idx !== -1){',
        '          var before = raw.slice(0, idx), after = raw.slice(idx + q.length);',
        '          mark.textContent = raw.slice(idx, idx + q.length);',
        '          var frag = document.createDocumentFragment();',
        '          if(before) frag.appendChild(document.createTextNode(before));',
        '          frag.appendChild(mark);',
        '          if(after) frag.appendChild(document.createTextNode(after));',
        '          p.replaceChild(frag, node);',
        '        } else { mark.textContent = raw; p.replaceChild(mark, node); }',
        '        mark.scrollIntoView({behavior:"smooth", block:"center"});',
        '        return true;',
        '      }',
        '    } catch(e){}',
        '    try {',
        '      var blocks = document.querySelectorAll("p,li,td,th,h1,h2,h3,h4,h5,h6,blockquote,figcaption,dd,dt");',
        '      for(var i=0;i<blocks.length;i++){',
        '        var el = blocks[i];',
        '        if(norm(el.innerText).indexOf(qn) !== -1){',
        '          styleEl(el, importance);',
        '          el.scrollIntoView({behavior:"smooth", block:"center"});',
        '          return true;',
        '        }',
        '      }',
        '    } catch(e){}',
        '    return false;',
        '  };',
        '  return true;',
        '})();'
    ].join('\n');

    function ensureHL() {
        if (!ws || !ws.wv) return;
        try { ws.wv.executeJavaScript(HIGHLIGHT_JS, false); } catch (e) {}
    }
    // 빠른 스캔(스크롤) 실행. 항상 Promise 반환.
    function scanPage() {
        if (!ws || !ws.wv) return Promise.resolve();
        try {
            var p = ws.wv.executeJavaScript(SCAN_JS, true);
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
        wv.addEventListener('dom-ready', function () { if (ws) ws.ready = true; ensureHL(); });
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

    // 현재 페이지 텍스트 반환(Promise). 읽기 전에 화면을 위→아래로 빠르게 훑어(스캔)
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
                        // RAG(서버측 청킹·임베딩)를 위해 넉넉히 넘긴다. LLM 에 들어가는 양은
                        // 서버(read_web_page)가 query 검색/절단으로 줄이므로 여기선 전문을 보낸다.
                        var s = String(txt || '').slice(0, 60000);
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
                ensureHL();
                addStep('🔍', '문서 빠르게 훑는 중…');   // 화면을 위→아래로 스캔
                scanPage().then(extract);
            }
            tryRead();
        });
    };

    // 핵심 근거 문장들을 화면에서 순차 강조(스크롤+색). items=[{quote, importance}].
    // 한 문장씩 그 위치로 스크롤하며 강조하고, 중요도에 따라 머무는 시간을 달리한다.
    window.agentHighlight = function (items) {
        if (!ws || !ws.wv) return false;
        if (typeof items === 'string') { try { items = JSON.parse(items); } catch (e) { items = []; } }
        if (!Array.isArray(items)) items = [];
        ensureHL();
        addStep('🖍', '핵심 근거 강조 — ' + items.length + '개');
        var i = 0;
        function next() {
            if (!ws || i >= items.length) return;
            var it = items[i++] || {};
            var quote = String(it.quote || it.text || '');
            var imp = String(it.importance || 'medium').toLowerCase();
            if (imp !== 'high' && imp !== 'low') imp = 'medium';
            var dwell = imp === 'high' ? 1500 : imp === 'low' ? 750 : 1050;  // 집중(머무름) — 중요도별
            var js = 'window.__jvHighlight && window.__jvHighlight(' +
                     JSON.stringify(quote) + ',' + JSON.stringify(imp) + ')';
            var pr;
            try { pr = ws.wv.executeJavaScript(js, false); } catch (e) { pr = Promise.resolve(false); }
            Promise.resolve(pr).then(function (ok) {
                if (ws) {       // 활동 패널: 어떤 문장을 어떤 중요도로 골랐는지 기록(추적 가능)
                    var d = document.createElement('div');
                    d.className = 'agent-evidence agent-ev-' + imp;
                    var tag = imp === 'high' ? 'HIGH' : imp === 'low' ? 'LOW' : 'MED';
                    d.textContent = (ok ? '' : '⚠ ') + '[' + tag + '] ' +
                                    quote.slice(0, 180) + (quote.length > 180 ? ' …' : '');
                    ws.log.appendChild(d);
                    scrollLog();
                }
                setTimeout(next, dwell);
            }).catch(function () { setTimeout(next, dwell); });
        }
        next();
        return true;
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
