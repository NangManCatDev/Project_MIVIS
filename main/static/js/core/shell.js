/* shell.js — 5열 셸 동작 계층.
 *
 * MIVIS_UI_요구사항설계서.md 의 셸 요구를 한곳에 모은다. 기존 탭 인프라
 * (#shell-tabs / .shell-tab[data-pane] / window.activatePane)는 그대로 두고
 * "장식·조정" 만 얹는 방식이라, 탭을 만드는 10개 모듈은 무수정으로 동작한다.
 *
 *   · 시계 · 해상도 안내 (D-1 = 1920)
 *   · 탭 타입 아이콘 / 상태 점 / 오버플로 드롭다운      FR-TAB-01·02·03·05
 *   · 단축키 전부                                        §8
 *   · 무대 상태 4종 (IDLE/LISTENING/THINKING/SPEAKING)   FR-STG-06
 *   · 표정 프리셋 툴 스트립                              FR-STG-07
 *   · 대화 세션 패널 (열림/보관 구분, 복귀)              FR-SES-07·08
 *   · 세션별 컨텍스트 핀                                 FR-SES-09 · FR-INP-04
 *   · 빠른 작업 팝업                                     FR-INP-05
 *   · 최근 프로젝트 / 자주 연 항목                       FR-PNL-08·09
 *   · 대화 기록 라이브 tail                              FR-PNL-10
 *   · 열린 탭 영속 + 재시작 복원                         FR-SES-13
 */
'use strict';

(function () {

    function $(id) { return document.getElementById(id); }
    function api() { return (window.pywebview && window.pywebview.api) || null; }
    function el(tag, cls, text) {
        var e = document.createElement(tag);
        if (cls) e.className = cls;
        if (text != null) e.textContent = text;
        return e;
    }
    // 신뢰된 정적 SVG 마크업만 넣는다(아래 ICON 상수). 사용자 입력은 절대 여기로 오지 않는다.
    function svg(path, w) {
        return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="' +
            (w || 1.7) + '" stroke-linecap="round" stroke-linejoin="round">' + path + '</svg>';
    }

    // ── 라인아트 아이콘 (NFR-VIS-03: 단일 계열, 이모지 금지) ──
    var ICON = {
        chat:    '<path d="M21 12a8 8 0 0 1-8 8H7l-4 3v-5.6A8 8 0 0 1 13 4a8 8 0 0 1 8 8Z"/>',
        file:    '<path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8Z"/><path d="M14 3v5h5"/>',
        folder:  '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"/>',
        globe:   '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3a15 15 0 0 1 0 18 15 15 0 0 1 0-18Z"/>',
        term:    '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="m7 9 3 3-3 3M13 15h4"/>',
        gear:    '<circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3M4.9 4.9 7 7M17 17l2.1 2.1M19.1 4.9 17 7M7 17l-2.1 2.1"/>',
        brain:   '<path d="M12 4a4 4 0 0 0-4 4 3.5 3.5 0 0 0-1 6.9V17a3 3 0 0 0 5 2.2A3 3 0 0 0 17 17v-2.1A3.5 3.5 0 0 0 16 8a4 4 0 0 0-4-4Z"/><path d="M12 4v16"/>',
        user:    '<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>',
        archive: '<rect x="3" y="4" width="18" height="4" rx="1"/><path d="M5 8v11a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V8M10 12h4"/>',
        image:   '<rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="9" cy="10" r="1.6"/><path d="m4 18 5-5 4 4 3-3 4 4"/>',
        bolt:    '<path d="M13 2 4 14h6l-1 8 9-12h-6l1-8Z"/>',
        chip:    '<rect x="6" y="6" width="12" height="12" rx="2"/><path d="M9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4"/>',
        alert:   '<path d="M12 3 2 20h20L12 3Z"/><path d="M12 10v4M12 17h.01"/>',
        inbox:   '<path d="M3 12h5l2 3h4l2-3h5"/><path d="M5 5h14l2 7v5a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-5Z"/>',
        // 수화기 + 음파. 통화 탭 전용 — 제목에 이모지를 넣지 않고 여기서 뜻을 나른다.
        phone:   '<path d="M6.6 3.5 9 3l2 4.4-1.9 1.5a12 12 0 0 0 5 5L15.6 12l4.4 2-.5 2.4a2 2 0 0 1-2.2 1.6'
               + 'A14.5 14.5 0 0 1 4.4 5.7a2 2 0 0 1 2.2-2.2Z"/>',
        // 하트 + 맥박선. apps.js 의 빠른 도구 타일과 같은 도형이라 탭과 타일이 같아 보인다.
        heart:   '<path d="M12 20.3S4.3 15.5 4.3 10.4A4.1 4.1 0 0 1 12 8.2a4.1 4.1 0 0 1 7.7 2.2c0 5.1-7.7 9.9-7.7 9.9Z"/>'
               + '<path d="M5.2 12.6h2.9l1.4-2.5 2.1 4.4 1.5-2.8 1 .9h4.7"/>'
    };

    // 탭 pane id → 타입 아이콘 (FR-TAB-01: 대화=말풍선, 앱=고유 아이콘)
    function iconForPane(pid) {
        if (!pid) return ICON.chat;
        if (pid === 'pane-shell' || pid.indexOf('pane-chat-') === 0) return ICON.chat;
        if (pid.indexOf('pane-settings') === 0) return ICON.gear;
        if (pid.indexOf('pane-bdi') === 0) return ICON.brain;
        if (pid.indexOf('pane-char-create') === 0) return ICON.user;
        if (pid.indexOf('pane-browser') === 0) return ICON.globe;
        if (pid.indexOf('pane-term') === 0) return ICON.term;
        if (pid.indexOf('pane-media') === 0) return ICON.image;
        if (pid.indexOf('pane-agent') === 0) return ICON.bolt;
        // 사용자가 대화 속 링크를 눌러 연 웹 탭(chat_links.js → agent_browser 사용자 슬롯).
        if (pid.indexOf('pane-user') === 0) return ICON.globe;
        if (pid.indexOf('pane-health') === 0) return ICON.heart;
        if (pid.indexOf('pane-files') === 0) return ICON.folder;
        return ICON.file;
    }

    var LS = {
        dock:   'mivis.ui.dock',
        tabs:   'mivis.ui.openTabs',
        active: 'mivis.ui.activeTab',
        pins:   'mivis.ui.pins',
        recent: 'mivis.ui.recentFolders',
        freq:   'mivis.ui.frequent'
    };
    function lsGet(k, dflt) {
        try { var v = localStorage.getItem(k); return v == null ? dflt : JSON.parse(v); }
        catch (e) { return dflt; }
    }
    function lsSet(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) { /* noop */ } }

    // ════════════════════ 시계 ════════════════════
    var WD = ['일', '월', '화', '수', '목', '금', '토'];
    function p2(n) { return String(n).padStart(2, '0'); }

    function startClock() {
        var c = $('edex-clock'), d = $('edex-date');
        function tick() {
            var t = new Date();
            if (c) c.firstChild.nodeValue = p2(t.getHours()) + ':' + p2(t.getMinutes()) + ':' + p2(t.getSeconds());
            if (d) d.textContent = t.getFullYear() + '.' + p2(t.getMonth() + 1) + '.' + p2(t.getDate()) +
                ' (' + WD[t.getDay()] + ')';
        }
        // #edex-clock 의 첫 자식은 시각 텍스트노드, 두 번째가 <small id=edex-date>.
        if (c && (!c.firstChild || c.firstChild.nodeType !== 3)) {
            c.insertBefore(document.createTextNode(''), c.firstChild);
        }
        tick();
        setInterval(tick, 1000);
    }

    // ════════════════════ 해상도 안내 (D-1 = 1920) ════════════════════
    function initResNote() {
        var note = el('span', 'res-note');
        note.innerHTML = svg(ICON.alert, 1.6) + '<span></span>';
        note.querySelector('svg').style.width = '13px';
        note.querySelector('svg').style.height = '13px';
        var txt = note.querySelector('span');
        var anchor = $('status-area');
        if (anchor && anchor.parentNode) anchor.parentNode.insertBefore(note, anchor);

        function check() {
            var w = window.innerWidth;
            var on = w < 1920;
            note.classList.toggle('on', on);
            if (on) txt.textContent = w + 'px — 권장 1920, 일부 열이 접힘';
        }
        check();
        window.addEventListener('resize', check);
    }

    // ════════════════════ 탭 장식 + 오버플로 ════════════════════
    // 다른 모듈이 만든 .shell-tab 에 타입 아이콘과 상태 점을 붙인다.
    function decorateTab(tab) {
        if (!tab || tab.classList.contains('tabadd')) return;
        var pid = tab.dataset.pane || '';
        if (!tab.querySelector('.tab-type')) {
            var ty = el('span', 'tab-type');
            ty.setAttribute('aria-hidden', 'true');
            // 통화 탭은 pid 만으로 구분되지 않는다(둘 다 pane-chat-*) — 클래스를 본다.
            ty.innerHTML = svg(tab.classList.contains('shell-tab-call')
                ? ICON.phone : iconForPane(pid));
            tab.insertBefore(ty, tab.firstChild);
        }
        if (!tab.querySelector('.tab-dot')) {
            var dot = el('span', 'tab-dot');
            dot.setAttribute('aria-hidden', 'true');
            tab.appendChild(dot);
        }
    }

    function allTabs() {
        var bar = $('shell-tabs');
        return bar ? Array.prototype.slice.call(bar.querySelectorAll('.shell-tab')) : [];
    }

    var MAX_VISIBLE = 8;   // FR-TAB-05: 8개 초과 시 드롭다운으로 접힘

    function syncOverflow() {
        var tabs = allTabs();
        var btn = $('tab-overflow'), menu = $('tab-overflow-menu'), cnt = $('tab-overflow-count');
        if (!btn || !menu) return;

        var hidden = [];
        tabs.forEach(function (t, i) {
            // 활성 탭은 항상 스트립에 남긴다 — 접혀서 안 보이면 현재 위치를 잃는다.
            var fold = i >= MAX_VISIBLE && !t.classList.contains('active');
            t.style.display = fold ? 'none' : '';
            if (fold) hidden.push(t);
        });

        btn.hidden = hidden.length === 0;
        if (cnt) cnt.textContent = '+' + hidden.length;
        if (hidden.length === 0) { closeOverflow(); return; }

        menu.textContent = '';
        hidden.forEach(function (t) {
            var b = el('button', null);
            b.type = 'button';
            var ty = el('span', 'tab-type');
            ty.innerHTML = svg(iconForPane(t.dataset.pane));
            var lbl = t.querySelector('.tab-label');
            b.appendChild(ty);
            b.appendChild(el('span', 't', lbl ? lbl.textContent : '탭'));
            if (t.classList.contains('unread')) b.appendChild(el('span', 'tab-dot unread'));
            b.addEventListener('click', function () {
                closeOverflow();
                if (window.activatePane) window.activatePane(t.dataset.pane);
            });
            menu.appendChild(b);
        });
    }

    function openOverflow() {
        var btn = $('tab-overflow'), menu = $('tab-overflow-menu');
        if (!btn || !menu) return;
        menu.hidden = false;
        btn.setAttribute('aria-expanded', 'true');
    }
    function closeOverflow() {
        var btn = $('tab-overflow'), menu = $('tab-overflow-menu');
        if (!btn || !menu) return;
        menu.hidden = true;
        btn.setAttribute('aria-expanded', 'false');
    }

    function initTabs() {
        var bar = $('shell-tabs');
        if (!bar) return;
        allTabs().forEach(decorateTab);
        syncOverflow();

        // 다른 모듈이 탭을 추가/제거하면 즉시 장식 + 오버플로 재계산.
        new MutationObserver(function () {
            allTabs().forEach(decorateTab);
            syncOverflow();
            persistTabs();
            renderSessions();
        }).observe(bar, { childList: true });

        // 활성 탭이 바뀌면(class 변경) 오버플로 접힘 대상도 바뀐다.
        new MutationObserver(function () { syncOverflow(); })
            .observe(bar, { attributes: true, attributeFilter: ['class'], subtree: true });

        var ov = $('tab-overflow');
        if (ov) {
            ov.addEventListener('click', function (ev) {
                ev.stopPropagation();
                var menu = $('tab-overflow-menu');
                if (menu && menu.hidden) openOverflow(); else closeOverflow();
            });
        }
        document.addEventListener('click', closeOverflow);
    }

    // ── 탭 상태 점 (FR-TAB-02/03) ──
    // cid 생략 = 활성 세션. chat.js 의 sess(cid) 규약과 동일하게 맞춘다 —
    // Python 이 cid 없이 렌더 함수를 부르면 그건 '지금 활성인 대화' 라는 뜻이다.
    function tabOf(cid) {
        if (!cid) cid = currentCid();
        // 백엔드는 메인 대화를 실제 기본 cid 로 부른다(chat.js normCid 주석) — 그것도 pane-shell 탭이다.
        if (window.mivisNormCid) cid = window.mivisNormCid(cid);
        if (!cid || cid === (window.MAIN_CID || 'main')) {
            return document.querySelector('.shell-tab[data-pane="pane-shell"]');
        }
        return document.querySelector('.shell-tab[data-pane="pane-chat-' + cid + '"]');
    }
    function isActiveTab(t) { return t && t.classList.contains('active'); }

    // chat.js 가 세션 단위로 부른다(아래 훅 참조).
    function markBusy(cid, on) {
        var t = tabOf(cid);
        if (t) t.classList.toggle('busy', !!on);
        renderSessions();
    }
    function markUnread(cid) {
        var t = tabOf(cid);
        if (t && !isActiveTab(t)) t.classList.add('unread');
        renderSessions();
    }
    function clearUnread(pid) {
        var t = document.querySelector('.shell-tab[data-pane="' + pid + '"]');
        if (t) t.classList.remove('unread');
        renderSessions();
    }

    // ════════════════════ 제목 자동 확정 · 인라인 이름 변경 ════════════════════

    var DEFAULT_TITLES = ['새 대화', '메인 대화', '대화'];

    // FR-SES-02: 첫 사용자 메시지로 제목 자동 확정 — 앞 16자 절삭, 초과 시 '…'.
    function autoTitle(text) {
        var t = String(text || '').replace(/\s+/g, ' ').trim();
        if (!t) return '';
        return t.length > 16 ? t.slice(0, 16) + '…' : t;
    }

    function initAutoTitle() {
        var orig = window.handleSend;
        if (typeof orig !== 'function') return;
        window.handleSend = function () {
            var input = $('chat-input');
            var text = input ? input.value.trim() : '';
            var tab = document.querySelector('.shell-tab.active');
            orig.apply(this, arguments);           // 먼저 보낸다 — 제목은 부수적
            if (!text || !tab) return;
            // 실제로 나갔을 때만(보내면 입력 칸이 비워진다). 다른 탭이 생각 중이라 보내지 않았는데도
            // 탭 이름이 확정되던 것(감사).
            if (input && input.value.trim() === text) return;
            var lbl = tab.querySelector('.tab-label');
            if (!lbl || DEFAULT_TITLES.indexOf(lbl.textContent.trim()) < 0) return;
            var title = autoTitle(text);
            if (!title) return;
            lbl.textContent = title;
            commitTitle(tab.dataset.pane, title);
        };
    }

    function commitTitle(pid, title) {
        var a = api();
        if (!a || !a.rename_conversation) return;
        var cid = (pid === 'pane-shell')
            ? _defaultCid
            : (pid && pid.indexOf('pane-chat-') === 0 ? pid.slice('pane-chat-'.length) : null);
        if (!cid) return;
        a.rename_conversation(cid, title).then(function () { refreshSessions(); })
            .catch(function () { /* noop */ });
    }

    // FR-SES-03: 탭 더블클릭 → 인라인 편집.
    // 한글 IME 주의 — 조합 중 Enter 는 '글자 확정'용이라 가로채면 안 되고, 조합 도중
    // blur 로 닫으면 조합 중간 글자가 저장된다. composing 플래그로 둘 다 방어한다.
    function startRename(tab) {
        if (tab.classList.contains('renaming')) return;
        var lbl = tab.querySelector('.tab-label');
        if (!lbl) return;
        var pid = tab.dataset.pane || '';
        if (pid !== 'pane-shell' && pid.indexOf('pane-chat-') !== 0) return;   // 대화 탭만

        tab.classList.add('renaming');
        var input = el('input');
        input.type = 'text';
        input.className = 'tab-rename';
        input.value = lbl.textContent;
        input.maxLength = 80;
        lbl.style.display = 'none';
        lbl.parentNode.insertBefore(input, lbl);
        input.focus();
        try { var n = input.value.length; input.setSelectionRange(n, n); } catch (e) { /* noop */ }

        var done = false, composing = false, blurPending = false;
        function finish(save) {
            if (done) return; done = true;
            var v = input.value.trim();
            if (input.parentNode) input.parentNode.removeChild(input);
            lbl.style.display = '';
            tab.classList.remove('renaming');
            if (save && v && v !== lbl.textContent) { lbl.textContent = v; commitTitle(pid, v); }
        }
        input.addEventListener('compositionstart', function () { composing = true; });
        input.addEventListener('compositionend', function () {
            composing = false;
            if (blurPending) { blurPending = false; finish(true); }
        });
        input.addEventListener('keydown', function (ev) {
            ev.stopPropagation();                       // 전역 단축키(Ctrl+W 등)로 새지 않게
            if (composing || ev.isComposing || ev.keyCode === 229) return;
            if (ev.key === 'Enter') { ev.preventDefault(); finish(true); }
            else if (ev.key === 'Escape') { ev.preventDefault(); finish(false); }
        });
        input.addEventListener('blur', function () {
            blurPending = true;
            // 조합 포기 시 compositionend 가 안 뜰 수 있어 백스톱을 둔다(stuck 방지).
            setTimeout(function () {
                if (blurPending) { blurPending = false; composing = false; finish(true); }
            }, 0);
        });
        input.addEventListener('click', function (ev) { ev.stopPropagation(); });
        input.addEventListener('dblclick', function (ev) { ev.stopPropagation(); });
    }

    function initRename() {
        var bar = $('shell-tabs');
        if (!bar) return;
        bar.addEventListener('dblclick', function (ev) {
            var tab = ev.target.closest ? ev.target.closest('.shell-tab') : null;
            if (tab) { ev.preventDefault(); startRename(tab); }
        });
    }

    // ════════════════════ 무대 상태 4종 (FR-STG-06) ════════════════════
    var STATE_LABEL = { idle: '대기', listening: '듣는 중', thinking: '생각 중', speaking: '말하는 중' };

    function syncStageState() {
        var b = document.body;
        var dot = $('status-dot');
        var listening = !!(dot && dot.classList.contains('dot-listening'));
        var thinking = b.classList.contains('thinking');
        var speaking = b.classList.contains('speaking');
        var s = listening ? 'listening' : (thinking ? 'thinking' : (speaking ? 'speaking' : 'idle'));
        if (b.dataset.state !== s) b.dataset.state = s;
        var t = $('stage-state-text');
        if (t && t.textContent !== STATE_LABEL[s]) t.textContent = STATE_LABEL[s];
        var mic = $('btn-voice');
        if (mic) mic.setAttribute('aria-pressed', listening ? 'true' : 'false');
    }

    function initStageState() {
        // chat.js 는 body.thinking / body.speaking 과 #status-dot 클래스로 상태를 알린다.
        // 그 두 곳만 관찰하면 chat.js 를 건드리지 않고 상태를 파생할 수 있다.
        var mo = new MutationObserver(syncStageState);
        mo.observe(document.body, { attributes: true, attributeFilter: ['class'] });
        var dot = $('status-dot');
        if (dot) mo.observe(dot, { attributes: true, attributeFilter: ['class'] });
        syncStageState();
    }

    // ════════════════════ 표정 프리셋 툴 스트립 (FR-STG-07) ════════════════════
    var EMO_LABEL = {
        neutral: '기본', calm: '차분', talk: '대화', happy: '기쁨', smug: '득의',
        surprised: '놀람', flustered: '당황', unamused: '시큰둥', sad: '슬픔',
        // Live2D 모델이 자기 표정 이름을 그대로 노출하는 경우(HuoHuo 등). 이 이름들이
        // 라벨 없이 오면 영문 앞 2글자로 잘려 'qi / qi' 처럼 구분이 안 됐다.
        angry: '당황', baozhen: '차분', cry: '슬픔',
        qizi1: '시큰둥', qizi2: '기쁨', 'white eyes': '놀람'
    };

    /** 스트립은 46px 폭이라 두 글자만 들어간다. 한글 2자는 그대로 쓰고, 라벨이 없어
     *  잘라 쓴 결과가 겹치면 뒤에 번호를 붙여 서로 구분되게 한다. */
    function shortLabels(list) {
        var seen = {}, out = [];
        list.forEach(function (e) {
            var full = EMO_LABEL[e] || e;
            var s = full.slice(0, 2);
            seen[s] = (seen[s] || 0) + 1;
            out.push({ key: e, full: full, short: seen[s] > 1 ? s.slice(0, 1) + seen[s] : s });
        });
        return out;
    }

    function renderTools() {
        var wrap = $('stage-tools');
        var vn = window.vn;
        if (!wrap || !vn || !vn.emotions) return;
        wrap.textContent = '';
        wrap.appendChild(el('span', 'cap', '표정'));
        var labels = {};
        shortLabels(vn.emotions).forEach(function (o) { labels[o.key] = o; });
        vn.emotions.forEach(function (e) {
            var b = el('button', 'tl', labels[e].short);
            b.type = 'button';
            b.title = EMO_LABEL[e] || e;
            b.setAttribute('aria-label', '표정: ' + (EMO_LABEL[e] || e));
            b.setAttribute('aria-pressed', vn.emotion === e ? 'true' : 'false');
            b.addEventListener('click', function () {
                if (window.setEmotion) window.setEmotion(e);
                Array.prototype.forEach.call(wrap.querySelectorAll('.tl'), function (x) {
                    x.setAttribute('aria-pressed', 'false');
                });
                b.setAttribute('aria-pressed', 'true');
            });
            wrap.appendChild(b);
        });
    }

    function syncCharChip() {
        var vn = window.vn;
        var chip = $('stage-char');
        if (chip && vn) chip.textContent = (vn.charName || 'MIVIS') + ' · OPERATOR';
    }

    function initCharacter() {
        renderTools();
        syncCharChip();
        // 캐릭터 교체(Python set_character)를 따라간다.
        var orig = window.setCharacter;
        if (typeof orig === 'function') {
            window.setCharacter = function (preset) {
                orig.apply(this, arguments);
                renderTools();
                syncCharChip();
            };
        }
    }

    // ════════════════════ 컨텍스트 핀 (FR-SES-09 · FR-INP-04) ════════════════════
    // 탭(세션)별로 독립 — 같은 과거 대화를 A탭엔 핀, B탭엔 미핀 가능.
    var pins = lsGet(LS.pins, {}) || {};

    function currentCid() {
        var active = document.querySelector('.shell-tab.active');
        var pid = active ? active.dataset.pane : 'pane-shell';
        if (!pid || pid === 'pane-shell') return window.MAIN_CID || 'main';
        if (pid.indexOf('pane-chat-') === 0) return pid.slice('pane-chat-'.length);
        return null;   // 비채팅 탭 — 핀 대상 아님
    }

    var Pins = {
        list: function (cid) { return (pins[cid || currentCid()] || []).slice(); },
        has: function (sid, cid) { return this.list(cid).indexOf(sid) >= 0; },
        toggle: function (sid, cid) {
            cid = cid || currentCid();
            if (!cid) return false;
            var arr = pins[cid] || (pins[cid] = []);
            var i = arr.indexOf(sid);
            if (i >= 0) arr.splice(i, 1); else arr.push(sid);
            lsSet(LS.pins, pins);
            syncPinCount();
            renderSessions();
            return i < 0;
        },
        drop: function (cid) { delete pins[cid]; lsSet(LS.pins, pins); syncPinCount(); }
    };
    window.MivisPins = Pins;

    function syncPinCount() {
        var cid = currentCid();
        var n = cid ? Pins.list(cid).length : 0;
        var c = $('ctx-count'), b = $('btn-context');
        if (c) c.textContent = String(n);
        if (b) {
            b.classList.toggle('act', n > 0);
            b.title = n ? (n + '개 대화가 컨텍스트로 물려 있습니다 — 클릭해 관리') : '컨텍스트로 물린 대화 없음 — 클릭해 추가';
        }
    }

    // ════════════════════ 빠른 작업 (FR-INP-05) ════════════════════
    var QUICK = [
        '이 대화 요약해줘',
        '방금 답변을 더 짧게',
        '표로 정리해줘',
        '다음에 뭘 하면 좋을까?'
    ];

    function initQuick() {
        var btn = $('btn-quick'), pop = $('quick-pop');
        if (!btn || !pop) return;
        QUICK.forEach(function (q) {
            var b = el('button', 'q', q);
            b.type = 'button';
            b.addEventListener('click', function () {
                // 상용구는 치던 문장을 대체한다(그게 '빠른 작업'의 뜻이다) — replace:true.
                // 직접 value 를 건드리지 않는 이유는 chat.js insertIntoChatInput 주석 참고.
                if (window.insertIntoChatInput) window.insertIntoChatInput(q, { replace: true });
                pop.hidden = true;
                btn.setAttribute('aria-expanded', 'false');
            });
            pop.appendChild(b);
        });
        btn.addEventListener('click', function (ev) {
            ev.stopPropagation();
            pop.hidden = !pop.hidden;
            btn.setAttribute('aria-expanded', pop.hidden ? 'false' : 'true');
        });
        document.addEventListener('click', function () {
            if (!pop.hidden) { pop.hidden = true; btn.setAttribute('aria-expanded', 'false'); }
        });
    }

    // ════════════════════ 대화 세션 패널 (FR-SES-07/08) ════════════════════
    var _sessions = [];
    var _defaultCid = null;

    function paneOpen(cid) {
        if (cid && cid === _defaultCid) return !!$('pane-shell');
        return !!$('pane-chat-' + cid);
    }

    function fmtWhen(iso) {
        if (!iso) return '';
        var d = new Date(iso);
        if (isNaN(d.getTime())) return String(iso).slice(0, 16);
        var now = new Date();
        if (d.toDateString() === now.toDateString()) return p2(d.getHours()) + ':' + p2(d.getMinutes());
        return (d.getMonth() + 1) + '/' + d.getDate();
    }

    function refreshSessions() {
        var a = api();
        if (!a || !a.list_conversations) return Promise.resolve([]);
        return a.list_conversations(true).then(function (res) {
            _sessions = (res && res.conversations) || [];
            _defaultCid = (res && res.default_cid) || null;
            window.MivisSessions = { list: _sessions, defaultCid: _defaultCid };
            renderSessions();
            renderSuggestions();
            return _sessions;
        }).catch(function () { return []; });
    }
    window.refreshSessionPanel = refreshSessions;

    function renderSessions() {
        var box = $('session-list');
        if (!box) return;
        if (!_sessions.length) {
            box.textContent = '';
            box.appendChild(el('div', 'empty', '대화를 시작하면 여기에 쌓입니다'));
            return;
        }
        var cur = currentCid();
        var open = [], idle = [], archived = [];
        _sessions.forEach(function (c) {
            if (c.archived) archived.push(c);
            else if (paneOpen(c.id)) open.push(c);
            else idle.push(c);
        });

        box.textContent = '';
        group('열림', open);
        group('활성', idle);
        group('보관됨', archived);

        function group(label, list) {
            if (!list.length) return;
            var g = el('div', 'sesG');
            g.appendChild(el('span', null, label + ' ' + list.length));
            g.appendChild(el('i'));
            box.appendChild(g);
            list.forEach(function (c) { box.appendChild(row(c)); });
        }

        function row(c) {
            var b = el('button', 'ses');
            b.type = 'button';
            var isOpen = !c.archived && paneOpen(c.id);
            if (isOpen) b.classList.add('open');
            // 이 행에 해당하는 탭을 '직접' 찾는다. tabOf(null) 은 활성 세션으로 폴백하므로
            // 기본 대화 행에 쓰면 엉뚱한 탭(지금 보고 있는 탭)의 상태가 묻어난다.
            var tab = (c.id === _defaultCid)
                ? document.querySelector('.shell-tab[data-pane="pane-shell"]')
                : document.querySelector('.shell-tab[data-pane="pane-chat-' + c.id + '"]');
            if (tab && tab.classList.contains('busy')) b.classList.add('live');
            if (tab && tab.classList.contains('unread')) b.classList.add('unread');
            if (c.id === cur || (c.id === _defaultCid && cur === (window.MAIN_CID || 'main'))) {
                b.setAttribute('aria-current', 'true');
            }

            b.appendChild(el('span', 'sdot'));
            var st = el('span', 'st2');
            st.appendChild(el('span', 't2', c.title || '대화'));
            var m = el('span', 'm2');
            if (c.turn_count) m.appendChild(el('span', null, c.turn_count + '턴'));
            m.appendChild(el('span', null, fmtWhen(c.updated_at)));
            if (cur && Pins.has(c.id, cur)) m.appendChild(el('span', 'pinx', '컨텍스트'));
            st.appendChild(m);
            b.appendChild(st);

            b.addEventListener('click', function () { openSession(c); });
            return b;
        }
    }

    // 세션 열기 — 이미 열려 있으면 활성화(중복 탭 금지, FR-SES-08).
    function openSession(c) {
        if (!c) return;
        if (c.id === _defaultCid && !c.archived) {
            if (window.activatePane) window.activatePane('pane-shell');
            return;
        }
        if (!c.archived && paneOpen(c.id)) {
            if (window.activatePane) window.activatePane('pane-chat-' + c.id);
            return;
        }
        var a = api();
        if (!a || !a.reopen_conversation) return;
        a.reopen_conversation(c.id).then(function (res) {
            if (!res || !res.ok) return;
            var created = window.openChatTab ? window.openChatTab(res.id, res.title) : false;
            if (created && window.renderRestoredMessages) {
                window.renderRestoredMessages(res.id, res.messages);
            }
            refreshSessions();
        }).catch(function () { /* noop */ });
    }
    window.openSessionById = function (cid) {
        for (var i = 0; i < _sessions.length; i++) {
            if (_sessions[i].id === cid) { openSession(_sessions[i]); return; }
        }
    };

    // ════════════════════ 추천 작업 (FR-PNL-06) ════════════════════
    // 근거 없는 추천은 만들지 않는다 — 실제로 관측된 신호(리소스 압박·미확인 응답)에서만
    // 생성하고, 근거 1줄을 반드시 병기한다. 신호가 없으면 빈 상태를 유지한다.
    var _sysSnapshot = null;
    window.__mivisSysSnapshot = function (s) { _sysSnapshot = s; renderSuggestions(); };

    function renderSuggestions() {
        var box = $('suggest-list');
        if (!box) return;
        var items = [];

        var s = _sysSnapshot;
        if (s && s.memTotal) {
            var ratio = s.memUsed / s.memTotal;
            if (ratio >= 0.9) {
                items.push({
                    icon: ICON.chip,
                    label: '메모리 정리',
                    why: '메모리 ' + (s.memUsed / 1073741824).toFixed(1) + ' / ' +
                         (s.memTotal / 1073741824).toFixed(1) + ' GiB (' + Math.round(ratio * 100) + '%) 사용 중',
                    run: function () { if (window.openTerminalTab) window.openTerminalTab('Terminal'); }
                });
            }
        }

        var unread = Array.prototype.filter.call(
            document.querySelectorAll('.shell-tab.unread'),
            function (t) { return !t.classList.contains('active'); });
        if (unread.length) {
            var first = unread[0];
            var lbl = first.querySelector('.tab-label');
            items.push({
                icon: ICON.inbox,
                label: '읽지 않은 응답 확인',
                why: unread.length + '개 탭에 새 응답 — 가장 오래된 것: ' + (lbl ? lbl.textContent : '대화'),
                run: function () { if (window.activatePane) window.activatePane(first.dataset.pane); }
            });
        }

        box.textContent = '';
        if (!items.length) {
            box.appendChild(el('div', 'empty', '추천할 작업이 아직 없습니다'));
            return;
        }
        items.forEach(function (it) {
            var b = el('button', 'sg');
            b.type = 'button';
            var h = el('div', 'h');
            var ic = el('span');
            ic.innerHTML = svg(it.icon);
            h.appendChild(ic);
            h.appendChild(el('span', null, it.label));
            b.appendChild(h);
            b.appendChild(el('div', 'r', it.why));   // 근거 1줄 (필수)
            b.addEventListener('click', it.run);
            box.appendChild(b);
        });
    }

    // ════════════════════ 최근 프로젝트 / 자주 연 항목 (FR-PNL-08/09) ════════════════════
    // 저장소는 **백엔드 SQLite**(main/features/usage_tracker.py)다. localStorage 였을 때와 달리
    // 캐시를 지워도 남고, 무엇보다 LLM 이 '요즘 작업' 맥락으로 쓸 수 있다.
    // 셸은 관측만 해서 usage_note 로 던지고, 그릴 땐 usage_list 로 받아 온다.
    //
    // 관측 지점(신호가 하나뿐이면 패널이 계속 비어 있다 — 예전엔 파일 패널 이동 하나뿐이었다):
    //   · 파일 패널이 이동한 폴더   #fs-path 변화
    //   · 콘솔 작업 디렉터리        #term-cwd 변화
    //   · 에디터로 연 파일          fs_browser → mivisNoteUsage('file', …)
    //   · 앱 실행                  apps.js    → mivisNoteUsage('app', …)
    //   · AI 가 읽은 파일           agent_tools.read_file (백엔드에서 직접)
    // 프로젝트 루트 판정(.git/package.json/…)과 frecency 정렬은 전부 백엔드가 한다.
    var usage = { projects: [], frequent: [] };
    var usageTimer = 0;

    /** 다른 모듈이 부르는 관측 진입점. 실패해도 조용히 넘어간다.
     *  경로처럼 생긴 것만 보낸다 — #fs-path 는 목록을 못 읽으면 그 자리에 오류 문구를
     *  써 넣는데(예: '목록을 불러올 수 없습니다.'), 그대로 두면 그게 폴더로 기록된다. */
    function looksLikePath(p) {
        var t = String(p || '').trim();
        if (t.length < 2) return false;
        if (t.indexOf('/') >= 0 || t.indexOf('\\') >= 0) return true;
        return /^[a-zA-Z]:$/.test(t);          // 드라이브 루트 표기
    }

    window.mivisNoteUsage = function (kind, path, name) {
        var a = api();
        if (!a || typeof a.usage_note !== 'function' || !path) return;
        // 앱 식별자(kind='app')는 경로가 아니다 — 그것만 예외로 통과시킨다.
        if (kind !== 'app' && !looksLikePath(path)) return;
        try { a.usage_note(String(kind), String(path), String(name || '')); } catch (e) { return; }
        scheduleUsageRefresh();
    };

    // 관측 직후 바로 다시 그리면 왕복이 잦다 — 짧게 모아서 한 번만 받아 온다.
    function scheduleUsageRefresh() {
        if (usageTimer) return;
        usageTimer = setTimeout(function () { usageTimer = 0; refreshUsage(); }, 600);
    }

    function refreshUsage() {
        var a = api();
        if (!a || typeof a.usage_list !== 'function') { renderRecent(); renderFrequent(); return; }
        a.usage_list(6).then(function (r) {
            if (!r || !r.ok) return;
            usage.projects = r.projects || [];
            usage.frequent = r.frequent || [];
            renderRecent();
            renderFrequent();
        }).catch(function () { /* 백엔드 미기동 — 빈 상태 유지 */ });
    }

    function baseNameOf(p) {
        var t = String(p || '').replace(/[\\/]+$/, '');
        var m = t.split(/[\\/]/);
        return m[m.length - 1] || t;
    }
    function parentDirOf(p) {
        var t = String(p || '').replace(/[\\/]+$/, '');
        var i = Math.max(t.lastIndexOf('/'), t.lastIndexOf('\\'));
        return i > 0 ? t.slice(0, i) : '';
    }

    function ago(ts) {
        var d = Math.max(0, Date.now() - (ts || 0));
        var m = Math.floor(d / 60000);
        if (m < 1) return '방금';
        if (m < 60) return m + '분 전';
        var h = Math.floor(m / 60);
        if (h < 24) return h + '시간 전';
        return Math.floor(h / 24) + '일 전';
    }

    function renderRecent() {
        var box = $('recent-projects');
        if (!box) return;
        box.textContent = '';
        if (!usage.projects.length) {
            box.appendChild(el('div', 'empty', '최근 연 폴더가 없습니다'));
            return;
        }
        usage.projects.forEach(function (r) {
            var b = el('button', 'it');
            b.type = 'button';
            b.title = r.path;
            var ic = el('span', 'ic');
            ic.innerHTML = svg(ICON.folder);
            var tx = el('span', 'tx');
            tx.appendChild(el('span', 'nm', r.name || baseNameOf(r.path)));
            tx.appendChild(el('span', 'pa sensitive-value', r.path));
            b.appendChild(ic);
            b.appendChild(tx);
            b.appendChild(el('span', 'ag', ago((r.at || 0) * 1000)));
            b.addEventListener('click', function () {
                if (window.mivisFsOpen) window.mivisFsOpen(r.path);
            });
            box.appendChild(b);
        });
    }

    function renderFrequent() {
        var box = $('frequent-list');
        if (!box) return;
        box.textContent = '';
        if (!usage.frequent.length) {
            box.appendChild(el('div', 'empty', '아직 기록이 없습니다'));
            return;
        }
        usage.frequent.forEach(function (r) {
            var isApp = r.kind === 'app';
            var row = el(isApp ? 'div' : 'button', 'it');
            if (!isApp) { row.type = 'button'; row.title = r.path; }
            var ic = el('span', 'ic');
            ic.innerHTML = svg(isApp ? ICON.globe : ICON.file);
            var tx = el('span', 'tx');
            tx.appendChild(el('span', 'nm', r.name || baseNameOf(r.path)));
            // 파일은 부모 폴더를 함께 보여준다 — 같은 이름 파일을 구분하려면 이게 필요하다.
            // 경로는 민감값이라 방송 모드에서 가려져야 한다.
            var sub = isApp ? (r.hits + '회 실행') : (parentDirOf(r.path) || (r.hits + '회 열람'));
            tx.appendChild(el('span', 'pa' + (isApp ? '' : ' sensitive-value'), sub));
            row.appendChild(ic);
            row.appendChild(tx);
            row.appendChild(el('span', 'ag', ago((r.at || 0) * 1000)));
            if (!isApp) {
                row.addEventListener('click', function () {
                    if (window.mivisFsOpen) window.mivisFsOpen(r.path);
                });
            }
            box.appendChild(row);
        });
    }

    /** 예전 localStorage 기록을 백엔드로 한 번만 옮긴다(쌓인 기록을 버리지 않기 위해). */
    function migrateLegacyUsage() {
        try {
            if (localStorage.getItem('mivis.ui.usageMigrated')) return;
            (lsGet(LS.recent, []) || []).forEach(function (r) {
                if (r && r.path) window.mivisNoteUsage('folder', r.path, r.name || '');
            });
            var oldFreq = lsGet(LS.freq, {}) || {};
            Object.keys(oldFreq).forEach(function (k) {
                var v = oldFreq[k];
                // 예전엔 탭 라벨로만 저장해 경로가 없다 — 앱 항목으로만 이관한다.
                if (v && v.name) window.mivisNoteUsage('app', v.name, v.name);
            });
            localStorage.setItem('mivis.ui.usageMigrated', '1');
        } catch (e) { /* noop */ }
    }

    function initUsageTracking() {
        // 폴더 이동 — 파일 패널
        var pathEl = $('fs-path');
        if (pathEl) {
            new MutationObserver(function () {
                window.mivisNoteUsage('folder', pathEl.textContent.trim());
            }).observe(pathEl, { childList: true, characterData: true, subtree: true });
            // 초기값도 한 번 기록한다 — 예전엔 '변화'만 봐서, 앱을 켜고 폴더를 옮기지 않으면
            // 패널이 영원히 비어 있었다.
            if (pathEl.textContent.trim()) {
                window.mivisNoteUsage('folder', pathEl.textContent.trim());
            }
        }
        // 콘솔 작업 디렉터리 — cd 로 옮긴 곳도 '작업 중인 프로젝트'다
        var cwdEl = $('term-cwd');
        if (cwdEl) {
            new MutationObserver(function () {
                window.mivisNoteUsage('cwd', cwdEl.textContent.trim());
            }).observe(cwdEl, { childList: true, characterData: true, subtree: true });
        }
        var clear = $('btn-frequent-clear');
        if (clear) {
            clear.addEventListener('click', function () {
                var a = api();
                if (a && typeof a.usage_clear === 'function') {
                    a.usage_clear('').then(function () { refreshUsage(); })
                        .catch(function () { /* noop */ });
                }
            });
        }
        renderRecent();
        renderFrequent();
        migrateLegacyUsage();
        // 백엔드 WS 가 붙는 데 시간이 걸린다 — 조금 뒤 다시 받아 온다.
        setTimeout(refreshUsage, 1500);
        setTimeout(refreshUsage, 5000);
    }

    // ════════════════════ 대화 기록 라이브 tail (FR-PNL-10) ════════════════════
    var _logCount = 0;
    window.__mivisLiveLog = function (role, html) {
        var box = $('live-log');
        if (!box) return;
        var em = box.querySelector('.empty');
        if (em) em.remove();
        var row = el('div', 'ln ' + (role === 'user' ? 'me' : 'ai'));
        row.appendChild(el('span', 'who', role === 'user' ? (window.userLabel ? window.userLabel() : '나') : ((window.vn && window.vn.charName) || 'MIVIS')));
        var p = document.createElement('p');
        // chat.js 의 formatMessage 는 DOMPurify 로 정화된 HTML 을 돌려준다.
        p.innerHTML = (window.formatMessage ? window.formatMessage(html) : String(html));
        row.appendChild(p);
        row.appendChild(el('span', 'tm', p2(new Date().getHours()) + ':' + p2(new Date().getMinutes())));
        box.appendChild(row);
        while (box.children.length > 60) box.removeChild(box.firstChild);   // tail 상한
        box.scrollTop = box.scrollHeight;
        var c = $('live-log-count');
        if (c) c.textContent = String(++_logCount);
    };
    window.__mivisClearLiveLog = function () {
        var box = $('live-log');
        if (!box) return;
        box.textContent = '';
        box.appendChild(el('div', 'empty', '대화를 시작하면 여기에 쌓입니다'));
        _logCount = 0;
        var c = $('live-log-count');
        if (c) c.textContent = '0';
    };

    // ════════════════════ 하단 독 접기 ════════════════════
    function setDock(on) {
        document.body.dataset.dock = on ? '1' : '0';
        lsSet(LS.dock, !!on);
        var b = $('btn-dock-fold');
        if (b) b.textContent = on ? '접기' : '펼치기';
    }
    function initDock() {
        setDock(lsGet(LS.dock, true) !== false);
        var b = $('btn-dock-fold');
        if (b) {
            b.addEventListener('click', function (ev) {
                ev.stopPropagation();
                setDock(document.body.dataset.dock !== '1');
            });
        }
    }

    // ════════════════════ 열린 탭 영속 + 복원 (FR-SES-13) ════════════════════
    // D-4 = 전체 복원. 저장은 탭 변화마다, 복원은 백엔드 준비 후 1회.
    var _restoring = false;

    function persistTabs() {
        if (_restoring) return;
        var cids = allTabs().map(function (t) {
            var pid = t.dataset.pane || '';
            return pid.indexOf('pane-chat-') === 0 ? pid.slice('pane-chat-'.length) : null;
        }).filter(Boolean);
        lsSet(LS.tabs, cids);
        var active = document.querySelector('.shell-tab.active');
        lsSet(LS.active, active ? active.dataset.pane : 'pane-shell');
    }

    function restoreTabs() {
        var cids = lsGet(LS.tabs, []) || [];
        var wantActive = lsGet(LS.active, 'pane-shell');
        if (!cids.length) { if (window.activatePane) window.activatePane('pane-shell'); return; }
        var a = api();
        if (!a || !a.reopen_conversation) return;

        _restoring = true;
        // 메인 대화(기본 cid)는 탭으로 되살리지 않는다 — pane-shell 이 이미 그 대화다(openSession 과 같은 규칙).
        // 탭을 열 때마다 updated_at 이 올라 다음 기동의 기본 대화가 탭의 대화가 되곤 해서, 같은 대화가 메인과
        // 탭에 둘 다 열리고 그 탭을 닫으면 메인의 답이 안 보였다(최종 검수). 목록을 먼저 받아 기본 cid 를 안다.
        var chain = refreshSessions().then(function () {}, function () {});
        cids.forEach(function (cid) {
            chain = chain.then(function () {
                if (cid && cid === _defaultCid) return;
                return a.reopen_conversation(cid).then(function (res) {
                    if (!res || !res.ok) return;
                    var created = window.openChatTab ? window.openChatTab(res.id, res.title) : false;
                    if (created && window.renderRestoredMessages) {
                        window.renderRestoredMessages(res.id, res.messages);
                    }
                }).catch(function () { /* 삭제된 대화는 조용히 건너뛴다 */ });
            });
        });
        chain.then(function () {
            _restoring = false;
            // 되살리는 것은 대화 탭뿐이다 — 설정·BDI·Health 같은 정적 pane 은 탭 버튼이 openSettingsTab 등을
            // 거쳐야만 생기므로, 그 pane 으로 켜면 탭 없는 빈 설정 화면이 뜨고 Ctrl+W 도 듣지 않았다(감사).
            var ok = wantActive === 'pane-shell' || String(wantActive || '').indexOf('pane-chat-') === 0;
            if (window.activatePane) {
                window.activatePane(ok && $(wantActive) ? wantActive : 'pane-shell');
            }
            persistTabs();
            refreshSessions();
        });
    }

    // ════════════════════ 단축키 (§8) ════════════════════
    function isTyping(t) {
        if (!t) return false;
        var tag = (t.tagName || '').toUpperCase();
        return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || t.isContentEditable;
    }

    function chatTabs() {
        return allTabs().filter(function (t) {
            var pid = t.dataset.pane || '';
            return pid === 'pane-shell' || pid.indexOf('pane-chat-') === 0;
        });
    }

    function cycleTab(dir) {
        var tabs = allTabs();
        if (tabs.length < 2) return;
        var i = tabs.findIndex(function (t) { return t.classList.contains('active'); });
        if (i < 0) i = 0;
        var n = (i + dir + tabs.length) % tabs.length;
        if (window.activatePane) window.activatePane(tabs[n].dataset.pane);
    }

    function closeActiveTab() {
        var t = document.querySelector('.shell-tab.active');
        if (!t) return;
        if (t.dataset.pane === 'pane-shell') return;   // 메인 대화는 닫지 않는다 (FR-SES-06)
        var x = t.querySelector('.tab-close');
        if (x) x.click();
    }

    var _lastSpace = 0;
    function initKeys() {
        document.addEventListener('keydown', function (ev) {
            // 한글 조합 중의 키는 IME 몫이다(Esc 로 조합을 취소하는 중에 오버레이가 닫히지 않게).
            if (ev.isComposing || ev.keyCode === 229) return;
            var typing = isTyping(ev.target);

            // Esc — 오버레이/팝업/음성 순으로 닫는다
            if (ev.key === 'Escape') {
                if (document.body.dataset.hist === '1') { if (window.closeHistory) window.closeHistory(); return; }
                var pop = $('quick-pop');
                if (pop && !pop.hidden) { pop.hidden = true; return; }
                var menu = $('tab-overflow-menu');
                if (menu && !menu.hidden) { closeOverflow(); return; }
                if (document.body.dataset.state === 'listening' && window.handleVoice) { window.handleVoice(); return; }
                return;
            }

            if (ev.ctrlKey && !ev.altKey) {
                if (ev.key === 't' || ev.key === 'T') {
                    ev.preventDefault();
                    var add = $('btn-new-chat'); if (add) add.click();
                    return;
                }
                if (ev.key === 'w' || ev.key === 'W') { ev.preventDefault(); closeActiveTab(); return; }
                if (ev.key === 'Tab') { ev.preventDefault(); cycleTab(ev.shiftKey ? -1 : 1); return; }
                if (/^[1-9]$/.test(ev.key)) {
                    var tabs = allTabs();
                    var idx = parseInt(ev.key, 10) - 1;
                    if (tabs[idx]) { ev.preventDefault(); if (window.activatePane) window.activatePane(tabs[idx].dataset.pane); }
                    return;
                }
            }

            if (typing || ev.ctrlKey || ev.altKey || ev.metaKey) return;

            // Space 2회 = 음성 입력 (FR-INP-03)
            if (ev.code === 'Space') {
                var now = Date.now();
                if (now - _lastSpace < 420) {
                    ev.preventDefault();
                    _lastSpace = 0;
                    if (window.handleVoice) window.handleVoice();
                } else {
                    _lastSpace = now;
                }
                return;
            }

            if (ev.key === 'h' || ev.key === 'H') {
                ev.preventDefault();
                if (window.openHistory) window.openHistory();
                return;
            }
            if (ev.key === 'd' || ev.key === 'D') {
                ev.preventDefault();
                setDock(document.body.dataset.dock !== '1');
                return;
            }
            // NFR-A11Y-05: 컬럼 간 점프 — F6 로 열 이동
            if (ev.key === 'F6') {
                ev.preventDefault();
                jumpColumn(ev.shiftKey ? -1 : 1);
            }
        });
    }

    // 열 간 점프 — 5열 구조에서 Tab 순회 경로가 너무 길어지는 것을 보완.
    var _col = 0;
    function jumpColumn(dir) {
        var targets = ['#session-list', '#chat-input', '#app-launcher', '#live-log', '#fs-search', '#term-input'];
        for (var n = 0; n < targets.length; n++) {
            _col = (_col + dir + targets.length) % targets.length;
            var t = document.querySelector(targets[_col]);
            if (!t || !t.offsetParent) continue;   // 접힌 열은 건너뛴다
            var f = t.matches('input, textarea') ? t : t.querySelector('button, input, a, [tabindex]');
            if (f) { f.focus(); return; }
        }
    }

    // ════════════════════ 배선 ════════════════════
    function waitApi(cb) {
        var a = api();
        if (a && typeof a.list_conversations === 'function') { cb(); return; }
        setTimeout(function () { waitApi(cb); }, 80);
    }

    document.addEventListener('DOMContentLoaded', function () {
        startClock();
        initResNote();
        initTabs();
        initStageState();
        initQuick();
        initDock();
        initUsageTracking();
        initKeys();
        initAutoTitle();
        initRename();

        // 캐릭터 전역(window.vn)은 chat.js 로드 직후 준비된다.
        initCharacter();

        // 세션 패널 '+ 새 대화' — 헤더 + 버튼과 동일 동작
        var nb = $('btn-session-new');
        if (nb) nb.addEventListener('click', function () { var a = $('btn-new-chat'); if (a) a.click(); });

        // 컨텍스트 버튼 → 기록 오버레이의 '컨텍스트' 필터 (FR-INP-04)
        var cb = $('btn-context');
        if (cb) cb.addEventListener('click', function () { if (window.openHistory) window.openHistory('context'); });

        var hb = $('btn-history');
        if (hb) hb.addEventListener('click', function () { if (window.openHistory) window.openHistory(); });

        // 탭 전환 훅 체이닝 — 미확인 해제(FR-TAB-03) + 핀 카운트/세션 강조 갱신
        var prev = window.__onPaneChange;
        window.__onPaneChange = function (pid) {
            if (prev) { try { prev(pid); } catch (e) { /* noop */ } }
            clearUnread(pid);
            syncPinCount();
            renderSessions();
            persistTabs();
        };

        syncPinCount();

        waitApi(function () {
            refreshSessions().then(restoreTabs);
            setInterval(refreshSessions, 20000);
        });
    });

    // chat.js 가 세션 상태를 알릴 때 쓰는 훅 (아래 chat.js 패치 참조)
    window.__mivisTabBusy = markBusy;
    window.__mivisTabUnread = markUnread;

})();
