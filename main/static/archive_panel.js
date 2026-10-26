/* archive_panel.js — 기록 오버레이 (FR-HIS).
 *
 * 구 '대화 보관소' 모달을 설계서 §4.7 의 기록 오버레이로 교체한 것. 전체 화면 위에
 * 모달로 뜨고, 좌측은 검색·필터·날짜 그룹이 붙은 세션 목록, 우측은 제목 + 요약 + 전문이다.
 *
 *   FR-HIS-01  H / 헤더 버튼으로 진입, Esc 로 종료
 *   FR-HIS-02  좌측: 검색 + 필터(전체/열림/보관/컨텍스트) + 날짜 그룹
 *   FR-HIS-03  우측: 제목 + 자동 요약 + 전문
 *   FR-HIS-04  액션 4종: 이어서 대화 / 컨텍스트 토글 / 내보내기 / 삭제
 *   FR-HIS-05  컨텍스트 토글은 '활성 탭' 기준 (shell.js 의 MivisPins 가 탭별로 보관)
 *
 * 전문은 peek_conversation(읽기 전용)으로 가져온다 — reopen_conversation 은 보관을
 * 풀어버리므로 훑어보기용으로 쓰면 안 된다.
 */
(function () {
    'use strict';

    function api() { return (window.pywebview && window.pywebview.api) ? window.pywebview.api : null; }
    function $(id) { return document.getElementById(id); }
    function el(tag, cls, text) {
        var e = document.createElement(tag);
        if (cls) e.className = cls;
        if (text != null) e.textContent = text;
        return e;
    }
    function pins() { return window.MivisPins || null; }

    var _root = null;         // 오버레이 루트(지연 생성)
    var _list = [];           // list_conversations 결과
    var _defaultCid = null;
    var _sel = null;          // 선택된 대화 메타
    var _filter = 'all';      // all | open | archived | context
    var _query = '';
    var _cache = {};          // cid → messages (peek 결과 캐시, 검색에도 재사용)

    // ─── 시간 포맷 / 날짜 그룹 ───────────────────────────────────────────────
    function p2(n) { return (n < 10 ? '0' : '') + n; }
    function parse(iso) { var d = new Date(iso); return isNaN(d.getTime()) ? null : d; }

    function dayGroup(iso) {
        var d = parse(iso);
        if (!d) return '날짜 없음';
        var today = new Date(); today.setHours(0, 0, 0, 0);
        var t = new Date(d); t.setHours(0, 0, 0, 0);
        var diff = Math.round((today - t) / 86400000);
        if (diff <= 0) return '오늘';
        if (diff === 1) return '어제';
        if (diff < 7) return diff + '일 전';
        if (diff < 30) return '이번 달';
        return d.getFullYear() + '년 ' + (d.getMonth() + 1) + '월';
    }
    function fmtWhen(iso) {
        var d = parse(iso);
        if (!d) return '';
        return (d.getMonth() + 1) + '/' + d.getDate() + ' ' + p2(d.getHours()) + ':' + p2(d.getMinutes());
    }

    function tabOpen(cid) {
        if (cid && cid === _defaultCid) return true;      // MAIN 대화는 항상 열려 있다
        return !!$('pane-chat-' + cid);
    }

    // ─── 오버레이 DOM (1회 생성) ─────────────────────────────────────────────
    function ensureRoot() {
        if (_root) return _root;

        var root = el('div', 'hist');
        root.id = 'history-overlay';
        root.setAttribute('role', 'dialog');
        root.setAttribute('aria-modal', 'true');
        root.setAttribute('aria-label', '대화 기록');

        // ── 좌: 검색 + 필터 + 목록 ──
        var L = el('div', 'hsL');
        var q = el('input', 'hsQ');
        q.id = 'hist-q';
        q.type = 'search';
        q.placeholder = '제목·요약·대화 내용 검색…';
        q.autocomplete = 'off';
        q.addEventListener('input', function () { _query = q.value.trim().toLowerCase(); renderList(); });
        // Esc 는 전역 핸들러가 오버레이를 닫는다. 검색어가 있으면 먼저 지운다.
        q.addEventListener('keydown', function (ev) {
            if (ev.isComposing || ev.keyCode === 229) return;     // 한글 조합 중
            if (ev.key === 'Escape' && q.value) {
                ev.stopPropagation(); q.value = ''; _query = ''; renderList();
            }
        });

        var F = el('div', 'hsF');
        [['all', '전체'], ['open', '열림'], ['archived', '보관됨'], ['context', '컨텍스트']]
            .forEach(function (pair) {
                var b = el('button', null, pair[1]);
                b.type = 'button';
                b.dataset.f = pair[0];
                b.setAttribute('aria-pressed', pair[0] === 'all' ? 'true' : 'false');
                b.addEventListener('click', function () {
                    _filter = pair[0];
                    Array.prototype.forEach.call(F.children, function (x) {
                        x.setAttribute('aria-pressed', x.dataset.f === _filter ? 'true' : 'false');
                    });
                    renderList();
                });
                F.appendChild(b);
            });

        var ul = el('div', 'hsList');
        ul.id = 'hist-list';
        L.appendChild(q); L.appendChild(F); L.appendChild(ul);

        // ── 우: 제목 + 요약 + 전문 ──
        var R = el('div', 'hsR');
        var H = el('div', 'hsH');
        var h2 = el('h2', null, '대화를 선택하세요');
        var sm = el('span', 'sm', '');
        H.appendChild(h2); H.appendChild(sm);

        var A = el('div', 'hsA');
        var bResume = el('button', null, '이어서 대화'); bResume.type = 'button';
        var bCtx = el('button', null, '컨텍스트에 추가'); bCtx.type = 'button';
        var bExport = el('button', null, '내보내기'); bExport.type = 'button';
        var bDel = el('button', 'danger', '삭제'); bDel.type = 'button';
        [bResume, bCtx, bExport, bDel].forEach(function (b) { b.disabled = true; A.appendChild(b); });

        bResume.addEventListener('click', function () { if (_sel) resume(_sel); });
        bCtx.addEventListener('click', function () { if (_sel) toggleContext(_sel); });
        bExport.addEventListener('click', function () { if (_sel) exportMd(_sel); });
        bDel.addEventListener('click', function () { if (_sel) remove(_sel); });

        var B = el('div', 'hsB');
        B.id = 'hist-body';

        var X = el('button', 'hsX', '✕');
        X.type = 'button';
        X.title = '닫기 (Esc)';
        X.setAttribute('aria-label', '닫기');
        X.addEventListener('click', close);

        R.appendChild(H); R.appendChild(A); R.appendChild(B); R.appendChild(X);
        root.appendChild(L); root.appendChild(R);
        document.body.appendChild(root);

        _root = root;
        _root._ui = { h2: h2, sm: sm, body: B, list: ul, q: q, filters: F,
                      resume: bResume, ctx: bCtx, exp: bExport, del: bDel };
        return root;
    }

    // ─── 목록 ────────────────────────────────────────────────────────────────
    function matches(c) {
        if (_filter === 'open' && (c.archived || !tabOpen(c.id))) return false;
        if (_filter === 'archived' && !c.archived) return false;
        if (_filter === 'context') {
            var P = pins();
            if (!P || !P.has(c.id)) return false;
        }
        if (!_query) return true;

        var hay = [c.title || '', c.preview || ''].concat(c.belief_facts || []).join(' ').toLowerCase();
        if (hay.indexOf(_query) >= 0) return true;
        // 이미 열어본(캐시된) 대화는 전문까지 검색 대상 (FR-SES-11).
        var msgs = _cache[c.id];
        if (msgs) {
            for (var i = 0; i < msgs.length; i++) {
                if (String(msgs[i].content || '').toLowerCase().indexOf(_query) >= 0) return true;
            }
        }
        return false;
    }

    function renderList() {
        var ui = _root && _root._ui;
        if (!ui) return;
        var box = ui.list;
        box.textContent = '';

        var rows = _list.filter(matches);
        if (!rows.length) {
            box.appendChild(el('div', 'hs-empty',
                _query ? '“' + ui.q.value.trim() + '” 와 일치하는 대화가 없습니다' : '표시할 대화가 없습니다'));
            return;
        }

        // 최근 순 → 날짜 그룹
        rows.sort(function (a, b) { return String(b.updated_at || '').localeCompare(String(a.updated_at || '')); });
        var lastG = null;
        rows.forEach(function (c) {
            var g = dayGroup(c.updated_at);
            if (g !== lastG) {
                lastG = g;
                var gh = el('div', 'hsG');
                gh.appendChild(el('span', null, g));
                gh.appendChild(el('i'));
                box.appendChild(gh);
            }
            box.appendChild(rowOf(c));
        });
    }

    function rowOf(c) {
        var b = el('button', 'hsI');
        b.type = 'button';
        if (_sel && _sel.id === c.id) b.setAttribute('aria-current', 'true');
        b.appendChild(el('div', 't', c.title || '대화'));

        var m = el('div', 'm');
        if (c.id === _defaultCid) m.appendChild(el('span', null, 'MAIN'));
        m.appendChild(el('span', c.archived ? 'arch' : null, c.archived ? '보관됨' : '활성'));
        if (c.turn_count) m.appendChild(el('span', null, c.turn_count + '턴'));
        m.appendChild(el('span', null, fmtWhen(c.updated_at)));
        var P = pins();
        if (P && P.has(c.id)) m.appendChild(el('span', 'pinned', '컨텍스트'));
        b.appendChild(m);

        b.addEventListener('click', function () { select(c); });
        return b;
    }

    // ─── 상세 ────────────────────────────────────────────────────────────────
    function select(c) {
        _sel = c;
        var ui = _root._ui;
        ui.h2.textContent = c.title || '대화';
        ui.sm.textContent = [(c.archived ? '보관됨' : '활성'),
            (c.turn_count ? c.turn_count + '턴' : ''), fmtWhen(c.updated_at)]
            .filter(Boolean).join(' · ');

        // 액션 활성화 — MAIN/활성 대화는 백엔드가 삭제를 거부하므로 버튼도 잠근다.
        ui.resume.disabled = false;
        ui.ctx.disabled = false;
        ui.exp.disabled = false;
        ui.del.disabled = (c.id === _defaultCid);
        syncCtxButton();

        renderList();   // 선택 하이라이트
        renderDetail(c);
    }

    function syncCtxButton() {
        var ui = _root._ui, P = pins();
        if (!_sel || !P) return;
        var on = P.has(_sel.id);
        ui.ctx.textContent = on ? '컨텍스트에서 빼기' : '컨텍스트에 추가';
        ui.ctx.classList.toggle('on', on);
    }

    function renderDetail(c) {
        var body = _root._ui.body;
        body.textContent = '';

        // ── 자동 요약 (FR-SES-10) ──
        // 요약 파이프라인이 아직 없어 백엔드는 첫 사용자 메시지(preview)와 belief 사실만
        // 준다. 없는 요약을 지어내지 않고 '요약 대기'로 표시한다.
        var s = el('div', 'hsS');
        s.appendChild(el('b', null, '요약'));
        var facts = c.belief_facts || [];
        if (c.preview || facts.length) {
            if (c.preview) s.appendChild(el('div', null, '“' + c.preview + '”'));
            if (facts.length) {
                var more = (c.belief_count && c.belief_count > facts.length)
                    ? ' 외 ' + (c.belief_count - facts.length) + '건' : '';
                s.appendChild(el('div', null, '파악한 정보: ' + facts.join(' · ') + more));
            }
        } else {
            s.appendChild(el('div', null, '요약 대기'));
        }
        body.appendChild(s);

        // ── 전문 ──
        var hold = el('div', 'hs-empty', '전문을 불러오는 중…');
        body.appendChild(hold);

        function paint(msgs) {
            if (_sel !== c) return;                 // 그 사이 다른 대화를 골랐으면 버린다
            if (hold.parentNode) hold.remove();
            if (!msgs || !msgs.length) {
                body.appendChild(el('div', 'hs-empty', '기록된 메시지가 없습니다'));
                return;
            }
            msgs.forEach(function (m) {
                var isUser = m.role === 'user';
                var row = el('div', 'hsMsg ' + (isUser ? 'user' : 'mivis'));
                row.appendChild(el('span', 'who', isUser ? (window.userLabel ? window.userLabel() : '나') : ((window.vn && window.vn.charName) || 'MIVIS')));
                var what = el('div', 'what');
                // chat.js 의 formatMessage 는 DOMPurify 정화를 거친 HTML 을 돌려준다.
                if (window.formatMessage) what.innerHTML = window.formatMessage(m.content);
                else what.textContent = m.content;
                row.appendChild(what);
                body.appendChild(row);
            });
        }

        if (_cache[c.id]) { paint(_cache[c.id]); return; }
        var a = api();
        if (!a || !a.peek_conversation) {
            hold.textContent = '전문을 불러올 수 없습니다 (백엔드 미연결)';
            return;
        }
        a.peek_conversation(c.id).then(function (res) {
            if (!res || !res.ok) { hold.textContent = (res && res.error) || '전문을 불러오지 못했습니다'; return; }
            _cache[c.id] = res.messages || [];
            paint(_cache[c.id]);
        }).catch(function () { hold.textContent = '전문을 불러오지 못했습니다'; });
    }

    // ─── 액션 4종 (FR-HIS-04) ────────────────────────────────────────────────
    function resume(c) {
        if (window.openSessionById) window.openSessionById(c.id);
        close();
    }

    // FR-HIS-05: 토글 대상은 '활성 탭'. MivisPins 가 탭(cid)별로 따로 보관한다.
    function toggleContext(c) {
        var P = pins();
        if (!P) return;
        P.toggle(c.id);
        syncCtxButton();
        renderList();
    }

    function exportMd(c) {
        function build(msgs) {
            var out = ['# ' + (c.title || '대화'), ''];
            if (c.updated_at) out.push('- 최근 갱신: ' + c.updated_at);
            if (c.turn_count) out.push('- 턴 수: ' + c.turn_count);
            out.push('', '---', '');
            (msgs || []).forEach(function (m) {
                out.push('**' + (m.role === 'user' ? (window.userLabel ? window.userLabel() : '나') : 'MIVIS') + '**' +
                    (m.ts ? ' _(' + m.ts + ')_' : ''), '', String(m.content || ''), '');
            });
            var blob = new Blob([out.join('\n')], { type: 'text/markdown;charset=utf-8' });
            var url = URL.createObjectURL(blob);
            var a = document.createElement('a');
            a.href = url;
            a.download = (c.title || '대화').replace(/[\\/:*?"<>|]/g, '_') + '.md';
            document.body.appendChild(a);
            a.click();
            a.remove();
            setTimeout(function () { URL.revokeObjectURL(url); }, 2000);
        }
        if (_cache[c.id]) { build(_cache[c.id]); return; }
        var api_ = api();
        if (!api_ || !api_.peek_conversation) return;
        api_.peek_conversation(c.id).then(function (res) {
            if (res && res.ok) { _cache[c.id] = res.messages || []; build(_cache[c.id]); }
        }).catch(function () { /* noop */ });
    }

    // FR-SES-05: 삭제는 기록 오버레이에서만 + 확인 다이얼로그
    function remove(c) {
        if (!window.confirm('“' + (c.title || '대화') +
            '” 을(를) 완전히 삭제할까요?\n대화 내용과 학습된 정보(belief)가 모두 사라지며 복구할 수 없습니다.')) return;
        var a = api();
        if (!a || !a.delete_conversation) return;
        a.delete_conversation(c.id).then(function (res) {
            if (!res || !res.ok) { window.alert((res && res.error) || '삭제할 수 없습니다.'); return; }
            delete _cache[c.id];
            _sel = null;
            var ui = _root._ui;
            ui.h2.textContent = '대화를 선택하세요';
            ui.sm.textContent = '';
            ui.body.textContent = '';
            [ui.resume, ui.ctx, ui.exp, ui.del].forEach(function (b) { b.disabled = true; });
            refresh();
        }).catch(function () { /* noop */ });
    }

    // ─── 새로고침 ────────────────────────────────────────────────────────────
    function refresh() {
        var a = api();
        var ui = _root._ui;
        if (!a || !a.list_conversations) {
            ui.list.textContent = '';
            ui.list.appendChild(el('div', 'hs-empty', '백엔드에 연결할 수 없습니다'));
            return;
        }
        a.list_conversations(true).then(function (res) {
            var fresh = (res && res.conversations) || [];
            // 그 사이 대화가 이어졌으면(updated_at 이 바뀜) 전문 캐시를 버린다 — 예전엔 지울 때 말고는 비우지 않아
            // 다시 열면 새 메시지가 빠진 옛 전문이 나왔고, 내보내기·전문 검색도 옛 내용이었다(감사).
            var was = {};
            _list.forEach(function (c) { was[c.id] = c.updated_at; });
            fresh.forEach(function (c) { if (_cache[c.id] && was[c.id] !== c.updated_at) delete _cache[c.id]; });
            _list = fresh;
            _defaultCid = (res && res.default_cid) || null;
            renderList();
            if (window.refreshSessionPanel) window.refreshSessionPanel();
        }).catch(function () {
            ui.list.textContent = '';
            ui.list.appendChild(el('div', 'hs-empty', '목록을 불러오지 못했습니다'));
        });
    }

    // ─── 열기 / 닫기 (FR-HIS-01) ─────────────────────────────────────────────
    function open(filter) {
        ensureRoot();
        if (filter) {
            _filter = filter;
            Array.prototype.forEach.call(_root._ui.filters.children, function (x) {
                x.setAttribute('aria-pressed', x.dataset.f === _filter ? 'true' : 'false');
            });
        }
        document.body.dataset.hist = '1';
        refresh();
        setTimeout(function () { try { _root._ui.q.focus(); } catch (e) { /* noop */ } }, 0);
    }
    function close() {
        if (!_root) return;
        document.body.dataset.hist = '0';
        // 포커스를 오버레이 안에 남기지 않는다(닫힌 요소에 포커스가 남으면 키 입력이 샌다).
        var input = document.getElementById('chat-input');
        if (input && !document.body.classList.contains('pane-no-input')) {
            try { input.focus({ preventScroll: true }); } catch (e) { /* noop */ }
        }
    }

    window.openHistory = open;
    window.closeHistory = close;
    // 구 이름 유지 — apps.js 의 '보관소' 타일(action:'openArchive')이 그대로 동작한다.
    window.openArchive = function () { open(); };
    window.closeArchive = close;

})();
