/**
 * MIVIS — AI 에이전트 워크스페이스 (격리 브라우저 + 활동 패널).
 *
 * 한 탭에 위=격리 프로필 webview(에이전트가 연 페이지), 아래=활동 패널.
 * 에이전트가 페이지를 열고(🌐) 빠르게 훑고(🔍 — 화면 스캔) 핵심 근거 문장을 강조(🖍 —
 * 화면이 각 문장으로 스크롤되며 색으로 표시)한 뒤 응답을 작성(✍ — 실시간)하는 과정이
 * 이 탭 안에서 가시적으로 흐른다. 격리 partition("mivis-agent", persist 아님)이라
 * 기존 로그인·쿠키와 분리. 보기/읽기 전용(클릭·폼·로그인 기능 없음).
 *
 * 백엔드(ws_gui)가 _send/request 로 호출:
 *   openAgentWebPage / navigateAgentWebPage / readAgentWebPage(반환) /
 *   agentHighlight(근거 강조) + agentReset / agentWrite.
 */
'use strict';

(function () {
    var seq = 0;
    var ws = null;   // 에이전트 슬롯 { pid, wv, addr, lbl, log, ready, taskActive, writeBody }
    // 사용자가 대화 속 링크를 눌러 여는 **별도 슬롯**. 에이전트와 창을 공유하면 안 된다:
    // read_web_page 는 navigate → 1.6초 대기 → readAgentWebPage(최대 15초) 순서라,
    // 그 사이 사용자가 같은 webview 를 다른 곳으로 보내면 **에이전트가 엉뚱한 페이지를
    // 읽고 그걸 근거로 답한다.** 반대 방향도 대칭으로 나쁘다 — 사용자가 읽던 페이지를
    // 다음 턴의 에이전트가 예고 없이 갈아치운다.
    var uws = null;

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

    // 유튜브 검색 결과에서 '첫 영상'의 watch 링크/제목을 찾아내는 주입 스크립트.
    // 클릭이 아니라 링크(href)를 읽어 그 URL 로 이동(재생)하기 위함 — 보기/이동 전용.
    var YT_FIRST_JS = [
        '(function(){',
        '  try {',
        '    var all = document.querySelectorAll("a[href]");',
        '    for (var i=0;i<all.length;i++){',
        '      var a=all[i], href=a.href||"";',
        '      if(href.indexOf("/watch?v=")===-1) continue;',
        '      var t=(a.getAttribute("title")||a.textContent||"").trim();',
        '      if(t.length<2) continue;',          // 썸네일만 있는 빈 링크 건너뜀
        '      return JSON.stringify({href:href, title:t});',
        '    }',
        '  } catch(e){}',
        '  return "";',
        '})()'
    ].join('\n');

    // 페이지에서 '핵심 근거 문장'을 찾아 정확한 범위만 강조하고 그 위치로 스크롤하는 주입 스크립트.
    // 모든 텍스트 노드를 평탄화→정규화(각주 [12]·연속 공백 제거)해 인라인 링크/각주로 노드가
    // 쪼개진 문장도 찾고, CSS Custom Highlight API 로 DOM 변형 없이 정확한 Range 만 강조한다
    // (구식 환경 폴백: surroundContents). 완전 일치가 안 되면 앞 28자 접두 매칭으로 한 번 더 시도.
    // 스타일은 Constructable StyleSheet 로 넣어 페이지 CSP(style-src) 영향을 받지 않는다.
    var HIGHLIGHT_JS = [
        '(function(){',
        '  if (window.__jvHL) return true;',
        '  var styled = false;',
        '  var RULES = "::highlight(jvh){background:rgba(255,107,157,.55);color:#1a0410;}::highlight(jvm){background:rgba(57,197,187,.40);}::highlight(jvl){background:rgba(57,197,187,.18);}";',
        '  function ensureStyle(){',
        '    if (styled) return;',
        '    try { var sh=new CSSStyleSheet(); sh.replaceSync(RULES);',
        '          document.adoptedStyleSheets = document.adoptedStyleSheets.concat(sh); styled=true; }',
        '    catch(e){ try { var st=document.createElement("style"); st.textContent=RULES;',
        '          (document.head||document.documentElement).appendChild(st); styled=true; } catch(e2){} }',
        '  }',
        '  function norm(s){ return String(s||"").replace(/\\[\\d+\\]/g,"").replace(/\\s+/g," ").trim(); }',
        '  function buildFlat(){',
        '    var nodes=[], starts=[], flat="", cum=0;',
        '    var w=document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT, null), n;',
        '    while((n=w.nextNode())){',
        '      var p=n.parentNode; if(!p) continue;',
        '      var pn=p.nodeName; if(pn==="SCRIPT"||pn==="STYLE"||pn==="NOSCRIPT") continue;',
        '      var v=n.nodeValue; if(!v) continue;',
        '      nodes.push(n); starts.push(cum); flat+=v; cum+=v.length;',
        '    }',
        '    return {nodes:nodes, starts:starts, flat:flat};',
        '  }',
        '  function buildNorm(flat){',
        '    var out="", map=[], prevSpace=true, i=0, L=flat.length;',
        '    while(i<L){',
        '      var c=flat.charAt(i);',
        '      if(c==="["){',
        '        var j=i+1, k=0, dig=true;',
        '        while(j<L && flat.charAt(j)!=="]"){ var d=flat.charAt(j); if(d<"0"||d>"9") dig=false; j++; k++; }',
        '        if(dig && k>0 && j<L){ i=j+1; continue; }',
        '      }',
        '      if(c===" "||c==="\\n"||c==="\\t"||c==="\\r"||c==="\\u00a0"){',
        '        if(!prevSpace){ out+=" "; map.push(i); prevSpace=true; }',
        '      } else { out+=c; map.push(i); prevSpace=false; }',
        '      i++;',
        '    }',
        '    if(out.charAt(out.length-1)===" "){ out=out.slice(0,-1); map.pop(); }',
        '    return {norm:out, map:map};',
        '  }',
        '  function locate(rawIdx, nodes, starts){',
        '    var lo=0, hi=starts.length-1, ans=0;',
        '    while(lo<=hi){ var m=(lo+hi)>>1; if(starts[m]<=rawIdx){ans=m;lo=m+1;} else hi=m-1; }',
        '    return {node:nodes[ans], offset: rawIdx-starts[ans]};',
        '  }',
        '  window.__jvClearHL = function(){ try { if(window.CSS&&CSS.highlights) CSS.highlights.clear(); } catch(e){} };',
        '  window.__jvHL = function(quote, importance){',
        '    var qn=norm(quote); if(qn.length<4) return false;',
        '    try {',
        '      var fb=buildFlat(); if(!fb.flat) return false;',
        '      var nb=buildNorm(fb.flat);',
        '      var pos=nb.norm.indexOf(qn), mlen=qn.length;',
        '      if(pos===-1){ var head=qn.slice(0, Math.min(qn.length,28)); pos=nb.norm.indexOf(head); if(pos===-1) return false; mlen=head.length; }',
        '      var rs=nb.map[pos], re=nb.map[Math.min(pos+mlen-1, nb.map.length-1)]+1;',
        '      var a=locate(rs, fb.nodes, fb.starts), b=locate(re-1, fb.nodes, fb.starts);',
        '      var range=document.createRange();',
        '      range.setStart(a.node, Math.min(a.offset, a.node.nodeValue.length));',
        '      range.setEnd(b.node, Math.min(b.offset+1, b.node.nodeValue.length));',
        '      var imp=(importance==="high")?"jvh":(importance==="low")?"jvl":"jvm";',
        '      var ok=false;',
        '      if(window.CSS&&CSS.highlights&&window.Highlight){',
        '        ensureStyle();',
        '        var h=CSS.highlights.get(imp); if(!h){ h=new Highlight(); CSS.highlights.set(imp,h); }',
        '        h.add(range); ok=true;',
        '      }',
        '      if(!ok){ try{ var mk=document.createElement("mark"); mk.style.backgroundColor=(importance==="high")?"rgba(255,107,157,.55)":(importance==="low")?"rgba(57,197,187,.18)":"rgba(57,197,187,.40)"; range.surroundContents(mk); ok=true; }catch(e2){} }',
        '      try{ var rect=range.getBoundingClientRect(); var y=(window.scrollY||window.pageYOffset)+rect.top-window.innerHeight*0.4; window.scrollTo({top:Math.max(0,y), behavior:"smooth"}); }catch(e3){}',
        '      return ok;',
        '    } catch(e){ return false; }',
        '  };',
        '  window.__jvExtractText = function(){',
        '    var title = document.title || "";',
        '    var raw = (document.body && document.body.innerText) || "";',
        '    try {',
        '      var c = document.body.cloneNode(true);',
        '      var sel = "script,style,noscript,nav,header,footer,aside,iframe,form,button,select,[role=navigation],ins,.adsbygoogle,svg";',
        '      var junk = c.querySelectorAll(sel);',
        '      for(var i=0;i<junk.length;i++){ try{ junk[i].remove(); }catch(e){} }',
        '      var t = (c.innerText||"").replace(/\\n{3,}/g,"\\n\\n").trim();',
        '      if(t.length > 200) return title + "\\n\\n" + t;',  // 노이즈 제거 후 충분하면 사용
        '    } catch(e){}',
        '    return title + "\\n\\n" + raw;',                       // 과소추출 방지: 원문 innerText 폴백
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
        // 스킴이 있으면 **http(s) 만** 허용한다. 예전에는 `scheme://…` 이면 무엇이든
        // 그대로 loadURL 로 흘려보냈다 — 이 함수에 닿는 문자열은 LLM 이 쓴 링크와
        // 메인 프로세스가 넘긴 URL 이라, 스킴 검사를 여기서 안 하면 상류 어딘가의
        // 거부 목록 하나에 전부를 걸게 된다(거부 목록은 언젠가 새는 쪽이다).
        if (/^[a-z][a-z0-9+.\-]*:/i.test(u)) {
            return /^https?:\/\//i.test(u) ? u : '';
        }
        return 'https://' + u;                 // 스킴이 없으면 웹 주소로 본다
    }
    function scrollLog() { if (ws && ws.log) ws.log.scrollTop = ws.log.scrollHeight; }
    function addStep(icon, text) {
        if (!ws) return;
        ws.taskActive = true;                 // 브라우저 작업이 시작됨(작성 표시 허용)
        var d = document.createElement('div');
        d.className = 'agent-step';
        d.textContent = icon + '  ' + text;
        ws.log.appendChild(d);
        // 접힌 상태에서도 최근 활동은 머리글에 남긴다(접었다고 깜깜해지면 안 된다).
        if (ws.lastEl) ws.lastEl.textContent = icon + ' ' + text;
        scrollLog();
    }

    function slotOf(kind) { return kind === 'user' ? uws : ws; }
    function setSlot(kind, v) { if (kind === 'user') uws = v; else ws = v; }

    function ensureWorkspace(initialUrl, kind) {
        kind = kind === 'user' ? 'user' : 'agent';
        var cur = slotOf(kind);
        if (cur && document.getElementById(cur.pid)) return cur;
        seq += 1;
        var pid = 'pane-' + kind + '-' + seq;

        var pane = document.createElement('div');
        pane.className = 'pane agent-workspace';
        pane.id = pid;

        // ── 상단: 브라우저 바 + webview ──
        var bar = document.createElement('div');
        bar.className = 'browser-bar';
        var badge = document.createElement('span');
        badge.className = 'agent-badge';
        badge.textContent = kind === 'user' ? 'WEB' : 'AGENT';
        var addr = document.createElement('input');
        addr.className = 'browser-addr';
        addr.type = 'text';
        addr.readOnly = true;
        bar.appendChild(badge);
        bar.appendChild(addr);

        var wv = document.createElement('webview');
        setTimeout(function () {
            // 에이전트 브라우저도 소리를 낼 수 있다(영상 페이지) — 오디오 패널에 노출.
            if (window.MivisAudio) window.MivisAudio.register(wv, 'web', '에이전트 브라우저');
        }, 0);
        wv.className = 'browser-webview';
        wv.setAttribute('partition', 'mivis-agent');           // persist 아님 → 격리
        wv.setAttribute('webpreferences', 'autoplayPolicy=no-user-gesture-required');  // 유튜브 자동재생
        wv.setAttribute('src', initialUrl || 'about:blank');    // 초기 src 로 로드

        // ── 하단: 활동 패널 (접기/펼치기) ──
        // 지도처럼 넓은 페이지를 볼 때 이 패널이 화면을 크게 잡아먹는다. 머리글을
        // 누르면 접히고, 접힌 동안에도 최근 한 줄은 남겨 무슨 일이 있었는지 보이게 한다.
        var act = document.createElement('div');
        act.className = 'agent-activity';

        var head = document.createElement('button');
        head.type = 'button';
        head.className = 'agent-act-head';
        head.setAttribute('aria-expanded', 'true');

        var caret = document.createElement('span');
        caret.className = 'agent-act-caret';
        caret.textContent = '▾';
        var title = document.createElement('span');
        title.textContent = 'AGENT ACTIVITY';
        var last = document.createElement('span');       // 접혔을 때 보이는 최근 한 줄
        last.className = 'agent-act-last';
        head.appendChild(caret);
        head.appendChild(title);
        head.appendChild(last);

        var log = document.createElement('div');
        log.className = 'agent-act-log';

        head.addEventListener('click', function () {
            var folded = act.classList.toggle('folded');
            head.setAttribute('aria-expanded', folded ? 'false' : 'true');
            caret.textContent = folded ? '▸' : '▾';
            if (!folded) scrollLog();
        });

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
        lbl.textContent = kind === 'user' ? '웹' : 'AI Agent';
        var close = document.createElement('span');
        close.className = 'tab-close';
        close.textContent = '×';
        stab.appendChild(lbl);
        stab.appendChild(close);
        document.getElementById('shell-tabs').appendChild(stab);

        var w = { pid: pid, wv: wv, addr: addr, lbl: lbl, log: log, lastEl: last,
                  kind: kind, ready: false, taskActive: false, writeBody: null };
        setSlot(kind, w);

        stab.addEventListener('click', function (ev) {
            if (ev.target === close) return;
            window.activatePane(pid);
        });
        close.addEventListener('click', function (ev) {
            ev.stopPropagation();
            try { stab.remove(); pane.remove(); } catch (e) {}
            setSlot(kind, null);
            window.activatePane('pane-shell');
        });
        wv.addEventListener('dom-ready', function () {
            w.ready = true;
            if (kind !== 'user') ensureHL();     // 강조 스타일은 에이전트 읽기 전용
        });
        wv.addEventListener('did-navigate', function (e) { if (e.url) addr.value = e.url; });
        wv.addEventListener('page-title-updated', function (e) { if (e.title) lbl.textContent = e.title; });
        return w;
    }

    // ── 백엔드가 호출하는 함수들 ──
    /* url 을 연다.
     *   opts.user        — 사용자가 대화 속 링크를 눌렀다. **에이전트와 다른 탭**을 쓴다.
     *   opts.background  — 탭으로 전환하지 않고 뒤에서 연다(읽던 자리를 지킨다).
     * 인자 없이 부르던 기존 호출부(백엔드 도구)는 그대로 에이전트 슬롯을 쓴다.
     */
    window.openAgentWebPage = function (url, opts) {
        opts = opts || {};
        var kind = opts.user ? 'user' : 'agent';
        var u = normalize(url);
        if (!u) return false;
        var w = slotOf(kind);
        if (w && document.getElementById(w.pid)) {
            // 이미 그 페이지면 다시 로드하지 않는다 — 읽던 스크롤 위치를 잃는다.
            if (w.addr.value !== u) {
                try { w.wv.loadURL(u); } catch (e) { try { w.wv.src = u; } catch (e2) {} }
            }
        } else {
            w = ensureWorkspace(u, kind);
        }
        if (!w) return false;
        w.addr.value = u;
        if (!opts.background) window.activatePane(w.pid);
        if (kind !== 'user') addStep('🌐', '페이지 열기: ' + u);
        return true;
    };
    window.navigateAgentWebPage = function (url) { return window.openAgentWebPage(url); };

    function _ytDirect(q) {   // 이미 유튜브 URL/ID 면 그대로 재생
        var s = String(q || '').trim();
        if (/youtube\.com\/watch\?v=|youtu\.be\//i.test(s)) {
            return /^https?:\/\//i.test(s) ? s : 'https://' + s.replace(/^\/+/, '');
        }
        return null;
    }

    // 유튜브에서 query 로 검색 → 첫 영상의 watch URL 로 이동(재생). {url,title} 반환(Promise).
    // 검색=결과 URL 이동, 재생=watch URL 이동. 클릭/폼/로그인 없음(보기·이동 전용).
    window.playYoutube = function (query) {
        return new Promise(function (resolve) {
            var q = String(query || '').trim();
            if (!q) { resolve(null); return; }
            var direct = _ytDirect(q);
            var initial = direct || ('https://www.youtube.com/results?search_query=' + encodeURIComponent(q));
            if (ws && document.getElementById(ws.pid)) {
                try { ws.wv.loadURL(initial); } catch (e) { try { ws.wv.src = initial; } catch (e2) {} }
            } else {
                ensureWorkspace(initial);
            }
            if (!ws) { resolve(null); return; }
            ws.addr.value = initial;
            window.activatePane(ws.pid);
            if (direct) {
                addStep('▶', '유튜브 재생: ' + direct);
                resolve({ url: direct, title: q });
                return;
            }
            addStep('🔎', '유튜브 검색: ' + q);
            var tries = 0;
            function findFirst() {
                tries += 1;
                var loading = true;
                try { loading = ws.wv.isLoading(); } catch (e) { loading = false; }
                if ((!ws.ready || loading) && tries < 30) { setTimeout(findFirst, 300); return; }
                ws.wv.executeJavaScript(YT_FIRST_JS, false).then(function (r) {
                    var o = null; if (r) { try { o = JSON.parse(r); } catch (e) {} }
                    if (o && o.href) {
                        try { ws.wv.loadURL(o.href); } catch (e) {}
                        ws.addr.value = o.href;
                        addStep('▶', '재생: ' + (o.title || o.href));
                        resolve({ url: o.href, title: o.title || '' });
                        return;
                    }
                    if (tries < 30) { setTimeout(findFirst, 300); return; }
                    addStep('⚠', '검색 결과에서 영상을 특정하지 못함(결과 페이지를 표시함).');
                    resolve({ url: initial, title: null });
                }).catch(function () {
                    if (tries < 30) { setTimeout(findFirst, 300); return; }
                    resolve({ url: initial, title: null });
                });
            }
            setTimeout(findFirst, 600);
        });
    };

    /**
     * 현재 페이지의 **링크 목록**을 반환(Promise). [{title, url}]
     *
     * readAgentWebPage 는 화면의 *텍스트만* 준다 — href 가 통째로 사라진다. 그래서
     * 에이전트는 검색 결과를 읽고도 **어디로 들어가야 할지 몰랐다**: 실측에서
     * 검색은 했는데 개별 논문 페이지로 못 들어가고 제목·링크 없는 답만 나왔다.
     * 링크는 구조 정보이므로 DOM 에서 꺼낸다.
     *
     * 서버측 HTTP 로 긁지 않는 이유: 검색엔진이 브라우저 아닌 클라이언트를 막는다
     * (실측 202 챌린지). **브라우저는 멀쩡히 뜬다** — 그 브라우저에게 물어보는 게 맞다.
     */
    window.readAgentWebLinks = function () {
        return new Promise(function (resolve) {
            if (!ws || !ws.wv) { resolve('[]'); return; }
            addStep('🔗', '링크 수집 중…');
            ws.wv.executeJavaScript(
                '(function(){' +
                '  var out=[], seen={};' +
                '  var as=document.querySelectorAll("a[href]");' +
                '  for(var i=0;i<as.length;i++){' +
                '    var a=as[i], h=a.href||"", t=(a.innerText||a.textContent||"").trim();' +
                '    if(!/^https?:/i.test(h)) continue;' +          // 내부 앵커·js: 제외
                '    if(t.length<4) continue;' +                     // 아이콘 링크 제외
                '    if(seen[h]) continue; seen[h]=1;' +
                '    out.push({title:t.slice(0,160), url:h});' +
                '    if(out.length>=60) break;' +
                '  }' +
                '  return JSON.stringify(out);' +
                '})()', false
            ).then(function (js) {
                var n = 0;
                try { n = JSON.parse(js || '[]').length; } catch (e) { n = 0; }
                addStep('🔗', '링크 ' + n + '개 수집');
                resolve(String(js || '[]'));
            }).catch(function () { resolve('[]'); });
        });
    };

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
                        // 본문만 추출(메뉴·각주·동영상 임베드·광고·관련 링크 제거). 미주입 시 폴백.
                        '(window.__jvExtractText ? window.__jvExtractText() : ' +
                        '((document.title||"") + "\\n\\n" + ((document.body && document.body.innerText) || "")))',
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
        try { ws.wv.executeJavaScript('window.__jvClearHL && window.__jvClearHL()', false); } catch (e) {}
        addStep('🖍', '핵심 근거 강조 — ' + items.length + '개');
        var i = 0;
        function next() {
            if (!ws || i >= items.length) return;
            var it = items[i++] || {};
            var quote = String(it.quote || it.text || '');
            var imp = String(it.importance || 'medium').toLowerCase();
            if (imp !== 'high' && imp !== 'low') imp = 'medium';
            var dwell = imp === 'high' ? 1500 : imp === 'low' ? 750 : 1050;  // 집중(머무름) — 중요도별
            var js = 'window.__jvHL && window.__jvHL(' +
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
