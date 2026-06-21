/* archive_panel.js — 대화 보관소(오버레이 모달).
 *
 * APPS 의 '보관소' 타일(apps.js, action:'openArchive') → window.openArchive() 로 연다.
 * list_conversations(include_archived=true) 로 전체 대화를 받아 활성/보관 두 묶음으로 보여준다.
 *
 * - 활성 대화 행 클릭/[열기] → 이미 탭이 있으면 활성화, 없으면 openChatTab(복원 포함).
 * - 보관 대화 [다시 열기] → reopen_conversation(보관 해제 + 세션 복구) → openChatTab + 버블 렌더.
 * - [삭제] → 확인 후 delete_conversation(완전 삭제, 복구 불가). 활성/기본 대화는 백엔드가 거부.
 *
 * 모달은 한 개만 존재(다시 열면 재사용). 채팅 pane/탭은 chat_tab.js 가 관리.
 */
(function () {
    'use strict';

    function api() { return (window.pywebview && window.pywebview.api) ? window.pywebview.api : null; }
    var MAIN_CID = window.MAIN_CID || 'main';

    var _overlay = null;     // 모달 루트(지연 생성)
    var _listEl = null;      // 목록 컨테이너
    var _defaultCid = null;  // MAIN CHAT(pane-shell)에 묶인 대화 — 새 탭 만들지 않고 전환만.

    // ─── ISO → 'M/D HH:MM' (목록 표시용). 실패 시 원문 일부. ─────────────────────
    function fmtWhen(iso) {
        if (!iso) return '';
        var d = new Date(iso);
        if (isNaN(d.getTime())) return String(iso).slice(0, 16);
        function p(n) { return (n < 10 ? '0' : '') + n; }
        return (d.getMonth() + 1) + '/' + d.getDate() + ' ' + p(d.getHours()) + ':' + p(d.getMinutes());
    }

    // 해당 대화 탭이 이미 열려 있나? (chat_tab.js 의 pane id 규칙)
    function tabOpen(cid) { return !!document.getElementById('pane-chat-' + cid); }

    // ─── 모달 DOM(1회 생성) ──────────────────────────────────────────────────────
    function ensureOverlay() {
        if (_overlay) return _overlay;
        var ov = document.createElement('div');
        ov.id = 'archive-overlay';
        ov.className = 'archive-overlay hidden';

        var modal = document.createElement('div');
        modal.className = 'archive-modal';

        var head = document.createElement('div');
        head.className = 'archive-head';
        var title = document.createElement('span');
        title.className = 'archive-title';
        title.textContent = '🗂  대화 보관소';
        var close = document.createElement('button');
        close.className = 'archive-close';
        close.textContent = '×';
        close.title = '닫기';
        close.addEventListener('click', closeArchive);
        head.appendChild(title);
        head.appendChild(close);

        _listEl = document.createElement('div');
        _listEl.className = 'archive-list';

        modal.appendChild(head);
        modal.appendChild(_listEl);
        ov.appendChild(modal);

        // 배경(모달 바깥) 클릭 → 닫기
        ov.addEventListener('click', function (ev) { if (ev.target === ov) closeArchive(); });

        document.body.appendChild(ov);
        _overlay = ov;
        return ov;
    }

    // ─── 한 대화 행 ──────────────────────────────────────────────────────────────
    function makeRow(c) {
        var isDefault = (c.id === _defaultCid);
        var row = document.createElement('div');
        row.className = 'archive-row' + (c.archived ? ' archived' : ' active');

        var main = document.createElement('div');
        main.className = 'archive-row-main';

        // 제목(+ MAIN CHAT 배지). 제목 영역은 인라인 이름 변경으로 교체될 수 있다.
        var name = document.createElement('div');
        name.className = 'archive-row-title';
        name.textContent = c.title || '대화';
        if (isDefault) {
            var badge = document.createElement('span');
            badge.className = 'archive-badge';
            badge.textContent = 'MAIN';
            name.appendChild(document.createTextNode(' '));
            name.appendChild(badge);
        }

        // 메타: 상태 · 턴 수 · 갱신시각
        var meta = document.createElement('div');
        meta.className = 'archive-row-meta';
        var bits = [c.archived ? '보관됨' : '활성'];
        if (c.turn_count) bits.push(c.turn_count + '턴');
        bits.push(fmtWhen(c.updated_at));
        meta.textContent = bits.join(' · ');

        main.appendChild(name);
        main.appendChild(meta);

        // 요약/미리보기 — 첫 사용자 메시지(주제 단서) + belief 사실(파악된 것).
        if (c.preview) {
            var pv = document.createElement('div');
            pv.className = 'archive-row-preview';
            pv.textContent = '“' + c.preview + '”';
            main.appendChild(pv);
        }
        var facts = c.belief_facts || [];
        if (facts.length) {
            var bf = document.createElement('div');
            bf.className = 'archive-row-beliefs';
            var more = (c.belief_count && c.belief_count > facts.length)
                ? (' +' + (c.belief_count - facts.length)) : '';
            bf.textContent = '🧠 ' + facts.join(' · ') + more;
            main.appendChild(bf);
        }

        var actions = document.createElement('div');
        actions.className = 'archive-row-actions';

        var openBtn = document.createElement('button');
        openBtn.className = 'archive-btn';
        openBtn.textContent = c.archived ? '다시 열기'
            : (isDefault ? 'MAIN 으로' : (tabOpen(c.id) ? '전환' : '열기'));
        openBtn.addEventListener('click', function (ev) {
            ev.stopPropagation();
            openConversation(c);
        });
        actions.appendChild(openBtn);

        // 이름 변경(✎) — MAIN 포함 모든 대화 허용(MAIN 은 배지로 식별되므로 이름은 자유).
        var renameBtn = document.createElement('button');
        renameBtn.className = 'archive-btn';
        renameBtn.textContent = '✎ 이름';
        renameBtn.title = '이름 변경';
        renameBtn.addEventListener('click', function (ev) {
            ev.stopPropagation();
            startRename(c, name, row);
        });
        actions.appendChild(renameBtn);

        // 삭제 — MAIN CHAT(기본) 대화는 삭제 불가(빈 화면 방지, 백엔드도 거부) → 버튼 숨김.
        if (!isDefault) {
            var delBtn = document.createElement('button');
            delBtn.className = 'archive-btn danger';
            delBtn.textContent = '삭제';
            delBtn.addEventListener('click', function (ev) {
                ev.stopPropagation();
                deleteConversation(c, row);
            });
            actions.appendChild(delBtn);
        }

        row.appendChild(main);
        row.appendChild(actions);
        // 행 본문 클릭 = 열기(버튼/입력 편집 중 제외)
        main.addEventListener('click', function (ev) {
            if (row.classList.contains('renaming')) return;
            openConversation(c);
        });
        return row;
    }

    // 인라인 이름 변경 — 제목을 input 으로 바꾸고 Enter/blur 저장, Esc 취소.
    // 한글 IME 주의: 조합(composition) 중에는 Enter 가 '글자 확정'용이라 가로채면 안 되고,
    // 조합 도중 blur(알탭/한영전환)로 닫으면 조합 중간 글자가 저장돼 깨진다. composing 플래그로 방어.
    function startRename(c, nameEl, row) {
        if (row.classList.contains('renaming')) return;
        row.classList.add('renaming');
        var input = document.createElement('input');
        input.type = 'text';
        input.className = 'archive-rename-input';
        input.value = c.title || '';
        input.maxLength = 80;
        nameEl.style.display = 'none';
        nameEl.parentNode.insertBefore(input, nameEl);
        // 포커스만(자동 select 제거 — 일부 IME 에서 첫 조합이 씹히는 원인이 됨). 끝으로 커서.
        input.focus();
        try { var n = input.value.length; input.setSelectionRange(n, n); } catch (e) { /* noop */ }

        var done = false;
        var composing = false;     // IME 조합 진행 중?
        var blurPending = false;    // blur 가 떴는데 아직 닫지 못함(조합 끝나면 닫는다)
        function finish(save) {
            if (done) return; done = true;
            var newTitle = input.value.trim();
            if (input.parentNode) input.parentNode.removeChild(input);
            nameEl.style.display = '';
            row.classList.remove('renaming');
            if (save && newTitle && newTitle !== (c.title || '')) {
                commitRename(c, newTitle, nameEl);
            }
        }
        input.addEventListener('compositionstart', function () { composing = true; });
        input.addEventListener('compositionend', function () {
            composing = false;
            // 조합 중 blur(알탭/한영전환)로 미뤄둔 닫기가 있으면 이제 닫는다.
            if (blurPending) { blurPending = false; finish(true); }
        });
        input.addEventListener('keydown', function (ev) {
            // 조합 중 Enter/Esc 는 IME 가 먹어야 함(글자 확정/조합 취소) — finish 로 가로채지 않고 양보.
            // 단 조합 중이라도 전역 Esc 핸들러로 새서 모달이 닫히지 않게 전파만 막는다.
            if (composing || ev.isComposing || ev.keyCode === 229) {
                if (ev.key === 'Escape' || ev.key === 'Process') ev.stopPropagation();
                return;
            }
            // stopPropagation: Esc 가 문서 전역 핸들러까지 가서 보관소 모달을 통째로 닫지 않게.
            if (ev.key === 'Enter') { ev.preventDefault(); ev.stopPropagation(); finish(true); }
            else if (ev.key === 'Escape') { ev.preventDefault(); ev.stopPropagation(); finish(false); }
        });
        // blur 저장 — 조합 중 blur 면 중간값 저장을 피해 미뤘다가, 조합이 끝나면(또는 타임아웃 백스톱)
        // 반드시 닫는다. (Windows/Chromium 에서 조합 포기 시 compositionend 가 안 뜰 수 있어 stuck 방지.)
        input.addEventListener('blur', function () {
            blurPending = true;
            setTimeout(function () {
                if (blurPending) { blurPending = false; composing = false; finish(true); }
            }, 0);
        });
        // 입력 클릭이 행-열기로 새지 않게.
        input.addEventListener('click', function (ev) { ev.stopPropagation(); });
    }

    function commitRename(c, newTitle, nameEl) {
        var a = api();
        if (!a || !a.rename_conversation) return;
        a.rename_conversation(c.id, newTitle).then(function (res) {
            if (res && res.ok) {
                c.title = res.title || newTitle;
                // 제목 갱신 — rename 대상은 기본 대화가 아니라 배지 없음(자식=텍스트노드 1개).
                // 안전하게: 첫 자식이 텍스트노드면 그 값만, 아니면 통째로 textContent.
                var fc = nameEl.firstChild;
                if (fc && fc.nodeType === 3) { fc.nodeValue = c.title; }
                else { nameEl.textContent = c.title; }
                // 열린 탭 라벨도 동기화.
                var tabLbl = document.querySelector('.shell-tab[data-pane="pane-chat-' + c.id + '"] .tab-label');
                if (tabLbl) tabLbl.textContent = c.title;
            } else {
                window.alert((res && res.error) || '이름을 바꿀 수 없습니다.');
            }
        }).catch(function () { /* noop */ });
    }

    // 활성 대화 열기 / 보관 대화 다시 열기.
    function openConversation(c) {
        // 기본 대화(MAIN CHAT) → 새 탭이 아니라 pane-shell 로 전환.
        if (c.id === _defaultCid && !c.archived) {
            if (window.activatePane) window.activatePane('pane-shell');
            closeArchive();
            return;
        }
        if (c.archived) {
            var a = api();
            if (!a || !a.reopen_conversation) return;
            a.reopen_conversation(c.id).then(function (res) {
                if (!res || !res.ok) { return; }
                // 새 pane 을 만든 경우에만 복원 렌더(이미 열린 탭이면 중복 방지).
                var created = window.openChatTab ? window.openChatTab(res.id, res.title) : false;
                if (created && window.renderRestoredMessages) {
                    window.renderRestoredMessages(res.id, res.messages);
                }
                closeArchive();
            }).catch(function () { /* noop */ });
        } else {
            // 활성 대화: 이미 탭이 있으면 활성화, 없으면 열고 메시지 복원.
            if (tabOpen(c.id)) {
                if (window.activatePane) window.activatePane('pane-chat-' + c.id);
                closeArchive();
                return;
            }
            var a2 = api();
            if (a2 && a2.reopen_conversation) {
                a2.reopen_conversation(c.id).then(function (res) {
                    if (!res || !res.ok) return;
                    var created = window.openChatTab ? window.openChatTab(res.id, res.title) : false;
                    if (created && window.renderRestoredMessages) {
                        window.renderRestoredMessages(res.id, res.messages);
                    }
                    closeArchive();
                }).catch(function () { /* noop */ });
            }
        }
    }

    function deleteConversation(c, row) {
        if (!window.confirm('"' + (c.title || '대화') + '" 을(를) 완전히 삭제할까요?\n대화 내용과 학습된 정보(belief)가 모두 사라지며 복구할 수 없습니다.')) {
            return;
        }
        var a = api();
        if (!a || !a.delete_conversation) return;
        a.delete_conversation(c.id).then(function (res) {
            if (res && res.ok) {
                if (row && row.parentNode) row.parentNode.removeChild(row);
                refresh();   // 묶음 헤더 카운트 갱신
            } else {
                window.alert((res && res.error) || '삭제할 수 없습니다.');
            }
        }).catch(function () { /* noop */ });
    }

    // ─── 목록 새로고침 ────────────────────────────────────────────────────────────
    function refresh() {
        if (!_listEl) return;
        var a = api();
        if (!a || !a.list_conversations) {
            _listEl.innerHTML = '<div class="archive-empty">백엔드에 연결할 수 없습니다.</div>';
            return;
        }
        _listEl.innerHTML = '<div class="archive-empty">불러오는 중…</div>';
        a.list_conversations(true).then(function (res) {
            var list = (res && res.conversations) || [];
            _defaultCid = (res && res.default_cid) || null;
            _listEl.innerHTML = '';
            if (!list.length) {
                _listEl.innerHTML = '<div class="archive-empty">대화가 없습니다.</div>';
                return;
            }
            var active = list.filter(function (c) { return !c.archived; });
            var archived = list.filter(function (c) { return c.archived; });
            if (active.length) {
                _listEl.appendChild(section('활성 대화 (' + active.length + ')'));
                active.forEach(function (c) { _listEl.appendChild(makeRow(c)); });
            }
            if (archived.length) {
                _listEl.appendChild(section('보관된 대화 (' + archived.length + ')'));
                archived.forEach(function (c) { _listEl.appendChild(makeRow(c)); });
            }
        }).catch(function () {
            _listEl.innerHTML = '<div class="archive-empty">목록을 불러오지 못했습니다.</div>';
        });
    }

    function section(label) {
        var h = document.createElement('div');
        h.className = 'archive-section';
        h.textContent = label;
        return h;
    }

    // ─── 공개 API ────────────────────────────────────────────────────────────────
    window.openArchive = function () {
        ensureOverlay();
        _overlay.classList.remove('hidden');
        refresh();
    };
    function closeArchive() {
        if (_overlay) _overlay.classList.add('hidden');
    }
    window.closeArchive = closeArchive;

    // ESC 로 닫기
    document.addEventListener('keydown', function (ev) {
        if (ev.key === 'Escape' && _overlay && !_overlay.classList.contains('hidden')) {
            closeArchive();
        }
    });
})();
