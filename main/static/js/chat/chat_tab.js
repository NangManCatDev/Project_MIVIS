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
 * (chat.js 리졸버가 .chat-area/.chat-scroll 등 클래스도 찾는다). 입력창은 복제하지 않는다(공유).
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
                             'vn-bdi-btn', 'thinking-indicator'];
            idToClass.forEach(function (oid) {
                var el = (stage.id === oid) ? stage : stage.querySelector('#' + oid);
                if (el) { el.removeAttribute('id'); el.classList.add(oid); }
            });
            // 비어있는 새 대화 영역으로 시작(복제된 기존 버블 제거).
            var area = stage.querySelector('.chat-area');
            if (area) area.innerHTML = '';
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
    // kind: 생략하면 보통 대화 탭(예전 그대로). 'call' 이면 통화 탭 —
    //   ① 통화 전용 스타일(shell-tab-call / pane-call)
    //   ② **포커스를 뺏지 않는다**. 전화는 내가 PC 앞에 없을 때 오는 것이고, 마침 앞에
    //      있었다면 보던 화면이 튀는 게 더 나쁘다. 탭과 미읽음 배지로만 알린다.
    window.openChatTab = function (cid, title, kind) {
        if (!cid) return false;
        var isCall = (kind === 'call');
        var pid = 'pane-chat-' + cid;
        if ($(pid)) {
            if (!isCall && window.activatePane) window.activatePane(pid);
            return false;
        }

        var panes = $('panes'), tabbar = $('shell-tabs');
        if (!panes || !tabbar) return;

        // pane
        var pane = buildChatPane(pid);
        if (isCall) {
            pane.classList.add('pane-call');
            buildCallHeader(pane, cid, title);
        }
        panes.appendChild(pane);
        // chat.js 세션 레코드에 pane 연결(버블이 자기 pane 에 머물도록)
        if (window._registerChatPane) window._registerChatPane(cid, pane);

        // shell-tab + 닫기(×)
        var tab = document.createElement('button');
        tab.className = isCall ? 'shell-tab shell-tab-call calling' : 'shell-tab';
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

        // 통화 탭은 활성화하지 않는다(위 주석). 대신 미읽음 배지를 미리 켜 눈에 띄게 한다 —
        // chat.js 의 tabUnread 는 답변이 도착해야 켜지는데, 전화가 왔다는 사실 자체가
        // 이미 알림 가치가 있다.
        if (isCall) {
            tab.classList.add('unread');
        } else if (window.activatePane) {
            window.activatePane(pid);
        }
        return true;   // 새 pane 생성됨
    };

    // ─── 통화 탭 전용 ────────────────────────────────────────────────────────

    function fmtElapsed(sec) {
        var m = Math.floor(sec / 60), s = sec % 60;
        return m + ':' + (s < 10 ? '0' : '') + s;
    }

    // 통화 pane 머리 — 시작 시각 / 경과 / 끊기.
    // 경과 시계는 pane 에 붙여 두고 통화가 끝나면 멈춘다. 끊기는 폰이 사라졌을 때
    // (배터리·지하철) PC 에서 정리하는 손잡이다.
    function buildCallHeader(pane, cid, title) {
        var h = document.createElement('div');
        h.className = 'call-header';

        var when = document.createElement('span');
        when.className = 'call-when';
        when.textContent = title || '통화';

        var el = document.createElement('span');
        el.className = 'call-elapsed';
        el.textContent = '0:00';

        var hang = document.createElement('button');
        hang.className = 'call-hangup';
        hang.type = 'button';
        hang.textContent = '끊기';
        hang.title = '이 통화를 끝낸다(대화는 남는다)';
        hang.addEventListener('click', function () {
            var a = api();
            if (!a || !a.call_hangup) return;
            hang.disabled = true;
            try { a.call_hangup(cid); } catch (e) { hang.disabled = false; }
        });

        h.appendChild(when);
        h.appendChild(el);
        h.appendChild(hang);
        pane.insertBefore(h, pane.firstChild);

        var t0 = Date.now();
        var timer = setInterval(function () {
            if (!document.body.contains(el)) { clearInterval(timer); return; }
            if (pane.classList.contains('call-ended')) { clearInterval(timer); return; }
            el.textContent = fmtElapsed(Math.floor((Date.now() - t0) / 1000));
        }, 1000);
        pane._callTimer = timer;
    }

    // 재생 삼각형 — 이모지 대신 라인아트(NFR-VIS-03). 셸 탭 아이콘과 같은 계열.
    var PLAY_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        + 'stroke-width="1.7" stroke-linejoin="round"><path d="M8 5.5v13l11-6.5-11-6.5Z"/></svg>';

    // 방금 만든 사용자 말풍선에 turn 을 달고 '원본 듣기'를 붙인다.
    //
    // 통화 말풍선의 글자는 내가 친 게 아니라 STT 가 받아적은 것이다. 틀렸을 때
    // 귀로 확인할 수 있어야 하고, 그게 폰이 원본 WAV 를 함께 올리는 이유다.
    window.tagCallTurn = function (cid, turnId) {
        var pane = $('pane-chat-' + cid);
        if (!pane || !turnId) return;
        var rows = pane.querySelectorAll('.chat-area .user-row');
        var row = rows[rows.length - 1];
        if (!row || row.dataset.turn) return;
        row.dataset.turn = turnId;

        var btn = document.createElement('button');
        btn.className = 'call-play';
        btn.type = 'button';
        btn.innerHTML = PLAY_SVG;
        btn.title = '받아적기 전 원본 듣기';
        btn.setAttribute('aria-label', '원본 음성 듣기');
        btn.addEventListener('click', function () {
            var a = api();
            if (!a || !a.call_audio) return;
            btn.classList.add('busy');
            Promise.resolve(a.call_audio(cid, turnId)).then(function (r) {
                btn.classList.remove('busy');
                if (!r || !r.ok) {
                    // 업로드가 아직 안 끝났거나 실패했다. 조용히 알리고 버튼은 남긴다.
                    btn.classList.add('missing');
                    btn.title = (r && r.error) || '원본 음성이 없습니다';
                    return;
                }
                btn.classList.remove('missing');
                new Audio('data:' + (r.mime || 'audio/wav') + ';base64,' + r.b64).play();
            }).catch(function () {
                btn.classList.remove('busy');
                btn.classList.add('missing');
            });
        });
        var wrap = row.querySelector('.bubble-wrap') || row;
        wrap.appendChild(btn);
    };

    // 통화 탭 상태 — 'ended' 면 맥동을 멈추고 통화 길이를 라벨에 남긴다.
    // (Python 쪽 CallSessionManager._push_tab_state 가 부른다.)
    window.setCallTabState = function (cid, state, seconds) {
        var tab = document.querySelector('.shell-tab[data-pane="pane-chat-' + cid + '"]');
        if (!tab) return;
        if (state === 'ended') {
            tab.classList.remove('calling');
            tab.classList.add('call-ended');
            var lbl = tab.querySelector('.tab-label');
            if (lbl && seconds > 0 && lbl.textContent.indexOf('·') < 0) {
                var m = Math.floor(seconds / 60), s = seconds % 60;
                lbl.textContent += ' · ' + (m ? m + '분 ' : '') + s + '초';
            }
        } else {
            tab.classList.add('calling');
            tab.classList.remove('call-ended');
        }
        var pane = document.getElementById('pane-chat-' + cid);
        if (pane) pane.classList.toggle('call-ended', state === 'ended');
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
