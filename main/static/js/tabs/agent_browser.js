/**
 * MIVIS — AI 에이전트 워크스페이스 (격리 브라우저 + 활동 패널).
 *
 * 한 탭에 위=격리 프로필 webview(에이전트가 연 페이지), 아래=활동 패널.
 * 에이전트가 페이지를 열고(🌐) 빠르게 훑고(🔍 — 화면 스캔) 핵심 근거 문장을 강조(🖍 —
 * 화면이 각 문장으로 스크롤되며 색으로 표시)한 뒤 응답을 작성(✍ — 실시간)하는 과정이
 * 이 탭 안에서 가시적으로 흐른다. partition 은 AI 전용 — 사용자가 쓰는 MIVIS 브라우저
 * (persist:mivis-browser)의 로그인·쿠키와 늘 분리된다. 기본은 로그인 유지(persist:mivis-agent):
 * 사용자가 이 탭에서 직접 로그인한 사이트를 AI 가 다음에도 쓴다(agent_tools 원칙 3-d).
 * config agent_web.keep_login=false 면 백엔드가 profile:'isolated' 를 보내 예전 격리
 * partition("mivis-agent", 앱을 끄면 사라짐)으로 바꾼다.
 * 조작(클릭·입력·선택·스크롤·키)은 agentBrowserSnapshot/Inspect/Act 로 한다 — 무엇을 해도
 * 되는지(위험 버튼·비밀번호·결제)는 **백엔드(agent_tools)가 판정**하고 여기는 실행만 한다.
 *
 * 백엔드(ws_gui)가 _send/request 로 호출:
 *   openAgentWebPage / navigateAgentWebPage / readAgentWebPage(반환) /
 *   agentBrowserSnapshot · agentBrowserInspect · agentBrowserAct(반환) /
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

    // AI 브라우저 프로필. 백엔드가 페이지를 열 때마다 opts.profile 로 알려 준다('login' | 'isolated').
    // 렌더러가 새로 떠서 아직 못 들은 경우(대화 속 링크를 먼저 누름)를 위해 마지막 값을 기억한다.
    var PROFILE_KEY = 'mivis.agent.profile';
    var profile = 'login';
    try { if (localStorage.getItem(PROFILE_KEY) === 'isolated') profile = 'isolated'; } catch (e) { /* noop */ }
    function partitionOf(p) { return p === 'isolated' ? 'mivis-agent' : 'persist:mivis-agent'; }
    function setProfile(p) {
        if (p !== 'login' && p !== 'isolated') return;
        profile = p;
        try { localStorage.setItem(PROFILE_KEY, p); } catch (e) { /* noop */ }
    }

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
        if (cur && document.getElementById(cur.pid)) {
            if (cur.partition === partitionOf(profile)) return cur;
            // 프로필이 바뀌었다(설정에서 로그인 유지를 껐다 켬). webview 의 partition 은 붙은 뒤엔 못 바꾼다
            // — 탭을 닫고 새로 만든다.
            closeSlot(kind);
        }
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
        addr.spellcheck = false;
        addr.title = '주소를 고쳐 Enter — 로그인할 사이트로 직접 갈 때';
        bar.appendChild(badge);
        bar.appendChild(addr);
        var partition = partitionOf(profile);
        var clearBtn = null;
        if (partition.indexOf('persist:') === 0) {
            badge.textContent += ' · 로그인 유지';
            badge.title = '이 탭에서 로그인한 사이트를 AI 가 기억합니다(사용자의 MIVIS 브라우저와는 별개)';
            clearBtn = document.createElement('button');
            clearBtn.type = 'button';
            clearBtn.className = 'agent-login-clear';
            clearBtn.textContent = '로그인 지우기';
            clearBtn.title = 'AI 브라우저에 저장된 로그인·쿠키를 모두 지웁니다';
            bar.appendChild(clearBtn);
        }

        var wv = document.createElement('webview');
        setTimeout(function () {
            // 에이전트 브라우저도 소리를 낼 수 있다(영상 페이지) — 오디오 패널에 노출.
            if (window.MivisAudio) window.MivisAudio.register(wv, 'web', '에이전트 브라우저');
        }, 0);
        wv.className = 'browser-webview';
        wv.setAttribute('partition', partition);               // AI 전용(로그인 유지면 persist:)
        // 새 탭 링크(target=_blank)·로그인 팝업. 이게 없으면 웹뷰가 **조용히 삼켜** 눌러도 아무 일이 없다.
        // 어디로 열지는 main.js 가 정한다 — 새 탭 링크는 같은 AI 탭, 'OO 로 로그인' 팝업은 같은 프로필의 작은 창.
        wv.setAttribute('allowpopups', '');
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

        var w = { pid: pid, wv: wv, addr: addr, lbl: lbl, log: log, lastEl: last, pane: pane, tab: stab,
                  bar: bar, kind: kind, partition: partition, ready: false, taskActive: false, writeBody: null };
        setSlot(kind, w);

        // 사용자가 직접 주소를 넣어 이동한다 — 로그인할 사이트로 가거나, AI 가 멈춘 곳에서 이어 볼 때.
        addr.addEventListener('keydown', function (ev) {
            if (ev.isComposing || ev.keyCode === 229) return;       // 한글 조합 중 Enter 는 조합 확정이다
            if (ev.key === 'Enter') {
                ev.preventDefault();
                // 브라우저 탭(browser.js toUrl)과 같은 규칙: 주소처럼 생기면 이동, 아니면 검색.
                var t = addr.value.trim();
                if (!t) return;
                var local = /^(localhost|127(\.\d{1,3}){3}|\d{1,3}(\.\d{1,3}){3})(:\d+)?(\/|$)/i.test(t);
                var host = !/\s/.test(t) && /^[^\/\s?#]+\.[a-z]{2,}(:\d+)?([\/?#].*)?$/i.test(t);
                var u = /^https?:\/\//i.test(t) ? t : local ? 'http://' + t : host ? 'https://' + t
                      : 'https://www.google.com/search?q=' + encodeURIComponent(t);
                try { wv.loadURL(u); } catch (e) { try { wv.src = u; } catch (e2) {} }
                addr.blur();
            } else if (ev.key === 'Escape') {
                try { addr.value = wv.getURL(); } catch (e) { /* noop */ }
                addr.blur();
            }
        });
        addr.addEventListener('focus', function () { addr.select(); });
        if (clearBtn) {
            // 두 번 눌러야 지운다(실수 방지). 3초 안에 다시 누르지 않으면 원래대로.
            var armed = 0;
            clearBtn.addEventListener('click', function () {
                var api = window.pywebview && window.pywebview.api;
                if (!api || typeof api.agent_login_clear !== 'function') {
                    clearBtn.textContent = '이 환경에선 못 지웁니다';
                    return;
                }
                if (!armed) {
                    clearBtn.textContent = '정말 지울까요? 한 번 더';
                    clearBtn.classList.add('armed');
                    armed = setTimeout(function () {
                        armed = 0; clearBtn.textContent = '로그인 지우기'; clearBtn.classList.remove('armed');
                    }, 3000);
                    return;
                }
                clearTimeout(armed); armed = 0;
                clearBtn.classList.remove('armed');
                clearBtn.disabled = true;
                clearBtn.textContent = '지우는 중…';
                Promise.resolve(api.agent_login_clear()).then(function (r) {
                    var ok = r && r.ok;
                    clearBtn.textContent = ok ? '지웠습니다' : '실패: ' + ((r && r.error) || '');
                    if (ok) { try { wv.reload(); } catch (e) { /* noop */ } }
                    if (ok && kind !== 'user') addStep('🔑', 'AI 브라우저의 로그인을 모두 지웠습니다');
                }).catch(function () { clearBtn.textContent = '실패'; })
                  .then(function () {
                      setTimeout(function () { clearBtn.disabled = false; clearBtn.textContent = '로그인 지우기'; }, 2500);
                  });
            });
        }

        stab.addEventListener('click', function (ev) {
            if (ev.target === close) return;
            window.activatePane(pid);
        });
        close.addEventListener('click', function (ev) {
            ev.stopPropagation();
            closeSlot(kind);
            window.activatePane('pane-shell');
        });
        wv.addEventListener('dom-ready', function () {
            w.ready = true;
            if (kind !== 'user') ensureHL();     // 강조 스타일은 에이전트 읽기 전용
        });
        wv.addEventListener('did-navigate', function (e) { if (e.url && document.activeElement !== addr) addr.value = e.url; });
        wv.addEventListener('page-title-updated', function (e) { if (e.title) lbl.textContent = e.title; });
        return w;
    }

    function closeSlot(kind) {
        var w = slotOf(kind);
        if (!w) return;
        var wasActive = w.pane && w.pane.classList.contains('active');
        // 오디오 패널에서도 뗀다 — 남기면 떨어진 웹뷰가 유령 줄로 남고 폴링·리스너가 샜다(감사). browser.js 와 같다.
        if (window.MivisAudio && w.wv) { try { window.MivisAudio.unregister(w.wv); } catch (e) { /* noop */ } }
        try { w.tab.remove(); w.pane.remove(); } catch (e) { /* noop */ }
        setSlot(kind, null);
        if (wasActive && window.activatePane) window.activatePane('pane-shell');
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
        if (opts.profile) setProfile(opts.profile);
        var w = slotOf(kind);
        if (w && w.partition !== partitionOf(profile)) { closeSlot(kind); w = null; }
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
    // opts 는 openAgentWebPage 와 같다 — 예약 작업(백그라운드)은 {background:true} 로 탭을 앞으로 꺼내지 않는다.
    window.navigateAgentWebPage = function (url, opts) { return window.openAgentWebPage(url, opts); };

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
            // 이 슬롯을 붙잡고 본다 — 찾는 도중 사용자가 AI 탭을 닫으면 ws 가 null 이 되어 TypeError 로 멈추고
            // 이 Promise 는 끝나지 않았다(감사). 슬롯이 바뀌었으면 null 로 끝낸다.
            var slot = ws;
            function findFirst() {
                if (ws !== slot) { resolve(null); return; }
                tries += 1;
                var loading = true;
                try { loading = slot.wv.isLoading(); } catch (e) { loading = false; }
                if ((!slot.ready || loading) && tries < 30) { setTimeout(findFirst, 300); return; }
                slot.wv.executeJavaScript(YT_FIRST_JS, false).then(function (r) {
                    var o = null; if (r) { try { o = JSON.parse(r); } catch (e) {} }
                    if (o && o.href) {
                        try { slot.wv.loadURL(o.href); } catch (e) {}
                        slot.addr.value = o.href;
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
    // 백엔드(read_web_page)는 15초를 기다린다. 그 안에 **무엇이든** 돌려줘야 한다 — 광고가 많은 뉴스
    // 사이트는 로딩이 끝나지 않고, 훑기 스크롤이 지연 로딩을 더 깨워 추출이 15초를 넘겼다(실측: USA Today
    // 21.6초 → '함수 실행 중 오류: timed out'). 이제 11초가 되면 그때까지 그려진 글자만 빠르게 가져간다.
    var READ_DEADLINE_MS = 11000;
    window.readAgentWebPage = function () {
        return new Promise(function (resolve0) {
            if (!ws || !ws.wv) { resolve0(''); return; }
            var slot = ws, wv = ws.wv, tries = 0, settled = false;   // 읽는 도중 탭을 닫아도 이 슬롯으로 끝낸다
            function resolve(v) { if (!settled) { settled = true; clearTimeout(guard); resolve0(v); } }
            var guard = setTimeout(function () {
                // 마감 — 본문 추출기 대신 화면 글자 그대로(가볍다). 그것도 2초 안에 안 오면 빈손.
                addStep('⏱', '페이지가 무거워 지금까지 그려진 글자만 읽습니다');
                var quick = setTimeout(function () { resolve(''); }, 2000);
                try {
                    wv.executeJavaScript('(document.title||"") + "\\n\\n" + ((document.body && document.body.innerText) || "")', false)
                        .then(function (t) { clearTimeout(quick); resolve(String(t || '').slice(0, 60000)); })
                        .catch(function () { clearTimeout(quick); resolve(''); });
                } catch (e) { clearTimeout(quick); resolve(''); }
            }, READ_DEADLINE_MS);
            addStep('📖', '페이지 읽는 중…');
            function extract() {
                if (settled) return;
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
                if (ws !== slot) { resolve(''); return; }
                try { loading = wv.isLoading(); } catch (e) { loading = false; }
                if ((!slot.ready || loading) && tries < 40) { setTimeout(tryRead, 200); return; }
                ensureHL();
                if (loading) { extract(); return; }     // 8초가 지나도 로딩 중 — 훑기 스크롤은 지연 로딩만 깨운다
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

    // ── 페이지 조작(클릭·입력·선택·스크롤·키) ─────────────────────────────────
    // 백엔드(agent_tools 의 browser_* 도구)가 request 로 부른다. 흐름:
    //   agentBrowserSnapshot → 화면의 조작 가능한 요소에 번호(ref)를 붙여 목록을 준다
    //   agentBrowserInspect  → 누르기 전에 그 요소가 무엇인지(위험 판정은 백엔드가 한다)
    //   agentBrowserAct      → 실제로 누르고/치고/고르고/내린다
    // 클릭·입력은 페이지 JS 로 흉내 내지 않고 **진짜 마우스·키 입력**(sendInputEvent·insertText)
    // 으로 보낸다 — React 같은 사이트는 합성 click()·value 대입을 무시한다.
    // 누르기 직전 그 요소를 잠깐 테두리로 표시해, 사람이 지금 무엇을 누르는지 화면으로 본다.

    // ⚠ 아래 두 함수는 **페이지(웹뷰) 안에서** 돈다 — 바깥 변수를 쓰지 말 것.
    function SNAPSHOT_IN_PAGE() {
        var MAX = 150, vh = innerHeight;
        var SEL = 'a[href],button,input:not([type=hidden]),textarea,select,summary,[onclick],' +
                  '[role=button],[role=link],[role=tab],[role=menuitem],[role=checkbox],[role=radio],' +
                  '[role=option],[role=combobox],[role=searchbox],[role=switch],[contenteditable=""],[contenteditable=true]';
        function shown(el) {
            var r = el.getBoundingClientRect();
            if (r.width < 2 || r.height < 2) return null;
            var cs = getComputedStyle(el);
            if (cs.visibility === 'hidden' || cs.display === 'none' || +cs.opacity === 0) return null;
            return r;
        }
        function label(el) {
            var t = el.getAttribute('aria-label') || el.getAttribute('title') || el.getAttribute('data-tooltip') || '';
            if (!t && el.id) {
                try { var l = document.querySelector('label[for="' + CSS.escape(el.id) + '"]'); if (l) t = l.innerText; } catch (e) {}
            }
            if (!t && el.labels && el.labels[0]) t = el.labels[0].innerText;
            if (!t) t = el.innerText || '';
            if (!t && el.tagName !== 'INPUT') t = el.textContent || '';
            if (!t) t = el.getAttribute('placeholder') || el.getAttribute('alt') || el.getAttribute('name') || '';
            if (!t && el.tagName === 'INPUT' && /^(submit|button|reset)$/i.test(el.type)) t = el.value || '';
            return String(t).replace(/\s+/g, ' ').trim().slice(0, 80);
        }
        document.querySelectorAll('[data-mivis-ref]').forEach(function (e) { e.removeAttribute('data-mivis-ref'); });
        var cand = [];
        document.querySelectorAll(SEL).forEach(function (el) {
            var r = shown(el);
            if (!r) return;
            // 화면 안 → 화면 밖 가까운 순으로 고른다(150개 상한 안에 지금 보이는 것이 먼저 든다).
            var dist = r.bottom < 0 ? 1e6 - r.bottom : (r.top > vh ? r.top - vh : 0);
            cand.push({ el: el, r: r, dist: dist });
        });
        cand.sort(function (a, b) { return a.dist - b.dist || a.r.top - b.r.top || a.r.left - b.r.left; });
        var items = [];
        cand.slice(0, MAX).forEach(function (c, i) {
            var el = c.el, n = i + 1;
            el.setAttribute('data-mivis-ref', String(n));
            var tag = el.tagName.toLowerCase(), type = (el.getAttribute('type') || '').toLowerCase();
            var role = el.getAttribute('role') || '';
            var kind = tag === 'a' ? 'link' : tag === 'select' ? 'select' : tag === 'textarea' ? 'textarea'
                     : tag === 'input' ? 'input:' + (type || 'text') : (role || tag);
            var o = { ref: n, kind: kind, label: label(el), inView: c.dist === 0 };
            if (tag === 'a') o.href = el.href;
            if ((tag === 'input' || tag === 'textarea') && type !== 'password') o.value = String(el.value || '').slice(0, 60);
            if (type === 'checkbox' || type === 'radio') o.checked = !!el.checked;
            if (tag === 'select') {
                o.value = el.options[el.selectedIndex] ? el.options[el.selectedIndex].text.trim() : '';
                o.options = Array.prototype.slice.call(el.options, 0, 20).map(function (op) { return op.text.trim().slice(0, 40); });
            }
            if (el.disabled) o.disabled = true;
            items.push(o);
        });
        return JSON.stringify({ url: location.href, title: document.title, scrollY: Math.round(scrollY),
            pageH: document.documentElement.scrollHeight, vh: vh, total: cand.length, items: items });
    }

    function INSPECT_IN_PAGE(ref, mark) {
        var el = document.querySelector('[data-mivis-ref="' + ref + '"]');
        if (!el) return JSON.stringify({ missing: true });
        var form = el.form || (el.closest && el.closest('form'));
        var tag = el.tagName.toLowerCase(), type = (el.getAttribute('type') || '').toLowerCase();
        var isSubmit = (tag === 'button' && (type === '' || type === 'submit') && !!form) ||
                       (tag === 'input' && (type === 'submit' || type === 'image'));
        el.scrollIntoView({ block: 'center', inline: 'center' });
        var r = el.getBoundingClientRect();
        if (mark) {
            // 누르는 대상을 사람이 볼 수 있게 잠깐 표시한다(페이지 스타일은 건드리지 않고 되돌린다).
            var prev = el.style.outline, prevOff = el.style.outlineOffset;
            el.style.outline = '3px solid #FF7EB6';
            el.style.outlineOffset = '2px';
            setTimeout(function () { el.style.outline = prev; el.style.outlineOffset = prevOff; }, 900);
        }
        var text = (el.getAttribute('aria-label') || el.innerText || el.value || el.getAttribute('title') ||
                    el.getAttribute('data-tooltip') || '').replace(/\s+/g, ' ').trim();
        // 위험어 판정용 — 앞의 것 하나만이 아니라 전부(aria·글자·값·title·alt·이미지 alt). 이미지 버튼의 '구매'는 alt 에만 있다.
        var img = el.querySelector && el.querySelector('img[alt]');
        var words = [el.getAttribute('aria-label'), el.innerText, el.value, el.getAttribute('title'), el.getAttribute('alt'),
                     el.getAttribute('data-tooltip'), img ? img.getAttribute('alt') : ''].filter(Boolean).join(' ')
                     .replace(/\s+/g, ' ').trim().slice(0, 300);
        return JSON.stringify({
            url: location.href, title: document.title,
            tag: tag, type: type, role: el.getAttribute('role') || '',
            text: text.slice(0, 120), words: words, name: el.getAttribute('name') || '', id: el.id || '',
            autocomplete: (el.getAttribute('autocomplete') || '').toLowerCase(),
            // href 는 절대 URL 로 풀린 값이라 href="#" 도 http… 로 보인다 — 원래 속성·onclick 을 따로 보낸다.
            href: el.href || '', hrefAttr: el.getAttribute('href') || '', onclick: !!el.getAttribute('onclick'),
            isSubmit: isSubmit, inForm: !!form,
            formMethod: form ? String(form.getAttribute('method') || 'get').toLowerCase() : '',
            formAction: form ? String(form.action || '') : '',
            editable: tag === 'textarea' || (tag === 'input' && !/^(submit|button|reset|image|checkbox|radio|file)$/.test(type))
                      || el.isContentEditable,
            x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2),
            visible: r.width > 0 && r.height > 0 && r.bottom > 0 && r.top < innerHeight
        });
    }

    function agentWv() { return (ws && ws.wv && document.getElementById(ws.pid)) ? ws.wv : null; }
    function waitIdle(wv, maxMs) {
        // 클릭이 이동을 일으켰으면 끝날 때까지(최대 maxMs) 기다린다. 이동이 없으면 짧게만.
        return new Promise(function (resolve) {
            var t0 = Date.now();
            (function tick() {
                var loading = false;
                try { loading = wv.isLoading(); } catch (e) { loading = false; }
                if (Date.now() - t0 > maxMs || (!loading && Date.now() - t0 > 450)) return resolve();
                setTimeout(tick, 150);
            })();
        });
    }
    function key(wv, code, mods) {
        mods = mods || [];
        wv.sendInputEvent({ type: 'keyDown', keyCode: code, modifiers: mods });
        if (code === 'Enter') wv.sendInputEvent({ type: 'char', keyCode: '\r', modifiers: mods });
        wv.sendInputEvent({ type: 'keyUp', keyCode: code, modifiers: mods });
    }
    function clickAt(wv, x, y) {
        wv.sendInputEvent({ type: 'mouseMove', x: x, y: y });
        wv.sendInputEvent({ type: 'mouseDown', x: x, y: y, button: 'left', clickCount: 1 });
        wv.sendInputEvent({ type: 'mouseUp', x: x, y: y, button: 'left', clickCount: 1 });
    }
    function pageState(wv) {
        return wv.executeJavaScript('JSON.stringify({url: location.href, title: document.title, scrollY: Math.round(scrollY), ' +
                                    'pageH: document.documentElement.scrollHeight, vh: innerHeight})', false)
            .then(function (s) { try { return JSON.parse(s); } catch (e) { return {}; } })
            .catch(function () { return {}; });
    }

    /** 조작 가능한 요소 목록(JSON 문자열). 페이지가 아직 없으면 null. */
    window.agentBrowserSnapshot = function () {
        var wv = agentWv();
        if (!wv) return Promise.resolve(null);
        return waitIdle(wv, 8000).then(function () {
            return wv.executeJavaScript('(' + SNAPSHOT_IN_PAGE.toString() + ')()', false);
        }).then(function (s) {
            var n = 0;
            try { n = JSON.parse(s).items.length; } catch (e) { /* noop */ }
            addStep('🧭', '화면 구조 파악 — 조작할 수 있는 요소 ' + n + '개');
            return s;
        }).catch(function () { return null; });
    };

    // ── 화면을 보고 판단(스크린샷) ─────────────────────────────────────────
    // 지도·차트·캔버스·글자 없는 아이콘 버튼처럼 '구조'로 안 잡히는 화면용. 백엔드가 이미지를 Claude 에게
    // 그대로 보여 주고, Claude 는 이미지 좌표로 browser_click_xy 한다. 좌표 → CSS 좌표 환산은 백엔드가
    // 이 응답의 cssW/w 로 한다. JPEG 변환·축소는 캔버스로(렌더러엔 Node Buffer 가 없다).
    window.agentBrowserScreenshot = function (maxW) {
        var wv = agentWv();
        if (!wv) return Promise.resolve(null);
        maxW = maxW || 1280;
        return waitIdle(wv, 8000).then(function () {
            return Promise.all([wv.capturePage(), pageState(wv),
                wv.executeJavaScript('JSON.stringify({w: innerWidth, h: innerHeight})', false)]);
        }).then(function (r) {
            var vp = JSON.parse(r[2]), st = r[1];
            return new Promise(function (resolve) {
                var im = new Image();
                im.onload = function () {
                    var k = Math.min(1, maxW / im.width);
                    var c = document.createElement('canvas');
                    c.width = Math.round(im.width * k);
                    c.height = Math.round(im.height * k);
                    c.getContext('2d').drawImage(im, 0, 0, c.width, c.height);
                    addStep('📸', '화면 보기 (' + c.width + '×' + c.height + ')');
                    resolve(JSON.stringify({ data: c.toDataURL('image/jpeg', 0.72).split(',')[1], mime: 'image/jpeg',
                        w: c.width, h: c.height, cssW: vp.w, cssH: vp.h, url: st.url, title: st.title }));
                };
                im.onerror = function () { resolve(null); };
                im.src = r[0].toDataURL();
            });
        }).catch(function () { return null; });
    };

    // 위험어 판정용 낱말(INSPECT_IN_PAGE 의 words 와 같다) — 문자열로 페이지 안에서 돈다.
    var WORDS_JS = 'words:[el.getAttribute("aria-label"),el.innerText,el.value,el.getAttribute("title"),el.getAttribute("alt"),' +
        'el.getAttribute("data-tooltip"),(el.querySelector&&el.querySelector("img[alt]"))?el.querySelector("img[alt]").getAttribute("alt"):""]' +
        '.filter(Boolean).join(" ").replace(/\\s+/g," ").trim().slice(0,300),';

    /** CSS 좌표(x,y)에 있는 요소가 무엇인지(JSON) — 좌표 클릭도 같은 위험 판정을 받게 한다.
     *  누를 자리에 잠깐 점을 찍어 사람이 본다. */
    window.agentBrowserInspectAt = function (x, y) {
        var wv = agentWv();
        if (!wv) return Promise.resolve(null);
        return wv.executeJavaScript('(function(x,y){var raw=document.elementFromPoint(x,y);if(!raw)return JSON.stringify({missing:true});' +
            'var el=raw.closest("a,button,input,textarea,select,summary,label,[role=button],[role=link],[role=tab],[role=menuitem],[onclick]")||raw;' +
            'var f=el.form||(el.closest&&el.closest("form"));var tag=el.tagName.toLowerCase(),type=(el.getAttribute("type")||"").toLowerCase();' +
            'var dot=document.createElement("div");dot.style.cssText="position:fixed;z-index:2147483647;pointer-events:none;width:18px;height:18px;margin:-9px 0 0 -9px;border-radius:50%;border:3px solid #FF7EB6;left:"+x+"px;top:"+y+"px";' +
            'document.documentElement.appendChild(dot);setTimeout(function(){dot.remove()},900);' +
            'return JSON.stringify({url:location.href,title:document.title,tag:tag,type:type,role:el.getAttribute("role")||"",' +
            'text:(el.getAttribute("aria-label")||el.innerText||el.value||el.getAttribute("title")||el.getAttribute("data-tooltip")||"").replace(/\\s+/g," ").trim().slice(0,120),' +
            WORDS_JS +
            'name:el.getAttribute("name")||"",id:el.id||"",autocomplete:(el.getAttribute("autocomplete")||"").toLowerCase(),href:el.href||"",' +
            'hrefAttr:el.getAttribute("href")||"",onclick:!!el.getAttribute("onclick"),' +
            'inForm:!!f,formMethod:f?String(f.getAttribute("method")||"get").toLowerCase():"",' +
            'isSubmit:(tag==="button"&&(type===""||type==="submit")&&!!f)||(tag==="input"&&(type==="submit"||type==="image"))});})(' +
            Number(x) + ',' + Number(y) + ')', false).catch(function () { return null; });
    };

    /** 지금 키보드 포커스가 있는 요소(JSON). Enter·Space 로 양식이 제출되는 길을 막으려고 백엔드가 본다. */
    window.agentBrowserFocused = function () {
        var wv = agentWv();
        if (!wv) return Promise.resolve(null);
        return wv.executeJavaScript('(function(){var el=document.activeElement;if(!el||el===document.body)return JSON.stringify({none:true});' +
            'var f=el.form||(el.closest&&el.closest("form"));var tag=el.tagName.toLowerCase(),type=(el.getAttribute("type")||"").toLowerCase();' +
            'return JSON.stringify({url:location.href,title:document.title,tag:tag,type:type,' +
            'text:(el.getAttribute("aria-label")||el.innerText||el.value||el.getAttribute("title")||el.getAttribute("data-tooltip")||"").replace(/\\s+/g," ").trim().slice(0,120),' +
            WORDS_JS +
            'name:el.getAttribute("name")||"",id:el.id||"",autocomplete:(el.getAttribute("autocomplete")||"").toLowerCase(),href:el.href||"",' +
            'hrefAttr:el.getAttribute("href")||"",onclick:!!el.getAttribute("onclick"),' +
            'inForm:!!f,formMethod:f?String(f.getAttribute("method")||"get").toLowerCase():"",' +
            'isSubmit:(tag==="button"&&(type===""||type==="submit")&&!!f)||(tag==="input"&&(type==="submit"||type==="image"))});})()', false)
            .catch(function () { return null; });
    };

    /** ref 요소가 무엇인지(JSON). mark=true 면 화면에 잠깐 표시. */
    window.agentBrowserInspect = function (ref, mark) {
        var wv = agentWv();
        if (!wv) return Promise.resolve(null);
        return wv.executeJavaScript('(' + INSPECT_IN_PAGE.toString() + ')(' + JSON.stringify(String(ref)) + ',' + (mark ? 'true' : 'false') + ')', false)
            .catch(function () { return null; });
    };

    /** 실제 조작. op: click | type | select | clickxy | typefocused | scroll | key | back | forward. 결과 JSON 문자열. */
    window.agentBrowserAct = function (op, ref, text, opts) {
        var wv = agentWv();
        if (!wv) return Promise.resolve(JSON.stringify({ ok: false, error: '에이전트 브라우저가 열려 있지 않습니다' }));
        opts = opts || {};
        var done = function (extra) {
            return waitIdle(wv, 10000).then(function () { return pageState(wv); }).then(function (st) {
                return JSON.stringify(Object.assign({ ok: true }, extra || {}, { page: st }));
            });
        };
        var fail = function (msg) { return JSON.stringify({ ok: false, error: msg }); };
        var inspect = function () {
            return window.agentBrowserInspect(ref, true).then(function (s) {
                var info = null;
                try { info = JSON.parse(s); } catch (e) { /* noop */ }
                if (!info || info.missing) throw new Error('번호 ' + ref + ' 요소가 없습니다 — 화면이 바뀌었을 수 있다. browser_snapshot 을 다시 하라');
                return info;
            });
        };
        var pause = function (ms) { return new Promise(function (z) { setTimeout(z, ms); }); };
        try {
            if (op === 'click') {
                return inspect().then(function (info) {
                    addStep('👆', '클릭: ' + (info.text || info.tag));
                    return pause(250).then(function () { clickAt(wv, info.x, info.y); return done({ clicked: info.text }); });
                }).catch(function (e) { return fail(e.message); });
            }
            if (op === 'type') {
                return inspect().then(function (info) {
                    if (!info.editable) throw new Error('번호 ' + ref + ' 는 입력칸이 아니다(' + info.tag + ')');
                    addStep('⌨', '입력: ' + (info.text || info.name || info.tag) + ' ← "' + String(text).slice(0, 40) + '"');
                    clickAt(wv, info.x, info.y);
                    return pause(150).then(function () {
                        if (opts.clear !== false) key(wv, 'A', ['control']);
                        return pause(60);
                    }).then(function () {
                        wv.insertText(String(text || ''));
                        return pause(120);
                    }).then(function () {
                        if (opts.submit) key(wv, 'Enter');
                        return done({ typed: true, submitted: !!opts.submit });
                    });
                }).catch(function (e) { return fail(e.message); });
            }
            if (op === 'select') {
                return inspect().then(function (info) {
                    addStep('☑', '선택: ' + (info.text || info.name) + ' → ' + text);
                    return wv.executeJavaScript('(function(ref, want){var el=document.querySelector(\'[data-mivis-ref="\'+ref+\'"]\');' +
                        'if(!el||el.tagName!=="SELECT")return "notselect";var w=String(want).trim().toLowerCase();' +
                        'for(var i=0;i<el.options.length;i++){var o=el.options[i];' +
                        'if(o.text.trim().toLowerCase()===w||String(o.value).toLowerCase()===w||o.text.trim().toLowerCase().indexOf(w)>=0){' +
                        'el.selectedIndex=i;el.dispatchEvent(new Event("input",{bubbles:true}));el.dispatchEvent(new Event("change",{bubbles:true}));return o.text.trim();}}' +
                        'return "nooption";})(' + JSON.stringify(String(ref)) + ',' + JSON.stringify(String(text || '')) + ')', false)
                        .then(function (r) {
                            if (r === 'notselect') return fail('번호 ' + ref + ' 는 선택 상자가 아니다');
                            if (r === 'nooption') return fail('"' + text + '" 에 맞는 선택지가 없다');
                            return done({ selected: r });
                        });
                }).catch(function (e) { return fail(e.message); });
            }
            if (op === 'clickxy') {
                // text = "x,y" (CSS 좌표 — 백엔드가 스크린샷 좌표에서 환산해 준다). 판정은 백엔드가 이미 했다.
                var xy = String(text || '').split(',').map(Number);
                if (xy.length !== 2 || !isFinite(xy[0]) || !isFinite(xy[1])) return Promise.resolve(fail('좌표가 이상하다: ' + text));
                addStep('👆', '좌표 클릭: ' + Math.round(xy[0]) + ', ' + Math.round(xy[1]));
                return pause(250).then(function () { clickAt(wv, Math.round(xy[0]), Math.round(xy[1])); return done({ clickedAt: xy }); });
            }
            if (op === 'typefocused') {
                addStep('⌨', '입력(포커스된 곳) ← "' + String(text).slice(0, 40) + '"');
                wv.insertText(String(text || ''));
                return pause(120).then(function () {
                    if (opts.submit) key(wv, 'Enter');
                    return done({ typed: true, submitted: !!opts.submit });
                });
            }
            if (op === 'scroll') {
                var dir = String(text || 'down');
                addStep('📜', '스크롤: ' + dir);
                var js = dir === 'top' ? 'scrollTo(0,0)' : dir === 'bottom' ? 'scrollTo(0,document.documentElement.scrollHeight)'
                       : 'scrollBy(0,' + (dir === 'up' ? '-' : '') + 'Math.round(innerHeight*0.85))';
                return wv.executeJavaScript(js, false).then(function () { return pause(350); }).then(function () { return done({}); })
                    .catch(function () { return fail('스크롤하지 못했다'); });
            }
            if (op === 'key') {
                var map = { enter: 'Enter', escape: 'Escape', esc: 'Escape', tab: 'Tab', backspace: 'Backspace',
                            arrowdown: 'Down', down: 'Down', arrowup: 'Up', up: 'Up', arrowleft: 'Left', arrowright: 'Right',
                            pagedown: 'PageDown', pageup: 'PageUp', home: 'Home', end: 'End', space: 'Space' };
                var code = map[String(text || '').toLowerCase()];
                if (!code) return Promise.resolve(fail('지원하지 않는 키: ' + text));
                addStep('⌨', '키: ' + code);
                key(wv, code);
                return done({ key: code });
            }
            if (op === 'back' || op === 'forward') {
                addStep(op === 'back' ? '◀' : '▶', op === 'back' ? '뒤로' : '앞으로');
                try { if (op === 'back') { if (wv.canGoBack()) wv.goBack(); } else if (wv.canGoForward()) wv.goForward(); } catch (e) {}
                return done({});
            }
        } catch (e) {
            return Promise.resolve(fail(String(e && e.message || e)));
        }
        return Promise.resolve(fail('알 수 없는 동작: ' + op));
    };

    // ── 승인·로그인 카드를 AI 탭 위에도 띄운다 ─────────────────────────────────
    // AI 가 웹에서 일할 때 사용자는 이 탭을 보고 있다. 승인 카드가 대화 탭에만 뜨면 탭을 오가야 하고,
    // 로그인은 아예 이 탭에서 해야 한다. chat.js 의 approvalRequest 가 kind 가 web·login 인 요청을
    // 여기로도 넘기고, 같은 reply 를 쓴다 — 어느 쪽을 눌러도 같은 요청 하나가 끝난다.
    var banners = {};
    window.agentApprovalBanner = function (req, reply) {
        if (!req || !req.id) return false;
        var w = slotOf('agent');
        if (req.kind === 'login' && !(w && document.getElementById(w.pid))) w = ensureWorkspace('about:blank', 'agent');
        if (!w || !document.getElementById(w.pid)) return false;
        var L = req.labels || {};
        var box = document.createElement('div');
        box.className = 'agent-approval' + (req.kind === 'login' ? ' login' : '');
        var msg = document.createElement('div');
        msg.className = 'agent-approval-msg';
        var t = document.createElement('b');
        t.textContent = (req.kind === 'login' ? '🔑 ' : '✋ ') + (req.action || '승인');
        var sm = document.createElement('span');
        sm.textContent = req.summary || '';
        msg.appendChild(t);
        msg.appendChild(sm);
        if (req.preview) {
            var pv = document.createElement('div');
            pv.className = 'agent-approval-preview';
            pv.textContent = String(req.preview).slice(0, 600);
            msg.appendChild(pv);
        }
        var yes = document.createElement('button');
        yes.type = 'button';
        yes.className = 'ap-btn ap-yes';
        yes.textContent = L.yes || '승인';
        var no = document.createElement('button');
        no.type = 'button';
        no.className = 'ap-btn ap-no';
        no.textContent = L.no || '거부';
        box.appendChild(msg);
        box.appendChild(yes);
        box.appendChild(no);
        w.bar.parentNode.insertBefore(box, w.bar.nextSibling);
        yes.addEventListener('click', function () { yes.disabled = no.disabled = true; reply(true); });
        no.addEventListener('click', function () { yes.disabled = no.disabled = true; reply(false); });
        banners[req.id] = box;
        addStep(req.kind === 'login' ? '🔑' : '✋', (req.action || '승인') + ' — ' + (req.summary || ''));
        if (req.kind === 'login') {
            // 로그인은 이 탭에서 사람이 한다 — 앞으로 꺼내고 주소창 대신 페이지에 손이 가게 둔다.
            window.activatePane(w.pid);
        }
        return true;
    };
    window.agentApprovalBannerDone = function (id, status) {
        var box = banners[id];
        if (!box) return;
        delete banners[id];
        try { box.remove(); } catch (e) { /* noop */ }
        if (status) addStep(status === 'approved' ? '✔' : '✖', status === 'approved' ? '승인됨' :
                            status === 'denied' ? '거부됨' : '시간 초과');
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
