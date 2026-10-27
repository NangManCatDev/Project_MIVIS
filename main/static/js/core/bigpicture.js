/**
 * MIVIS — 빅픽처 모드. 상단바의 TV 단추로 켜고, '데스크톱 모드' 단추로 끈다.
 *
 * 새 화면을 따로 만들지 않는다 — body.bp 를 붙여 **지금 화면의 보이는 방식만** 바꾼다
 * (bigpicture.css). 그래서 탭·pane·대화·웹뷰·AI 탭은 그대로 돌고, 켜고 꺼도 아무것도 잃지 않는다.
 *   · 탭: 진짜 #shell-tabs 를 큰 알약으로 보인다. 누르면 그 탭이 창 전체를 쓴다.
 *   · 홈: 무대 자리를 덮는 판(#bp-home). 열린 것·최근 대화·앱·오늘·예약된 일·상태를 가로 줄로.
 *         값은 전부 실제 브리지에서 읽는다(weather · calendar_today · tasks_list · schedule_list ·
 *         service_check · list_conversations). 못 읽으면 사유를 쓴다 — 지어내지 않는다.
 *   · ☰ 메뉴(왼쪽) · 빠른 메뉴(오른쪽: 음악·소리·화면) · 열린 창(큰 카드로 모아 보기).
 * 마우스로 쓰는 판이라 단축키는 두지 않는다. 덮개는 바깥을 누르면 닫힌다.
 *
 * ⚠ 홈이 떠 있어도 아래 무대를 숨기지 않는다(덮을 뿐). visibility:hidden 은 웹뷰 입력을 버려
 *   AI 탭 작업이 멈춘다(hidden-webview-input-opacity).
 */
'use strict';

(function () {
    var LS_KEY = 'mivis.ui.bigpicture';
    var STALE_MS = 60 * 1000;            // 홈을 다시 열 때 이보다 오래된 값만 다시 읽는다
    var SVC_STALE_MS = 10 * 60 * 1000;   // 상태 점검은 무겁다(최대 수십 초) — 드물게

    var on = false;
    var D = { wx: null, cal: null, tasks: null, sched: null, svc: null, svcBusy: false };
    var at = { wx: 0, cal: 0, tasks: 0, sched: 0, svc: 0 };

    function $(id) { return document.getElementById(id); }
    function api() { return (window.pywebview && window.pywebview.api) || null; }
    function has(a, m) { return !!a && typeof a[m] === 'function'; }
    function lsGet(k) { try { return localStorage.getItem(k); } catch (e) { return null; } }
    function lsSet(k, v) { try { localStorage.setItem(k, v); } catch (e) { /* noop */ } }
    function el(tag, cls, text) {
        var e = document.createElement(tag);
        if (cls) e.className = cls;
        if (text != null) e.textContent = text;
        return e;
    }
    function p2(n) { return String(n).padStart(2, '0'); }

    // ── 아이콘(신뢰된 정적 SVG) ───────────────────────────────────────────
    function svg(d, sw) {
        return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="' + (sw || 1.8) +
               '" stroke-linecap="round" stroke-linejoin="round">' + d + '</svg>';
    }
    var IC = {
        menu: svg('<path d="M4 6h16M4 12h16M4 18h16"/>', 2),
        logo: svg('<path d="M12 3l7 5v8l-7 5-7-5V8z"/><path d="M12 3v18"/>', 1.7),
        home: svg('<path d="M3 11 12 4l9 7"/><path d="M5 10v10h14V10"/><path d="M10 20v-5h4v5"/>'),
        wins: svg('<rect x="3" y="3" width="8" height="8" rx="1.5"/><rect x="13" y="3" width="8" height="8" rx="1.5"/><rect x="3" y="13" width="8" height="8" rx="1.5"/><rect x="13" y="13" width="8" height="8" rx="1.5"/>'),
        vol: svg('<path d="M11 5 6 9H2v6h4l5 4z"/><path d="M15.5 8.5a5 5 0 0 1 0 7"/>', 2),
        mute: svg('<path d="M11 5 6 9H2v6h4l5 4z"/><path d="m22 9-6 6M16 9l6 6"/>', 2),
        desk: svg('<rect x="2.5" y="4" width="19" height="13" rx="2"/><path d="M8 21h8M12 17v4"/>'),
        chat: svg('<path d="M21 12a8 8 0 0 1-8 8H7l-4 3v-5.6A8 8 0 0 1 13 4a8 8 0 0 1 8 8Z"/>'),
        mic: svg('<rect x="9" y="2" width="6" height="12" rx="3"/><path d="M5 10a7 7 0 0 0 14 0M12 17v5"/>', 2),
        sun: svg('<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>'),
        plus: svg('<path d="M12 5v14M5 12h14"/>', 2),
        hist: svg('<path d="M3 12a9 9 0 1 0 2.6-6.4"/><path d="M3 4.5V10h5.5"/><path d="M12 8v4.5l3 1.8"/>'),
        gear: svg('<circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3M4.9 4.9 7 7M17 17l2.1 2.1M19.1 4.9 17 7M7 17l-2.1 2.1"/>'),
        power: svg('<path d="M12 3v9"/><path d="M6.3 6.3a8 8 0 1 0 11.4 0"/>'),
        dash: svg('<rect x="3" y="3" width="7" height="9" rx="1.5"/><rect x="14" y="3" width="7" height="5" rx="1.5"/><rect x="14" y="12" width="7" height="9" rx="1.5"/><rect x="3" y="16" width="7" height="5" rx="1.5"/>'),
        close: svg('<path d="M18 6 6 18M6 6l12 12"/>', 2),
        left: svg('<path d="m15 18-6-6 6-6"/>', 2),
        right: svg('<path d="m9 18 6-6-6-6"/>', 2),
        prev: svg('<path d="M19 20 9 12l10-8z"/><path d="M5 19V5"/>', 2),
        next: svg('<path d="m5 4 10 8-10 8z"/><path d="M19 5v14"/>', 2),
        play: svg('<path d="m6 3 14 9-14 9z"/>', 2),
        pause: svg('<path d="M7 4h3v16H7zM14 4h3v16h-3z"/>', 2),
        note: svg('<path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/>'),
        cal: svg('<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M16 3v4M8 3v4M3 11h18"/>'),
        bat: svg('<rect x="2" y="7" width="17" height="10" rx="2"/><path d="M22 11v2"/>', 2)
    };

    // ── 탭 종류 → 이름·색. ui_remote.js kindOf 와 같은 표 ─────────────────
    var KINDS = [['pane-settings', '설정', 'butter'], ['pane-bdi', 'BDI', 'lav'], ['pane-char-create', '캐릭터', 'rose'],
                 ['pane-browser', '브라우저', 'sky'], ['pane-term', '터미널', 'mint'], ['pane-media', '미디어', 'coral'],
                 ['pane-agent', 'AI 작업', 'mint'], ['pane-user', '웹', 'sky'], ['pane-health', 'Health', 'rose'],
                 ['pane-pdfs', 'PDF', 'peach'], ['pane-call', '통화', 'sky'], ['pane-files', '파일', 'butter']];
    function kindOf(pid) {
        if (pid === 'pane-shell' || pid.indexOf('pane-chat-') === 0) return { name: '대화', tone: 'lav' };
        for (var i = 0; i < KINDS.length; i++) {
            if (pid.indexOf(KINDS[i][0]) === 0) return { name: KINDS[i][1], tone: KINDS[i][2] };
        }
        return { name: '창', tone: 'lav' };
    }

    function tabs() {
        var out = [];
        Array.prototype.forEach.call(document.querySelectorAll('#shell-tabs .shell-tab'), function (t) {
            var pid = t.dataset.pane || '';
            if (!pid || !$(pid)) return;
            var lbl = t.querySelector('.tab-label');
            out.push({
                el: t, pane: pid, k: kindOf(pid),
                label: String((lbl ? lbl.textContent : t.textContent) || '').replace(/[×\s]+$/, '').trim() || '창',
                icon: t.querySelector('.tab-type svg'),
                active: t.classList.contains('active'),
                busy: t.classList.contains('busy'), unread: t.classList.contains('unread'),
                close: t.querySelector('.tab-close')
            });
        });
        return out;
    }
    // 빅픽처의 길(메뉴·홈·창 전환)은 메인 대화 화면 기준이다. 켠 뒤에 AI 가 학습 모드로 바꿔 놓으면(ui_remote)
    // 모드 단추가 숨어 있어서 '메인 대화'·'설정'이 모두 EDU iframe 만 보였다(감사) — 길을 고를 때 학습 모드를 접는다.
    function leaveEdu() {
        if (window._mivisMode === 'edu' && typeof window.setMode === 'function') window.setMode('main');
    }
    function go(pid) {
        closeAll();
        leaveEdu();
        if (typeof window.activatePane === 'function') window.activatePane(pid);
        hideHome();
    }
    function goChat(focus) {
        go('pane-shell');
        if (focus) setTimeout(function () { var i = $('chat-input'); if (i) i.focus(); }, 60);
    }

    // ════════════════════ 켜기 / 끄기 ════════════════════
    function relayout() {
        // 그리드가 바뀌면 Live2D 캔버스·지도·그래프가 크기를 다시 잰다(각자 resize 를 듣는다).
        requestAnimationFrame(function () { window.dispatchEvent(new Event('resize')); });
        setTimeout(function () { window.dispatchEvent(new Event('resize')); }, 400);
    }
    function set(v) {
        v = !!v;
        if (v === on) { if (v) showHome(); return; }
        on = v;
        lsSet(LS_KEY, on ? '1' : '0');
        if (on) {
            // 빅픽처는 메인 대화 화면 기준이다. 학습 모드·집중 모드는 같은 자리를 다른 식으로 접는다.
            if (window._mivisMode === 'edu' && typeof window.setMode === 'function') window.setMode('main');
            if (window.MivisFocus && window.MivisFocus.isOn && window.MivisFocus.isOn()) window.MivisFocus.set(false);
            document.body.classList.add('bp');
            showHome();
            tick();
            if (window.MivisDevice) window.MivisDevice.refresh();   // 배터리 표시(있는 기기만)
        } else {
            closeAll();
            document.body.classList.remove('bp', 'bp-home');
        }
        relayout();
    }

    // ════════════════════ 상단바 ════════════════════
    function btn(cls, html, title, fn) {
        var b = el('button', cls);
        b.type = 'button';
        b.innerHTML = html;        // 정적 SVG + 고정 문구
        if (title) { b.title = title; b.setAttribute('aria-label', title); }
        b.addEventListener('click', fn);
        return b;
    }
    function buildBar() {
        var bar = document.querySelector('.app > .bar');
        var tabsEl = $('shell-tabs');
        if (!bar || !tabsEl) return;
        var brand = el('div', 'bp-brand bp-only');
        brand.innerHTML = IC.logo + '<span>MIVIS</span>';
        bar.insertBefore(brand, bar.firstChild);
        bar.insertBefore(btn('bp-ib bp-only', IC.menu, '메인 메뉴', function () { openDrawer('bp-menu'); }), brand);

        var home = btn('bp-pill bp-only', IC.home + '<span>홈</span>', '홈', showHome);
        home.id = 'bp-home-pill';
        bar.insertBefore(home, tabsEl);

        var more = bar.querySelector('.tabmore-wrap') || tabsEl;
        var wins = btn('bp-wins bp-only', IC.wins + '<span>열린 창 <b id="bp-wins-n">1</b></span>', '열린 창 모아 보기', openSwitcher);
        more.parentNode.insertBefore(wins, more.nextSibling);

        var bell = bar.querySelector('.bellw');
        var quick = btn('bp-quick bp-only',
            '<span class="i bat" id="bp-bat" hidden>' + IC.bat + '<span id="bp-bat-v"></span></span>' +
            '<span class="i" id="bp-vol-ico">' + IC.vol + '<span id="bp-vol">—</span></span><span class="clk" id="bp-clock">--:--</span>',
            '빠른 메뉴 — 음악 · 소리 · 화면', function () { renderQam(); openDrawer('bp-qam'); });
        if (bell) bell.parentNode.insertBefore(quick, bell.nextSibling);
        else bar.appendChild(quick);

        bar.appendChild(btn('bp-desk bp-only', IC.desk + '<span>데스크톱 모드</span>', '데스크톱 모드로 돌아가기',
                            function () { set(false); }));

        // 탭을 누르면 그 창으로 — 이미 활성인 탭이라 activatePane 이 안 불려도 홈은 걷는다.
        tabsEl.addEventListener('click', function (e) {
            if (!on) return;
            var t = e.target.closest && e.target.closest('.shell-tab');
            if (t && !(e.target.closest && e.target.closest('.tab-close'))) hideHome();
        }, true);
    }

    function syncBar() {
        var list = tabs();
        var n = $('bp-wins-n');
        if (n) n.textContent = String(list.length);
        var pill = $('bp-home-pill');
        if (pill) pill.classList.toggle('on', document.body.classList.contains('bp-home'));
    }

    function tick() {
        if (!on) return;
        var d = new Date(), c = $('bp-clock');
        if (c) c.textContent = p2(d.getHours()) + ':' + p2(d.getMinutes());
        var A = window.MivisAudio, v = $('bp-vol'), ico = $('bp-vol-ico');
        if (v && A && A.master) {
            var pct = Math.round(A.master() * 100), muted = pct === 0;
            v.textContent = String(pct);
            if (ico && ico.firstChild && ico.dataset.muted !== String(muted)) {
                ico.dataset.muted = String(muted);
                ico.firstChild.outerHTML = muted ? IC.mute : IC.vol;
            }
        }
    }

    // ════════════════════ 덮개 ════════════════════
    function closeAll() { document.body.classList.remove('bp-menu', 'bp-qam', 'bp-sw'); }
    function openDrawer(id) {
        closeAll();
        if (id === 'bp-menu') renderMenu();
        document.body.classList.add(id);
    }

    function renderMenu() {
        var box = $('bp-menu');
        if (!box) return;
        box.textContent = '';
        var hd = el('div', 'bp-dh');
        hd.appendChild(el('span', null, 'MIVIS'));
        hd.appendChild(btn('bp-ib', IC.close, '닫기', closeAll));
        box.appendChild(hd);
        var homeOn = document.body.classList.contains('bp-home');
        var act = tabs().filter(function (t) { return t.active; })[0];
        function item(ic, label, fn, cls) {
            var b = btn('bp-mi' + (cls ? ' ' + cls : ''), ic + '<span></span>', '', function () { closeAll(); leaveEdu(); fn(); });
            b.lastChild.textContent = label;
            box.appendChild(b);
        }
        item(IC.home, '홈', showHome, homeOn ? 'on' : '');
        item(IC.chat, '메인 대화', function () { goChat(true); }, !homeOn && act && act.pane === 'pane-shell' ? 'on' : '');
        item(IC.plus, '새 대화', function () { var b = $('btn-new-chat'); if (b) b.click(); hideHome(); });
        item(IC.wins, '열린 창', openSwitcher);
        item(IC.hist, '대화 기록', function () { if (typeof window.openHistory === 'function') window.openHistory(); });
        item(IC.gear, '설정', function () { if (typeof window.handleSettings === 'function') window.handleSettings(); hideHome(); });
        box.appendChild(el('div', 'bp-sep'));
        if (document.body.classList.contains('single-on') && typeof window.handleToggleView === 'function') {
            item(IC.dash, '대시보드 보기', function () { window.handleToggleView(); });
        }
        item(IC.desk, '데스크톱 모드로', function () { set(false); });
        item(IC.power, 'MIVIS 종료', function () { if (typeof window.handleExit === 'function') window.handleExit(); }, 'danger');
    }

    // ── 빠른 메뉴: 음악 · 소리 · 화면 ──
    var qamBuilt = false;
    function renderQam() {
        var box = $('bp-qam');
        if (!box) return;
        if (!qamBuilt) {
            qamBuilt = true;
            box.textContent = '';
            var hd = el('div', 'bp-dh');
            hd.appendChild(el('span', null, '빠른 메뉴'));
            hd.appendChild(btn('bp-ib', IC.close, '닫기', closeAll));
            box.appendChild(hd);

            box.appendChild(el('div', 'bp-cap', '음악'));
            var np = el('div', 'bp-nowp');
            np.innerHTML = '<div class="row"><div class="art" id="bp-np-art"></div><div class="meta">' +
                           '<div class="tt" id="bp-np-t"></div><div class="ar" id="bp-np-a"></div></div></div>';
            var ctl = el('div', 'bp-ctl');
            ctl.appendChild(btn('', IC.prev, '이전 곡', function () { music('prev'); }));
            var pp = btn('', IC.play, '재생 / 일시정지', function () { music('toggle'); });
            pp.id = 'bp-np-pp';
            ctl.appendChild(pp);
            ctl.appendChild(btn('', IC.next, '다음 곡', function () { music('next'); }));
            np.appendChild(ctl);
            box.appendChild(np);
            box.appendChild(btn('bp-tg', '<span>YT Music 열기<small>플레이어를 창으로 보기</small></span>' + IC.note, '',
                                function () { closeAll(); if (window.launchApp) window.launchApp('ytmusic'); hideHome(); }));

            // 웹·음악 음량(MIVIS 안의 웹 소리 전부) — 기기의 시스템 음량은 아래 기기 패널에 따로 있다.
            var sl = el('div', 'bp-sl');
            sl.innerHTML = '<div class="lb"><span>웹·음악 음량</span><span id="bp-sl-v">—</span></div>' +
                           '<input type="range" id="bp-sl" min="0" max="100" step="1" aria-label="웹·음악 음량">';
            box.appendChild(sl);
            var r = sl.querySelector('input');
            r.addEventListener('input', function () { setVol(r.value, false); });
            r.addEventListener('change', function () { setVol(r.value, true); });

            box.appendChild(el('div', 'bp-cap', '화면'));
            var bc = btn('bp-tg', '<span>방송 모드<small>IP · 위치 같은 민감한 값을 가린다</small></span><i class="bp-knob"></i>', '',
                         function () { if (typeof window.handleBroadcast === 'function') window.handleBroadcast(); syncQam(); });
            bc.id = 'bp-broadcast';
            box.appendChild(bc);

            // 기기 — 배터리·밝기·시스템 음량·Wi-Fi·블루투스·전원(device_panel.js). 덱엔 OS 설정이 없어 여기서 바꾼다.
            // 전원이 끝에 오도록 맨 아래에 둔다.
            var dv = el('div');
            dv.id = 'bp-device';
            box.appendChild(dv);

            if (window.MivisYTM && window.MivisYTM.onUpdate) window.MivisYTM.onUpdate(function () { syncQam(); });
        }
        syncQam();
        if (window.MivisDevice) window.MivisDevice.mount($('bp-device'));     // 열 때마다 상태를 새로(4초 안이면 그대로)
    }
    function setVol(v, final) {
        if (!window.MivisAudio || !window.MivisAudio.setMaster) return;
        window.MivisAudio.setMaster(Number(v) / 100, final);
        var t = $('bp-sl-v');
        if (t) t.textContent = v + '%';
        tick();
    }
    function music(act) {
        var y = window.MivisYTM;
        if (!y) return;
        if (!y.isUp()) {
            // 아직 안 떴으면 띄우고 조금 뒤에 재생(ui_remote 와 같은 순서)
            if (act !== 'toggle' || !y.ensure) return;
            Promise.resolve(y.ensure()).then(function () { setTimeout(function () { y.play(); }, 1500); });
            return;
        }
        var fn = { prev: y.prev, next: y.next, toggle: y.toggle }[act];
        if (fn) fn();
    }
    function syncQam() {
        var y = window.MivisYTM, s = (y && y.state && y.state()) || {};
        var t = $('bp-np-t'), a = $('bp-np-a'), art = $('bp-np-art'), pp = $('bp-np-pp');
        if (t) t.textContent = s.title || (y && y.isUp() ? '재생 중인 곡 없음' : '음악 플레이어 꺼짐');
        if (a) a.textContent = s.artist || (y && y.isUp() ? 'YouTube Music' : '재생을 누르면 켭니다');
        if (art) art.style.backgroundImage = (s.art && /^https:\/\//.test(s.art)) ? 'url("' + s.art.replace(/["\\]/g, '') + '")' : '';
        if (pp) pp.innerHTML = (s.ok && !s.paused) ? IC.pause : IC.play;
        var A = window.MivisAudio, r = $('bp-sl'), v = $('bp-sl-v');
        if (A && A.master && r && document.activeElement !== r) {
            r.value = String(Math.round(A.master() * 100));
            if (v) v.textContent = r.value + '%';
        }
        var bc = $('bp-broadcast');
        if (bc) bc.setAttribute('aria-pressed', String(document.body.classList.contains('broadcast')));
    }

    // ── 열린 창 ──
    function openSwitcher() {
        closeAll();
        renderSwitcher();
        document.body.classList.add('bp-sw');
    }
    function renderSwitcher() {
        var track = $('bp-swtrack');
        if (!track) return;
        track.textContent = '';
        var homeOn = document.body.classList.contains('bp-home');
        tabs().forEach(function (t) {
            // 카드 안에 × 단추가 들어가므로 카드 자체는 button 이 아니다(단추 안 단추 금지).
            var c = el('div', 'bp-t bp-swc' + (t.active && !homeOn ? ' cur' : ''));
            c.setAttribute('role', 'button');
            c.tabIndex = 0;
            c.style.setProperty('--c', 'var(--' + t.k.tone + ')');
            var ico = el('div', 'ico');
            if (t.icon) ico.appendChild(t.icon.cloneNode(true));
            c.appendChild(ico);
            c.appendChild(el('b', null, t.label));
            c.appendChild(el('small', null, t.k.name + (t.busy ? ' · 작업 중' : t.unread ? ' · 새 응답' : '')));
            c.title = t.label;
            c.addEventListener('click', function () { go(t.pane); });
            if (t.close) {
                // 닫기는 그 탭의 × 를 그대로 누른다 — 터미널 세션 정리·확인 창 같은 각자의 처리가 돈다.
                var x = btn('x', IC.close, "'" + t.label + "' 닫기", function (e) {
                    e.stopPropagation();
                    t.close.click();
                    setTimeout(renderSwitcher, 150);
                });
                c.appendChild(x);
            }
            track.appendChild(c);
        });
    }

    // ════════════════════ 홈 ════════════════════
    function showHome() {
        if (!on) return;
        closeAll();
        document.body.classList.add('bp-home');
        syncBar();
        renderHome();
        refreshHome(false);
    }
    function hideHome() {
        if (!document.body.classList.contains('bp-home')) return;
        document.body.classList.remove('bp-home');
        syncBar();
    }

    function buildHome() {
        var app = document.querySelector('.app');
        if (!app) return;
        var h = el('div', 'bp-only');
        h.id = 'bp-home';
        h.setAttribute('role', 'region');
        h.setAttribute('aria-label', '빅픽처 홈');
        h.innerHTML =
            '<div class="bp-col">' +
              '<section class="bp-hero">' +
                '<div class="bp-face"><img id="bp-face-img" alt="" draggable="false"></div>' +
                '<div>' +
                  '<h1 id="bp-greet"></h1>' +
                  '<p class="bp-say" id="bp-say"></p>' +
                  '<div class="bp-chips" id="bp-chips"></div>' +
                  '<div class="bp-acts">' +
                    '<button type="button" class="bp-btn primary" data-act="chat">' + IC.chat + '대화하기</button>' +
                    '<button type="button" class="bp-btn" data-act="voice">' + IC.mic + '말로 하기</button>' +
                    '<button type="button" class="bp-btn" data-act="brief">' + IC.sun + '<span>브리핑 듣기</span></button>' +
                  '</div>' +
                '</div>' +
              '</section>' +
              '<div id="bp-rows"></div>' +
            '</div>';
        app.appendChild(h);

        h.querySelector('[data-act="chat"]').addEventListener('click', function () { goChat(true); });
        h.querySelector('[data-act="voice"]').addEventListener('click', function () {
            goChat(false);
            if (typeof window.handleVoice === 'function') window.handleVoice();
        });
        h.querySelector('[data-act="brief"]').addEventListener('click', brief);

        // 고른 타일의 색이 배경으로 번진다
        h.addEventListener('mouseover', function (e) {
            var t = e.target.closest && e.target.closest('.bp-t');
            if (!t) return;
            var c = getComputedStyle(t).getPropertyValue('--c').trim();
            if (c) h.style.setProperty('--bp-c', c);
        });
        // ‹ › — 줄을 한 화면씩 넘긴다
        h.addEventListener('click', function (e) {
            var n = e.target.closest && e.target.closest('.bp-nav');
            if (!n) return;
            var tr = n.parentNode.querySelector('.bp-track');
            tr.scrollBy({ left: (n.classList.contains('next') ? 1 : -1) * tr.clientWidth * 0.8, behavior: 'smooth' });
        });

        var rows = $('bp-rows');
        [['open', '열려 있는 것'], ['chats', '최근 대화'], ['apps', '앱'], ['today', '오늘'],
         ['sched', '예약된 일'], ['status', '상태']].forEach(function (r) {
            var row = el('section', 'bp-row');
            row.id = 'bp-row-' + r[0];
            var h2 = el('h2', null, r[1]);
            h2.appendChild(el('em'));
            row.appendChild(h2);
            var shelf = el('div', 'bp-shelf');
            var tr = el('div', 'bp-track');
            tr.addEventListener('scroll', function () { navState(shelf); }, { passive: true });
            shelf.appendChild(btn('bp-nav prev', IC.left, '앞으로', function () {}));
            shelf.appendChild(tr);
            shelf.appendChild(btn('bp-nav next', IC.right, '더 보기', function () {}));
            row.appendChild(shelf);
            rows.appendChild(row);
        });
        var sh = $('bp-row-status').querySelector('h2');
        var re = btn('bp-link', '다시 점검', '바깥 서비스를 지금 다시 점검', function () { loadSvc(true); });
        sh.appendChild(re);
    }

    function navState(shelf) {
        var tr = shelf.querySelector('.bp-track');
        var pv = shelf.querySelector('.bp-nav.prev'), nx = shelf.querySelector('.bp-nav.next');
        pv.classList.toggle('can', tr.scrollLeft > 4);
        nx.classList.toggle('can', tr.scrollLeft + tr.clientWidth < tr.scrollWidth - 4);
    }
    function fill(key, sub, nodes, note) {
        var row = $('bp-row-' + key);
        if (!row) return;
        row.querySelector('h2 em').textContent = sub || '';
        var tr = row.querySelector('.bp-track');
        tr.textContent = '';
        var old = row.querySelector('.bp-note');
        if (old) old.remove();
        nodes.forEach(function (n) { tr.appendChild(n); });
        if (note) {
            var nt = el('div', 'bp-note', note);
            row.appendChild(nt);
        }
        tr.parentNode.hidden = !nodes.length;
        requestAnimationFrame(function () { navState(tr.parentNode); });
    }
    function tile(cls, tone, onClick) {
        var t = el(onClick ? 'button' : 'div', 'bp-t ' + cls + (onClick ? '' : ' static'));
        if (onClick) { t.type = 'button'; t.addEventListener('click', onClick); }
        t.style.setProperty('--c', 'var(--' + tone + ')');
        return t;
    }
    function card(tone, k, title, sub, badge, onClick) {
        var c = tile('bp-card', tone, onClick);
        if (k) c.appendChild(el('div', 'k', k));
        c.appendChild(el('div', 't', title));
        if (sub) c.appendChild(el('div', 's', sub));
        if (badge) c.appendChild(el('span', 'b ' + badge[1], badge[0]));
        return c;
    }

    function renderHome() {
        if (!$('bp-home')) return;
        renderHero();
        renderOpen();
        renderChats();
        renderApps();
        renderToday();
        renderSched();
        renderStatus();
    }

    // ── 히어로: 인사 · 요약 · 칩 · 바로 하기 ──
    function renderHero() {
        var hr = new Date().getHours();
        $('bp-greet').textContent = hr < 5 ? '늦은 밤이에요' : hr < 11 ? '좋은 아침이에요'
                                  : hr < 17 ? '좋은 오후예요' : hr < 22 ? '좋은 저녁이에요' : '늦은 밤이에요';
        // 원 안의 얼굴: 사용자 아바타(설정 → 사용자 정보) → 캐릭터 그림 → 구슬(그라디언트).
        // 무대가 Live2D 모델을 그리고 있으면 #vn-char(설정 캐릭터의 그림)는 숨어 있고 무대와 다른
        // 인물일 수 있다 — 그땐 캐릭터 그림을 쓰지 않는다. 못 읽으면(파일 삭제 등) 구슬.
        var img = $('bp-face-img'), u = window.mivisUser || {};
        var src = document.querySelector('#pane-shell #vn-char, #pane-shell .vn-char');
        var live2d = !!(window.MivisLive2D && window.MivisLive2D.active && window.MivisLive2D.active());
        var want = '', pos = '50% 50%';
        if (u.hasAvatar && u.avatarUrl) want = u.avatarUrl;
        else if (!live2d && src && src.getAttribute('src')) { want = src.getAttribute('src'); pos = '50% 3%'; }
        if (img && img.getAttribute('src') !== want) {
            img.onerror = function () { img.style.visibility = 'hidden'; };
            img.onload = function () { img.style.visibility = ''; };
            img.style.objectPosition = pos;
            // src 는 setAttribute 로만 — 아바타 경로는 사용자 입력에서 온다(chat.js paintUserAvatar 와 같은 규칙).
            if (want) img.setAttribute('src', want);
            else { img.removeAttribute('src'); img.style.visibility = 'hidden'; }
        }

        var next = nextEvent();
        var say = $('bp-say');
        if (!say.dataset.locked) {
            say.textContent = next ? '다음 일정 — ' + next
                                   : '무엇을 할까요? 아래에서 고르거나 바로 말을 걸어 보세요.';
        }

        var chips = $('bp-chips');
        chips.textContent = '';
        function chip(tone, text, target) {
            var c = el('button', 'bp-chip');
            c.type = 'button';
            c.style.setProperty('--c', 'var(--' + tone + ')');
            c.appendChild(el('i'));
            c.appendChild(document.createTextNode(text));
            c.addEventListener('click', function () {
                var r = $('bp-row-' + target);
                if (r) r.scrollIntoView({ block: 'center', behavior: 'smooth' });
            });
            chips.appendChild(c);
        }
        var w = D.wx;
        if (w && w.ok) {
            var s = (w.place ? w.place + ' ' : '') + (w.temp != null ? Math.round(w.temp) + '° ' : '') + (w.condition || '');
            if (w.rain_prob != null && w.rain_prob >= 30) s += ' · 비 ' + Math.round(w.rain_prob) + '%';
            chip('sky', s.trim(), 'today');
        }
        var cal = D.cal;
        if (cal && cal.ok && cal.connected) chip('lav', '오늘 일정 ' + (cal.today || []).length + '건', 'today');
        var tk = D.tasks;
        if (tk && tk.connected && tk.ok !== false) {
            var left = (tk.items || []).filter(function (t) { return !t.done; }).length;
            chip('mint', '할 일 ' + left + '개', 'today');
        }
        var sc = D.sched;
        if (sc && sc.ok && sc.tasks.length) chip('butter', '예약 ' + sc.tasks.length + '개', 'sched');
        var sv = D.svc;
        if (sv && sv.items && sv.items.length) {
            chip(sv.problems ? 'coral' : 'green', sv.problems ? '점검 필요 ' + sv.problems + '곳' : '서비스 모두 정상', 'status');
        }
    }
    function nextEvent() {
        var cal = D.cal;
        if (!cal || !cal.ok || !cal.today) return '';
        var now = Date.now();
        for (var i = 0; i < cal.today.length; i++) {
            var e = cal.today[i];
            if (e.all_day) continue;
            var t = Date.parse(e.start);
            if (!isNaN(t) && t >= now) return hhmm(e.start) + ' ' + (e.title || '');
        }
        return '';
    }
    function hhmm(iso) {
        var d = new Date(iso);
        return isNaN(d) ? '' : p2(d.getHours()) + ':' + p2(d.getMinutes());
    }

    function brief(e) {
        var b = e.currentTarget, a = api();
        if (!has(a, 'briefing_now')) return;
        var say = $('bp-say');
        b.setAttribute('aria-busy', 'true');
        b.querySelector('span').textContent = '준비 중…';
        Promise.resolve(a.briefing_now()).then(function (r) {
            if (r && r.ok) {
                goChat(false);          // 말풍선·음성은 메인 대화로 온다
            } else {
                say.dataset.locked = '1';
                say.textContent = '브리핑을 만들지 못했어요 — ' + ((r && r.error) || '알 수 없는 오류');
                setTimeout(function () { delete say.dataset.locked; }, 15000);
            }
        }).catch(function (err) {
            say.dataset.locked = '1';
            say.textContent = '브리핑을 만들지 못했어요 — ' + err;
            setTimeout(function () { delete say.dataset.locked; }, 15000);
        }).then(function () {
            b.removeAttribute('aria-busy');
            b.querySelector('span').textContent = '브리핑 듣기';
        });
    }

    // ── 줄들 ──
    function renderOpen() {
        var list = tabs(), homeOn = document.body.classList.contains('bp-home');
        fill('open', list.length + '개', list.map(function (t) {
            var c = tile('bp-open' + (t.active && homeOn ? ' cur' : ''), t.k.tone, function () { go(t.pane); });
            var ico = el('div', 'ico');
            if (t.icon) ico.appendChild(t.icon.cloneNode(true));
            c.appendChild(ico);
            if (t.busy || t.unread) c.appendChild(el('i', 'bp-badge' + (t.unread ? ' unread' : '')));
            c.appendChild(el('b', null, t.label));
            c.appendChild(el('small', null, t.k.name + (t.busy ? ' · 작업 중' : t.unread ? ' · 새 응답' : '')));
            c.title = t.label;
            return c;
        }));
    }

    function renderChats() {
        var S = window.MivisSessions || {}, list = (S.list || []).filter(function (c) { return !c.archived; });
        if (!list.length) {
            fill('chats', '', [], (S.list ? '아직 대화가 없습니다' : '대화 목록을 불러오는 중…'));
            return;
        }
        list = list.slice().sort(function (a, b) { return String(b.updated_at || '').localeCompare(String(a.updated_at || '')); });
        fill('chats', list.length + '개', list.slice(0, 14).map(function (c) {
            var open = (c.id === S.defaultCid) ? !!$('pane-shell') : !!$('pane-chat-' + c.id);
            var t = tile('bp-chat', open ? 'mint' : 'lav', function () {
                if (typeof window.openSessionById === 'function') window.openSessionById(c.id);
                closeAll();
                hideHome();
            });
            if (open) t.appendChild(el('span', 'tag', '열림'));
            t.appendChild(el('div', 't', c.title || '대화'));
            var meta = [];
            if (c.turn_count) meta.push(c.turn_count + '턴');
            if (c.updated_at) meta.push(when(c.updated_at));
            t.appendChild(el('div', 'w', meta.join(' · ')));
            t.title = c.title || '대화';
            return t;
        }));
    }
    function when(iso) {
        var d = new Date(iso);
        if (isNaN(d)) return String(iso).slice(0, 16);
        var now = new Date();
        if (d.toDateString() === now.toDateString()) return '오늘 ' + p2(d.getHours()) + ':' + p2(d.getMinutes());
        return (d.getMonth() + 1) + '/' + d.getDate();
    }

    function renderApps() {
        var icons = (window.MIVIS_ICONS && window.MIVIS_ICONS.apps) || {};
        var apps = window.MIVIS_APPS || [];
        fill('apps', apps.length + '개', apps.map(function (a) {
            var t = tile('bp-app', a.tone || 'lav', function () {
                closeAll();
                if (typeof window.launchApp === 'function') window.launchApp(a.id);
                // 탭을 여는 앱은 activatePane 으로 홈이 걷힌다. 기록 같은 덮개는 홈 위에 뜬다.
            });
            t.innerHTML = svg(icons[a.icon] || icons.app || '', 1.7);
            t.appendChild(el('span', null, a.label));
            t.title = a.label;
            return t;
        }));
    }

    function renderToday() {
        var nodes = [], notes = [];
        var cal = D.cal;
        if (!cal) notes.push('일정을 불러오는 중…');
        else if (cal.syncing) notes.push('캘린더 동기화 중…');
        else if (!cal.ok || !cal.connected) notes.push('캘린더 — ' + (cal.reason || '연결되지 않았습니다'));
        else if (!(cal.today || []).length) nodes.push(card('lav', '일정', '오늘 일정이 없습니다', '', null));
        else (cal.today || []).forEach(function (e) {
            nodes.push(card('lav', '일정 · ' + (e.all_day ? '종일' : hhmm(e.start)), e.title || '(제목 없음)', '', null));
        });
        var tk = D.tasks;
        if (!tk) { /* 아직 */ }
        else if (!tk.connected || tk.ok === false) notes.push('할 일 — ' + (tk.reason || '연결되지 않았습니다'));
        else {
            var items = (tk.items || []).slice().sort(function (a, b) { return (a.done ? 1 : 0) - (b.done ? 1 : 0); });
            if (!items.length) nodes.push(card('mint', '할 일', '남은 할 일이 없습니다', '', null));
            items.slice(0, 12).forEach(function (t) {
                var c = card('mint', '할 일' + (t.due ? ' · ' + String(t.due).slice(5, 10).replace('-', '/') : ''),
                             t.title || '(제목 없음)', '', t.done ? ['완료', 'bp-ok'] : null);
                if (t.done) c.classList.add('done');
                nodes.push(c);
            });
        }
        fill('today', nodes.length ? nodes.length + '건' : '', nodes, notes.join('  ·  '));
    }

    function renderSched() {
        var sc = D.sched;
        if (!sc) { fill('sched', '', [], '예약 작업을 불러오는 중…'); return; }
        if (!sc.ok) { fill('sched', '', [], '예약 작업을 읽지 못했습니다 — ' + (sc.error || '')); return; }
        var nodes = sc.tasks.map(function (t) {
            var sub = t.next_run ? '다음 ' + t.next_run.slice(5).replace('-', '/') : '';
            if (t.last_result) sub += (sub ? ' · ' : '') + '지난번: ' + t.last_result.replace(/\s+/g, ' ');
            var badge = !t.enabled ? ['꺼짐', 'bp-off'] : t.builtin === 'briefing' ? ['아침 브리핑', 'bp-warn'] : ['켜짐', 'bp-ok'];
            return card('butter', t.when, t.title || '(제목 없음)', sub, badge);
        });
        var add = tile('bp-card add', 'butter', function () { goChat(true); });
        add.innerHTML = IC.plus;
        add.appendChild(el('div', 't', '대화로 예약하기'));
        add.appendChild(el('div', 's', "예: '매일 아침 8시에 날씨 알려 줘'"));
        nodes.push(add);
        fill('sched', sc.tasks.length + '개', nodes);
    }

    var ST = { err: ['coral', 0, '문제'], warn: ['butter', 1, '주의'], ok: ['green', 2, '정상'], off: ['tx-off', 3, '꺼짐'] };
    function renderStatus() {
        var sv = D.svc;
        var em = $('bp-row-status') && $('bp-row-status').querySelector('h2 em');
        if (D.svcBusy && (!sv || !sv.items)) { fill('status', '점검 중…', [], '바깥 서비스를 점검하는 중…'); return; }
        if (!sv) { fill('status', '', [], '아직 점검하지 않았습니다'); return; }
        if (!sv.items || !sv.items.length) { fill('status', '', [], '점검하지 못했습니다 — ' + (sv.error || '')); return; }
        var items = sv.items.slice().sort(function (a, b) { return (ST[a.state] || ST.off)[1] - (ST[b.state] || ST.off)[1]; });
        fill('status', (sv.problems ? '문제 ' + sv.problems + '곳' : '모두 정상') + (sv.at ? ' · ' + sv.at.slice(11, 16) + ' 점검' : ''),
             items.map(function (i) {
                 var s = ST[i.state] || ST.off;
                 var t = tile('bp-sys', s[0], null);
                 t.appendChild(el('i', 'd'));
                 var box = el('div');
                 box.appendChild(el('div', 't', i.label));
                 box.appendChild(el('div', 's', i.detail + (i.fix ? ' — ' + i.fix : '')));
                 t.appendChild(box);
                 t.title = s[2] + ' — ' + i.detail;
                 return t;
             }));
        if (D.svcBusy && em) em.textContent = '다시 점검하는 중…';
    }

    // ── 데이터 ──
    function stale(k, ms) { return Date.now() - at[k] > (ms || STALE_MS); }
    function load(k, method, args, after) {
        var a = api();
        if (!has(a, method)) return;
        at[k] = Date.now();
        Promise.resolve(a[method].apply(a, args || [])).then(function (r) {
            D[k] = r || { ok: false };
        }).catch(function (e) {
            D[k] = { ok: false, reason: String(e), error: String(e) };
        }).then(function () {
            if (!on) return;
            after();
            renderHero();
        });
    }
    function loadSvc(force) {
        var a = api();
        if (!has(a, 'service_check') || D.svcBusy) return;
        if (!force && !stale('svc', SVC_STALE_MS)) return;
        D.svcBusy = true;
        at.svc = Date.now();
        renderStatus();
        Promise.resolve(a.service_check()).then(function (r) { D.svc = r || {}; })
            .catch(function (e) { D.svc = { ok: false, error: String(e), items: [] }; })
            .then(function () { D.svcBusy = false; if (on) { renderStatus(); renderHero(); } });
    }
    function refreshHome(force) {
        if (!on) return;
        if (force || stale('wx')) load('wx', 'weather', [], function () {});
        if (force || stale('cal')) load('cal', 'calendar_today', [], renderToday);
        if (force || stale('tasks')) load('tasks', 'tasks_list', [false], renderToday);
        if (force || stale('sched')) load('sched', 'schedule_list', [], renderSched);
        loadSvc(false);
        if (typeof window.refreshSessionPanel === 'function') {
            Promise.resolve(window.refreshSessionPanel()).then(function () { if (on) renderChats(); });
        }
    }

    // ── 탭이 바뀌면 홈·열린 창·개수를 다시 맞춘다 ──
    var syncTimer = 0;
    function onTabsChanged() {
        clearTimeout(syncTimer);
        syncTimer = setTimeout(function () {
            if (!on) return;
            syncBar();
            if (document.body.classList.contains('bp-home')) renderOpen();
            if (document.body.classList.contains('bp-sw')) renderSwitcher();
        }, 120);
    }

    // ════════════════════ 바인딩 ════════════════════
    document.addEventListener('DOMContentLoaded', function () {
        buildBar();
        buildHome();

        var scrim = el('div');
        scrim.id = 'bp-scrim';
        scrim.addEventListener('click', closeAll);
        var menu = el('nav', 'bp-drawer');
        menu.id = 'bp-menu';
        menu.setAttribute('aria-label', '메인 메뉴');
        var qam = el('aside', 'bp-drawer');
        qam.id = 'bp-qam';
        qam.setAttribute('aria-label', '빠른 메뉴');
        var sw = el('div');
        sw.id = 'bp-switcher';
        sw.setAttribute('aria-label', '열린 창');
        sw.innerHTML = '<h3>열린 창</h3><p>누르면 그 창으로 · 카드에 마우스를 올리면 × 로 닫기 · 바깥을 누르면 돌아가기</p>' +
                       '<div class="bp-swtrack" id="bp-swtrack"></div>';
        sw.addEventListener('click', function (e) { if (!(e.target.closest && e.target.closest('.bp-swc'))) closeAll(); });
        [scrim, menu, qam, sw].forEach(function (n) { n.classList.add('bp-only'); document.body.appendChild(n); });

        var b = $('btn-bp');
        if (b) b.addEventListener('click', function () { set(true); });

        // 설정에서 아바타를 바꾸면 백엔드가 setUserProfile 을 푸시한다 — 홈의 얼굴도 바로 바꾼다.
        // chat.js 를 고치지 않고 감싼다. 원본을 먼저 부른다(agent_flow.js wrap 과 같은 패턴).
        var _setUser = window.setUserProfile;
        window.setUserProfile = function () {
            var r = typeof _setUser === 'function' ? _setUser.apply(this, arguments) : undefined;
            try { if (on && document.body.classList.contains('bp-home')) renderHero(); } catch (e2) { /* noop */ }
            return r;
        };

        var _prevPaneHook = window.__onPaneChange;
        window.__onPaneChange = function (pid) {
            if (_prevPaneHook) { try { _prevPaneHook(pid); } catch (e2) { /* noop */ } }
            if (on) { hideHome(); onTabsChanged(); }
        };
        var tabsEl = $('shell-tabs');
        if (tabsEl) {
            new MutationObserver(onTabsChanged).observe(tabsEl, {
                childList: true, subtree: true, attributes: true, attributeFilter: ['class']
            });
        }

        setInterval(tick, 10000);
        // 배터리 — 기기 패널의 상태를 받아 위 막대에 %만. 배터리가 없는 기기(데스크톱)에선 숨는다.
        if (window.MivisDevice) {
            window.MivisDevice.onChange(function (s) {
                var b = s && s.ok && s.battery, w = $('bp-bat'), v = $('bp-bat-v');
                if (!w || !v) return;
                w.hidden = !(b && b.present);
                if (!b || !b.present) return;
                v.textContent = (b.percent != null ? b.percent : '—') + '%';
                w.classList.toggle('low', (b.percent || 0) <= 15 && !b.charging);
                w.classList.toggle('chg', !!b.charging);
                w.title = '배터리 ' + b.percent + '%' + (b.charging ? ' · 충전 중' : '');
            });
            setInterval(function () { if (on) window.MivisDevice.refresh(); }, 120000);
        }
        setInterval(function () { if (on && document.body.classList.contains('bp-home')) refreshHome(false); }, 5 * 60 * 1000);

        if (lsGet(LS_KEY) === '1') set(true);
        // 부팅 중에 다른 모듈이 탭을 활성화하면 홈이 걷힌다 — 다 뜬 뒤 홈으로 다시 시작한다.
        var booted = function () { if (on) { showHome(); refreshHome(true); } };
        if (window.__mivisBootDone) booted();
        else document.addEventListener('mivis:boot-done', booted, { once: true });
    });

    window.MivisBigPicture = {
        enter: function () { set(true); },
        exit: function () { set(false); },
        toggle: function () { set(!on); },
        isOn: function () { return on; },
        home: showHome
    };
})();
