/* chat_tab.js — 멀티세션 채팅 탭.
 *
 * 각 대화(conversation) = 하나의 탭 = 하나의 pane(#pane-chat-<cid>). 본문(채팅 영역)은
 * pane 별로 독립이고, 입력창(#input-area)·캐릭터 무대(#vn-char)는 공유한다.
 *
 * - 새 대화(+): create_conversation → openChatTab(새 cid)
 * - 탭 클릭: activatePane → __onPaneChange → set_active_conversation(cid)  (활성 세션 동기화)
 * - 탭 닫기(×): archive_conversation(cid)  — 삭제가 아니라 보관(이벤트/belief 보존). MAIN CHAT 은 닫기 없음.
 *
 * pane 은 #pane-shell 의 무대 서브구조를 복제하되, id 충돌을 피해 내부 id 를 동일 클래스로 바꾼다
 * (chat.js 리졸버가 .chat-area/.vn-log-body 등 클래스도 찾는다). 입력창은 복제하지 않는다(공유).
 */
(function () {
    'use strict';

    function $(id) { return document.getElementById(id); }
    function api() { return (window.pywebview && window.pywebview.api) ? window.pywebview.api : null; }

    var _seq = 0;

    // #pane-shell 의 무대(#vn-stage)만 복제해 새 pane 으로. 내부 id → 클래스로 치환(중복 id 방지).
    function buildChatPane(pid) {
        var src = $('pane-shell');
        var pane = document.createElement('div');
        pane.className = 'pane';
        pane.id = pid;
        var srcStage = src ? src.querySelector('#vn-stage') : null;
        if (srcStage) {
            var stage = srcStage.cloneNode(true);
            // 복제본 내부의 고유 id 를 같은 클래스로 바꿔 충돌 제거(원본 pane-shell 만 id 유지).
            var idToClass = ['vn-stage', 'chat-scroll', 'chat-area', 'vn-char',
                             'vn-bdi-btn', 'vn-log-toggle', 'vn-log-panel', 'vn-log-close', 'vn-log-body',
                             'thinking-indicator'];
            idToClass.forEach(function (oid) {
                var el = (stage.id === oid) ? stage : stage.querySelector('#' + oid);
                if (el) { el.removeAttribute('id'); el.classList.add(oid); }
            });
            // 비어있는 새 대화 영역으로 시작(복제된 기존 버블 제거).
            var area = stage.querySelector('.chat-area');
            if (area) area.innerHTML = '';
            var logBody = stage.querySelector('.vn-log-body');
            if (logBody) logBody.innerHTML = '';
            pane.appendChild(stage);
        } else {
            // 폴백: 최소 구조
            var sc = document.createElement('div'); sc.className = 'chat-scroll';
            var ca = document.createElement('div'); ca.className = 'chat-area'; ca.setAttribute('role', 'log');
            sc.appendChild(ca); pane.appendChild(sc);
        }
        return pane;
    }

    // 대화 탭 열기(없으면 생성). 이미 있으면 그냥 활성화.
    // 반환: 새 pane 을 만들었으면 true, 기존 것을 재사용했으면 false
    // (보관소 복원이 새 pane 에만 버블을 그리도록 신호로 사용).
    window.openChatTab = function (cid, title) {
        if (!cid) return false;
        var pid = 'pane-chat-' + cid;
        if ($(pid)) { if (window.activatePane) window.activatePane(pid); return false; }

        var panes = $('panes'), tabbar = $('shell-tabs');
        if (!panes || !tabbar) return;

        // pane
        var pane = buildChatPane(pid);
        panes.appendChild(pane);
        // chat.js 세션 레코드에 pane 연결(버블이 자기 pane 에 머물도록)
        if (window._registerChatPane) window._registerChatPane(cid, pane);

        // shell-tab + 닫기(×)
        var tab = document.createElement('button');
        tab.className = 'shell-tab';
        tab.setAttribute('role', 'tab');
        tab.dataset.pane = pid;
        var label = document.createElement('span');
        label.className = 'tab-label';
        label.textContent = title || '새 대화';
        var close = document.createElement('span');
        close.className = 'tab-close';
        close.textContent = '×';
        close.title = '닫기(보관)';
        tab.appendChild(label);
        tab.appendChild(close);
        // + 버튼 앞에 삽입(있으면), 없으면 끝에
        var addBtn = $('btn-new-chat');
        if (addBtn) tabbar.insertBefore(tab, addBtn); else tabbar.appendChild(tab);

        tab.addEventListener('click', function (ev) {
            if (ev.target === close) return;
            if (window.activatePane) window.activatePane(pid);
        });
        close.addEventListener('click', function (ev) {
            ev.stopPropagation();
            closeChatTab(cid, pid, tab, pane);
        });

        if (window.activatePane) window.activatePane(pid);
        return true;   // 새 pane 생성됨
    };

    // 탭 닫기 = 보관(archive). 삭제 아님 — 대화/belief 는 DB 에 남고 보관소에서 다시 열 수 있다.
    function closeChatTab(cid, pid, tab, pane) {
        var a = api();
        if (a && a.archive_conversation) {
            try { a.archive_conversation(cid); } catch (e) { /* noop */ }
        }
        var wasActive = tab.classList.contains('active');
        if (tab.parentNode) tab.parentNode.removeChild(tab);
        if (pane.parentNode) pane.parentNode.removeChild(pane);
        if (window._dropChatSession) window._dropChatSession(cid);
        if (wasActive && window.activatePane) window.activatePane('pane-shell');
    }

    // 새 대화(+) — 백엔드에서 cid 발급 후 탭 연다.
    function newConversation() {
        var a = api();
        if (!a || !a.create_conversation) return;
        try {
            a.create_conversation('새 대화').then(function (res) {
                if (res && res.ok && res.id) window.openChatTab(res.id, res.title || '새 대화');
            }).catch(function () { /* noop */ });
        } catch (e) { /* noop */ }
    }

    // ─── 이벤트 바인딩 ─────────────────────────────────────────────────────────
    document.addEventListener('DOMContentLoaded', function () {
        // 새 대화(+) 버튼 바인딩
        if ($('btn-new-chat')) $('btn-new-chat').addEventListener('click', newConversation);

        // activatePane 훅 체이닝 — 포그라운드 탭이 채팅이면 백엔드 활성 세션을 따라가게.
        var _prev = window.__onPaneChange;
        window.__onPaneChange = function (pid) {
            if (_prev) { try { _prev(pid); } catch (e) { /* noop */ } }
            if (window._setActivePaneId) window._setActivePaneId(pid);   // chat.js _activePaneId 동기화
            // 공유 입력창은 채팅 페인(pane-shell / pane-chat-*)에서만 보이고, 그 외(설정/BDI/편집기/
            // 브라우저/터미널)에선 body.pane-no-input 으로 숨긴다(EDU 모드는 body.mode-edu 가 별도 처리).
            var _isChat = (pid === 'pane-shell' || pid.indexOf('pane-chat-') === 0);
            document.body.classList.toggle('pane-no-input', !_isChat);
            if (_isChat) {
                var cid = (pid === 'pane-shell') ? null : pid.slice('pane-chat-'.length);
                var a = api();
                if (a && a.set_active_conversation) {
                    try { a.set_active_conversation(cid); } catch (e) { /* noop */ }
                }
            }
        };
    });
})();
