/**
 * MIVIS — 대화 패널 4탭 + 세션 선택기 (FR-CHT-01/02, FR-KG, FR-WT)
 *
 * 설계서 §3.4: 대화 / 지식 / 작업실 / 도구. 입력창은 **대화 탭에서만** 보인다.
 *
 * ── 이 모듈이 건드리지 않는 것 ──
 * 셸 탭 인프라(#shell-tabs / #panes / window.activatePane)는 다른 층이다. 저쪽은
 * "열린 문서·앱", 이쪽은 "대화 패널 안의 뷰"다. 그래서 여기서는 #panes 를 통째로
 * 보이거나 숨길 뿐, 그 안의 pane 전환에는 손대지 않는다.
 *
 * 세션 목록도 마찬가지다. shell.js 의 renderSessions() 가 #session-list 를 채우는데,
 * 그 요소를 패널에서 팝오버 안으로 **자리만 옮겼다**. 선택자가 그대로라 shell.js 는
 * 무수정으로 동작한다.
 *
 * ── 상태 채널 ──
 * body[data-cview] = chat | know | work | tool. CSS 가 이 값으로 입력창과 뷰를 토글한다.
 * 셸 탭이 대화가 아닐 때(body.pane-no-input)는 4탭 자체를 숨긴다 — 설정 화면 위에
 * 대화 탭이 떠 있으면 무엇을 가리키는지 알 수 없다.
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

    var VIEWS = ['chat', 'know', 'work', 'tool'];
    var cur = 'chat';

    // ════════════════════ 뷰 전환 ════════════════════

    function setView(name) {
        if (VIEWS.indexOf(name) === -1) name = 'chat';
        cur = name;
        document.body.setAttribute('data-cview', name);

        var tabs = document.querySelectorAll('#chat-vtabs .vtab');
        Array.prototype.forEach.call(tabs, function (b) {
            b.setAttribute('aria-selected', String(b.getAttribute('data-view') === name));
        });

        // #panes 는 숨기지 않는다 — 그 안에 캐릭터(#vn-char)가 있고, FR-STG-08 이
        // "앱 뷰 표시 시 캐릭터 슬롯 유지"를 요구한다. 뷰는 대화 열에만 겹친다(CSS .vw).
        ['know', 'work', 'tool'].forEach(function (v) {
            var box = $('view-' + v);
            if (box) box.hidden = (v !== name);
        });

        // 탭에 들어올 때 내용을 채운다 — 항상 갱신하면 안 보는 탭까지 계속 그린다.
        if (name === 'work') renderWork();
        if (name === 'tool') renderTools();
    }
    window.setChatView = setView;

    function initTabs() {
        var strip = $('chat-vtabs');
        if (!strip) return;
        strip.addEventListener('click', function (e) {
            var b = e.target.closest ? e.target.closest('.vtab') : null;
            // window.setChatView 를 거친다 — 다른 모듈(memory_graph 의 '지식' 탭 로드)이 그걸 감싸 두는데, 지역
            // setView 를 바로 부르면 그 감싼 일이 안 돌아 빈 그래프가 새로고침 전까지 남았다(감사).
            if (b && b.getAttribute('data-view')) window.setChatView(b.getAttribute('data-view'));
        });
        // 좌우 화살표로 탭 이동 (NFR-A11Y: 키보드만으로 전 기능 도달)
        strip.addEventListener('keydown', function (e) {
            if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
            var i = VIEWS.indexOf(cur);
            var next = VIEWS[(i + (e.key === 'ArrowRight' ? 1 : VIEWS.length - 1)) % VIEWS.length];
            window.setChatView(next);
            var b = strip.querySelector('.vtab[data-view="' + next + '"]');
            if (b) b.focus();
            e.preventDefault();
        });
        setView('chat');
    }

    // ════════════════════ 세션 선택기 (FR-CHT-02) ════════════════════

    function closePop() {
        var pop = $('ses-pop'), btn = $('ses-btn');
        if (pop) pop.hidden = true;
        if (btn) btn.setAttribute('aria-expanded', 'false');
    }

    function initSessionPicker() {
        var btn = $('ses-btn'), pop = $('ses-pop');
        if (!btn || !pop) return;

        btn.addEventListener('click', function (e) {
            e.stopPropagation();
            var open = pop.hidden;
            pop.hidden = !open;
            btn.setAttribute('aria-expanded', String(open));
            // 목록을 지금 다시 받는다(shell.js 가 refreshSessionPanel 로 내보낸다 — 예전 이름은 아무도 정의하지
            // 않아 최대 20초 묵은 목록이 보였다).
            if (open && window.refreshSessionPanel) {
                try { window.refreshSessionPanel(); } catch (err) { /* noop */ }
            }
        });
        // 목록에서 세션을 고르면 shell.js 가 탭을 열어 준다 — 우리는 팝오버만 닫는다.
        pop.addEventListener('click', function (e) {
            if (e.target.closest && e.target.closest('.ses')) closePop();
        });
        document.addEventListener('click', function (e) {
            if (pop.hidden) return;
            if (!pop.contains(e.target) && e.target !== btn && !btn.contains(e.target)) closePop();
        });
        document.addEventListener('keydown', function (e) {
            if (e.key === 'Escape' && !pop.hidden) { closePop(); btn.focus(); }
        });

        syncLabel();
    }

    /** 버튼 라벨 = 현재 세션 제목 + 턴 수. shell.js 가 채운 목록에서 읽는다. */
    function syncLabel() {
        var t = $('ses-btn-title'), n = $('ses-btn-turns');
        if (!t) return;
        var row = document.querySelector('#session-list .ses[aria-current="true"]');
        var title = row ? (row.querySelector('.t2') || {}).textContent : null;
        t.textContent = (title || '메인 대화').trim();
        if (n) {
            var meta = row ? (row.querySelector('.m2') || {}).textContent : '';
            var m = /(\d+)/.exec(meta || '');
            n.textContent = m ? (m[1] + '턴') : '—';
        }
    }
    window.MivisSyncSessionLabel = syncLabel;

    // 목록이 다시 그려지면 라벨도 따라간다. shell.js 를 고치지 않고 관측으로 잇는다.
    function watchSessionList() {
        var box = $('session-list');
        if (!box || !window.MutationObserver) return;
        new MutationObserver(syncLabel).observe(box, { childList: true, subtree: true });
    }

    // ════════════════════ 작업실 (FR-WT-01) ════════════════════

    /** 열린 탭 = 셸 탭 스트립의 현재 상태. 별도 저장소 없이 화면의 사실을 그대로 읽는다. */
    function renderWork() {
        var box = $('work-tabs'), cnt = $('work-tab-count');
        if (!box) return;
        var tabs = document.querySelectorAll('#shell-tabs .shell-tab');
        if (cnt) cnt.textContent = tabs.length + '개';
        box.textContent = '';
        if (!tabs.length) {
            box.appendChild(el('div', 'empty', '열린 탭이 없습니다'));
            return;
        }
        Array.prototype.forEach.call(tabs, function (t) {
            var pid = t.getAttribute('data-pane');
            var b = el('button', 'kc');
            b.type = 'button';
            var lab = t.querySelector('.tab-label');
            b.appendChild(el('span', 'kc-t', (lab ? lab.textContent : pid) || pid));
            var state = t.classList.contains('busy') ? '실행 중'
                      : t.classList.contains('unread') ? '읽지 않은 응답'
                      : t.classList.contains('active') ? '보는 중' : '열림';
            b.appendChild(el('span', 'kc-s', state));
            if (t.classList.contains('active')) b.setAttribute('aria-current', 'true');
            b.addEventListener('click', function () {
                if (typeof window.activatePane === 'function' && pid) window.activatePane(pid);
                setView('chat');
            });
            box.appendChild(b);
        });
    }
    window.MivisRenderWork = renderWork;

    // ════════════════════ 도구 (FR-WT-02/03) ════════════════════

    // 렌더러가 **실제로 확인할 수 있는** 연결만 검사한다. 브리지에 그 메서드가 있으면
    // 연결됨, 없으면 미연결이다. 목록을 지어내지 않는다(P-2).
    var TOOLS = [
        { k: 'sys_stats',        n: '시스템 지표',   d: 'Electron · systeminformation' },
        { k: 'fs_list',          n: '파일 탐색',     d: '읽기 화이트리스트' },
        { k: 'term_exec',        n: '터미널',        d: 'PowerShell 세션' },
        { k: 'browser_navigate', n: '인앱 브라우저', d: 'Electron webview' },
        { k: 'on_send_message',  n: '대화 전송',     d: 'LLM 백엔드' },
        { k: 'tts_models',       n: 'TTS 모델 전환', d: '엔진 서버 모델 목록 브리지' },
        { k: 'usage_list',       n: '사용 기록',     d: 'SQLite frecency' },
        { k: 'get_config',       n: '설정',          d: 'config.json' }
    ];

    function renderTools() {
        var box = $('tool-list'), cnt = $('tool-count');
        if (!box) return;
        var a = api();
        var on = 0;
        box.textContent = '';
        TOOLS.forEach(function (t) {
            var live = !!(a && typeof a[t.k] === 'function');
            if (live) on++;
            var row = el('div', 'kc' + (live ? '' : ' off'));
            row.appendChild(el('span', 'kc-t', t.n));
            row.appendChild(el('span', 'kc-d', t.d));
            // 색 단독 금지 — 텍스트를 함께 쓴다 (P-3)
            row.appendChild(el('span', 'kc-s', live ? '연결됨' : '미연결'));
            box.appendChild(row);
        });
        if (cnt) cnt.textContent = on + ' / ' + TOOLS.length;
    }

    // ════════════════════ 초기화 ════════════════════

    document.addEventListener('DOMContentLoaded', function () {
        initTabs();
        initSessionPicker();
        watchSessionList();

        // 셸 탭이 바뀌면(설정·브라우저 등) 대화 뷰로 되돌린다 — 그쪽 화면 위에
        // '지식' 탭이 선택된 채로 남아 있으면 무엇을 보고 있는지 알 수 없다.
        var prev = window.__onPaneChange;
        window.__onPaneChange = function (pid) {
            if (typeof prev === 'function') { try { prev(pid); } catch (e) { /* noop */ } }
            if (cur !== 'chat') setView('chat');
            syncLabel();
            if (document.body.getAttribute('data-cview') === 'work') renderWork();
        };
    });
})();
