/* bdi_tab.js — BDI 상태를 메인 UI 의 HTML 탭으로 연다(레거시 Tkinter BDI 창 대체).
 *
 * 보여주는 것:
 *   · Belief   — 대화에서 추출·영속한 '사용자 사실'(state_tracker.beliefs)
 *   · Desire   — 현재 사용자 모드(UserModeManager)
 *   · Intention— 가장 최근 발화 결정(UtteranceDecisionEngine 요청)
 *   · 처리 흐름 — 내가 보낸 메시지가 거친 단계(흐름도 시각화는 추후, 지금은 단계 리스트)
 *   · 실효 시스템 프롬프트 — 실제 LLM 에 가는 프롬프트(캐릭터 본문+belief 블록까지)
 *
 * 데이터:
 *   · 초기 로드 = bdi_get_state / bdi_get_last_trace (요청-응답 브리지)
 *   · 라이브 갱신 = Py→JS 푸시 window.bdiUpdate(state) (belief 추출/발화 결정 시 백엔드가 호출)
 *
 * 처리 흐름도: bdi_get_last_trace 의 단계 리스트를 위→아래 노드-화살표(renderTrace)로 렌더.
 *   DOM 박스로 그린다(WebGL 비활성, 메모 electron-webgl-disabled). 아코디언 숨김 중에도 크기 0
 *   버그가 없어 expand-redraw 훅이 불필요. 노드는 STAGES 순서 고정, 발생 단계만 활성 표시.
 *
 * settings_tab.js 의 탭 인프라(shell-tabs/activatePane)와 동일 패턴.
 */
(function () {
    'use strict';

    var BDI_PANE = 'pane-bdi';
    var TAB_LABEL = 'BDI 상태';
    var _tabCreated = false;
    var _cid = null;          // 현재 BDI 탭이 보고 있는 세션(null=활성). 무대 🧠 버튼이 pane 별로 넘긴다.
    var _returnPane = 'pane-shell';   // BDI 를 연 직전의 채팅 pane — '← 채팅' 으로 여기로 복귀.

    // ── 메모리(belief) 카드 편집 상태 ──
    // _facts: 화면이 들고 있는 작업본([{text,category,source}]). 저장 누르면 백엔드로 통째 전송.
    // 카테고리는 BDI 정합적(장기/단기/관계도/목표/에피소드). 'all'=필터 없음.
    var _facts = [];
    var _filter = 'all';
    var _memCid = null;       // 현재 메모리를 불러온 세션(저장 시 이 cid 로 보냄).
    var _dirty = false;       // 편집 중(저장 전) — 라이브 푸시가 작업본을 덮지 않게 가드.
    var CATS = [
        { key: 'long', label: '장기 기억' },
        { key: 'short', label: '단기 기억' },
        { key: 'relation', label: '관계도' },
        { key: 'goal', label: '목표' },
        { key: 'episode', label: '에피소드' },
    ];
    function catLabel(k) {
        for (var i = 0; i < CATS.length; i++) if (CATS[i].key === k) return CATS[i].label;
        return k;
    }

    // 처리 흐름 다이어그램 — app_parts/trace.py TRACE_STAGES 와 같은 순서/이름.
    // 노드는 항상 이 순서로 그리고, 이번 턴에 실제 발생한 단계만 활성 표시(나머지는 흐릿).
    //
    // ⚠ 좌표를 손으로 박지 않는다. 예전에는 LAYOUT 에 cx/cy 를 직접 적어서, 백엔드에
    //   단계를 추가해도 여기 한 줄을 빠뜨리면 **그 단계가 조용히 안 보였다** — 실제로
    //   first_token 과 tools 가 그렇게 사라져 있었다. 아래 MAIN/BRANCH 에 이름만 넣으면
    //   좌표와 화살표가 따라온다. (ORC-702 의 프런트 쪽 절반. 백엔드가 목록을 실어
    //   보내는 나머지 절반은 Phase 7.)
    var MAIN = ['receive', 'belief_load', 'intention_load', 'llm_call', 'first_token',
                'stream', 'tools', 'intention_advance', 'state_update_ai',
                'proactive_eval'];
    var BRANCH = { state_update_ai: ['belief_extract', 'belief_persist', 'reconsider'] };
    var DIAMOND = { proactive_eval: true };                                   // 분기 판단
    var LABELS = {
        receive: '메시지 수신',
        belief_load: '신념 불러오기',
        intention_load: '의도 확인',
        llm_call: 'LLM 호출',
        first_token: '첫 토큰',
        stream: '응답 스트리밍',
        tools: '도구 실행',
        intention_advance: '작업 진행',
        state_update_ai: '상태 기록',
        belief_extract: '신념 추출',
        belief_persist: '신념 저장',
        reconsider: '의도 재숙고',
        proactive_eval: '능동발화 판단',
    };
    // 데몬 스레드(비동기) 단계
    var ASYNC = { belief_extract: true, belief_persist: true, reconsider: true };

    // 흐름도 줌 — SVG 컨테이너 폭(px)을 배율로 조절(viewBox 고정이라 비율 유지하며 확대/축소).
    var FLOW_MIN = 240, FLOW_MAX = 900, FLOW_STEP = 80;
    var _flowZoom = 420;   // 기본 폭(px). '맞춤' 누르면 컨테이너 폭에 맞춤.

    function $(id) { return document.getElementById(id); }
    function api() { return (window.pywebview && window.pywebview.api) ? window.pywebview.api : null; }

    // pywebview 는 메서드가 늦게 붙을 수 있어(풀스크린) 함수로 붙을 때까지 폴링.
    function whenApiMethodReady(methodName, cb, tries) {
        tries = (tries == null) ? 50 : tries;   // 최대 5초
        var a = api();
        if (a && typeof a[methodName] === 'function') { cb(a); return; }
        if (tries <= 0) { setStatus('BDI API 못 불러옴', 'err'); return; }
        setTimeout(function () { whenApiMethodReady(methodName, cb, tries - 1); }, 100);
    }

    function setStatus(msg, kind) {
        var el = $('bdi-status');
        if (!el) return;
        el.textContent = msg || '';
        el.className = 'ed-status' + (kind ? ' ' + kind : '');
    }

    // ─── 탭 생성/활성화 (settings_tab.js 와 동일) ─────────────────────────────
    function ensureTab() {
        if (_tabCreated) return;
        var tabbar = $('shell-tabs');
        if (!tabbar) return;

        var tab = document.createElement('button');
        tab.className = 'shell-tab';
        tab.setAttribute('role', 'tab');
        tab.dataset.pane = BDI_PANE;
        tab.id = 'shell-tab-bdi';

        var label = document.createElement('span');
        label.className = 'tab-label';
        label.textContent = TAB_LABEL;
        var close = document.createElement('span');
        close.className = 'tab-close';
        close.textContent = '×';
        close.title = '닫기';
        tab.appendChild(label);
        tab.appendChild(close);
        tabbar.appendChild(tab);

        tab.addEventListener('click', function (ev) {
            if (ev.target === close) return;
            activate();
        });
        close.addEventListener('click', function (ev) {
            ev.stopPropagation();
            closeTab();
        });
        _tabCreated = true;
    }

    function activate() {
        if (window.activatePane) window.activatePane(BDI_PANE);
    }

    function closeTab() {
        var tab = $('shell-tab-bdi');
        var wasActive = tab && tab.classList.contains('active');
        if (tab && tab.parentNode) tab.parentNode.removeChild(tab);
        _tabCreated = false;
        // 닫을 때도 BDI 를 연 채팅 pane 으로 복귀(없으면 MAIN CHAT) — 입력창이 다시 보이게.
        if (wasActive && window.activatePane) {
            window.activatePane($(_returnPane) ? _returnPane : 'pane-shell');
        }
    }

    // ─── 렌더링 ──────────────────────────────────────────────────────────────
    function renderState(state) {
        state = state || {};
        // Belief(메모리) — 카드 UI 로. facts 는 [{text,category,source}] (백엔드가 정규화해 보냄).
        var beliefs = state.beliefs || {};
        var nextCid = state.conversation_id || _cid || null;
        // 편집 작업본은 **그 대화의 것**이다. 다른 대화의 상태가 들어왔는데 작업본을 남기면, 저장 대상(_memCid)만
        // 새 대화로 바뀌어 A 의 카드로 B 의 기억을 덮었다(되돌리기 없음 — 감사 실측). 옛 편집은 버리고 알린다.
        if (_dirty && _memCid && nextCid && nextCid !== _memCid) {
            _dirty = false;
            setStatus('다른 대화로 바뀌어, 저장하지 않은 기억 편집을 버렸습니다', 'warn');
        }
        _memCid = nextCid;
        // 라이브 푸시로 갱신될 때, 사용자가 편집 중인 작업본을 함부로 덮지 않는다:
        // 현재 화면 _facts 와 들어온 facts 가 다를 때만 새로 로드(초기/세션전환/실제 변경).
        var incoming = (beliefs.facts || []).map(function (f) {
            return { text: String(f.text || ''), category: f.category || 'long', source: f.source || 'ai' };
        });
        if (!_dirty) _facts = incoming;       // 편집 중이 아니면 최신으로 동기화
        renderMemory();
        var meta = $('bdi-beliefs-meta');
        if (meta) {
            meta.textContent = beliefs.updated_at
                ? ('갱신: ' + beliefs.updated_at + (beliefs.turn ? ' · ' + beliefs.turn + '턴' : ''))
                : '';
        }
        // Desire — 추출된 사용자 목표(items) + 모드. 목표가 핵심, 모드는 보조 표시.
        var dmode = $('bdi-mode');
        if (dmode) {
            var items = (state.desires && state.desires.items) || [];
            dmode.innerHTML = '';
            if (items.length) {
                items.forEach(function (d) {
                    var li = _mk('div', 'bdi-desire-item', '• ' + (d.text || ''));
                    dmode.appendChild(li);
                });
            } else {
                dmode.appendChild(_mk('div', 'bdi-empty', '아직 파악한 목표가 없습니다. 대화를 나누면 채워집니다.'));
            }
            // 모드는 작게 보조 표기
            dmode.appendChild(_mk('div', 'bdi-desire-mode', '모드: ' + (state.mode || '미설정')));
        }
        // Intention — AI 가 다음에 할 행동(action/reason) + 보조로 능동발화 결정(last_decision).
        var dec = $('bdi-decision');
        if (dec) {
            dec.innerHTML = '';
            // ① 표의 실제 의도들 — **이것이 프롬프트에 실제로 실리는 것**이다.
            //    아래 intent.action(KV)은 사후 추출이 매 턴 덮어쓰는 산문 한 줄이라
            //    진짜 추적 중인 작업과 다를 수 있다(실측으로 실제로 달랐다).
            var list = state.intentions || [];
            for (var li = 0; li < list.length; li++) {
                var it = list[li];
                var box = _mk('div', 'bdi-intent-item');
                var head = _mk('div', 'bdi-intent-action',
                    (it.status === 'active' ? '▶ ' : '⏸ ') + it.goal);
                box.appendChild(head);
                var meta = [it.id, it.status];
                if (it.source) meta.push('출처 ' + it.source);
                if (it.capability) meta.push('담당 ' + it.capability);
                if (it.miss_streak) meta.push('빗나감 ' + it.miss_streak);
                if (it.replan_count) meta.push('재계획 ' + it.replan_count);
                box.appendChild(_mk('div', 'bdi-intent-reason', meta.join(' · ')));
                if (it.done_when)
                    box.appendChild(_mk('div', 'bdi-intent-reason', '완료조건: ' + it.done_when));
                if (it.status_reason)
                    box.appendChild(_mk('div', 'bdi-intent-reason', '사유: ' + it.status_reason));
                // 무엇을 했는지 — breadcrumb 이 곧 작업 기록이다.
                for (var mi = 0; mi < (it.memory || []).length; mi++) {
                    var m = it.memory[mi];
                    box.appendChild(_mk('div', 'bdi-intent-mem',
                        '· ' + (m.tool ? '[' + m.tool + '] ' : '') + m.text));
                }
                dec.appendChild(box);
            }
            // ② 사후 추출(KV) — 표에 의도가 없을 때만 대체 표시한다.
            // 표에 **살아 있는** 의도가 있을 때만 KV 를 가린다. 사후추출(posthoc)·
            // 레거시 행은 재개도 진전도 못 하는 스냅샷이라, 그것 때문에 KV 줄까지
            // 사라지면 화면이 통째로 비어 보인다.
            var live = list.filter(function (x) {
                return x.source === 'tool' || x.source === 'manual';
            });
            var intent = live.length ? {} : (state.intention || {});
            if (intent.action) {
                var act = _mk('div', 'bdi-intent-action', '→ ' + intent.action);
                dec.appendChild(act);
                if (intent.reason) dec.appendChild(_mk('div', 'bdi-intent-reason', '근거: ' + intent.reason));
                if (intent.proactive) dec.appendChild(_mk('div', 'bdi-intent-proactive', '⚡ 먼저 말 걸 행동'));
            } else {
                dec.appendChild(_mk('div', 'bdi-empty', '아직 정해진 다음 행동이 없습니다. 대화를 나누면 채워집니다.'));
            }
            // 능동발화 결정(있으면 보조 표기)
            var d = state.last_decision;
            if (d) {
                var parts = [];
                if (d.trigger_type) parts.push('유형: ' + d.trigger_type);
                if (d.priority) parts.push('우선도: ' + d.priority);
                if (d.result) parts.push('결과: ' + d.result);
                var dd = _mk('div', 'bdi-intent-decision',
                    '능동발화: ' + parts.join(' · ') + (d.content ? ' — “' + d.content + '”' : ''));
                dec.appendChild(dd);
            }
            // 발화 게이트 집계 (§15.3). **감추지 않는다**(ORC-704) — intention 발화가
            // 기본 모드에서 100% 거부되고 있었는데 그 사실이 어디에도 안 보였다.
            var ps = state.proactive_stats;
            if (ps && (ps.allowed || ps.denied || ps.deferred)) {
                var line = '발화 게이트: 허용 ' + (ps.allowed || 0)
                         + ' · 거부 ' + (ps.denied || 0)
                         + ' · 지연 ' + (ps.deferred || 0)
                         + (ps.allow_rate != null ? ' (허용률 ' + Math.round(ps.allow_rate * 100) + '%)' : '');
                var el = _mk('div', 'bdi-intent-decision', line);
                // 요청이 있었는데 하나도 못 나갔으면 게이트가 과도하다는 신호다.
                if (ps.allowed === 0 && ps.denied > 0) el.className += ' is-warn';
                dec.appendChild(el);
                var why = [];
                for (var k in ps.counts) {
                    if (ps.counts.hasOwnProperty(k) && k.indexOf(':DENY') >= 0) {
                        why.push(k.replace(':DENY:', ' → ').replace(':DENY', ' → 거부')
                                 + ' ×' + ps.counts[k]);
                    }
                }
                if (why.length) {
                    dec.appendChild(_mk('div', 'bdi-intent-reason', '거부 사유: ' + why.join(', ')));
                }
            }
            renderMetrics(dec, state.bdi_metrics);
        }
        // 실효 프롬프트
        if ($('bdi-effective-prompt')) $('bdi-effective-prompt').value = state.effective_prompt || '';
    }

    /** §15.3 지표. **감추지 않는다**(ORC-704) — 임계를 넘으면 색으로 구분한다.
     *  숫자를 띄우는 것 자체가 목적이 아니라, **가정이 틀렸을 때 눈에 띄게** 하는 것이 목적이다. */
    function renderMetrics(host, m) {
        if (!host || !m || !m.total) return;
        var box = _mk('div', 'bdi-intent-decision');
        var bits = ['의도 ' + m.total + '건'];
        if (m.completion_rate != null) bits.push('완료율 ' + Math.round(m.completion_rate * 100) + '%');
        if (m.failure_rate != null) bits.push('실패율 ' + Math.round(m.failure_rate * 100) + '%');
        if (m.resumed) bits.push('재개 ' + m.resumed);
        box.textContent = '작업 지표: ' + bits.join(' · ');
        host.appendChild(box);

        // 완료를 **누가** 닫았나. sweeper 가 절반을 넘으면 §7.4 의 백스톱 가정이 틀린 것 —
        // 모델이 finish 를 안 부르고 있다는 뜻이라 도구 설명을 다시 써야 한다.
        var by = m.closed_by || {}, parts = [];
        for (var k in by) if (by.hasOwnProperty(k)) parts.push(k + ' ' + by[k]);
        if (parts.length) {
            var el = _mk('div', 'bdi-intent-reason', '완료 판정: ' + parts.join(', '));
            if (m.sweeper_share != null && m.sweeper_share > 0.5) {
                el.className += ' is-warn';
                el.textContent += '  ← sweeper 비중 과다(모델이 finish 를 안 부른다)';
            }
            host.appendChild(el);
        }
        // 유령 의도 — Phase 7 종료조건 1 이 0 이어야 한다고 못박은 값.
        if (m.ghost_active) {
            var g = _mk('div', 'bdi-intent-reason is-warn',
                        '24시간 넘게 방치된 활성 의도 ' + m.ghost_active + '건');
            host.appendChild(g);
        }
        // 해소 못 한 capability — 오타인지 '없는 기능 요청'인지가 여기서 갈린다.
        var un = m.capability_unresolved || {}, uns = [];
        for (var c in un) if (un.hasOwnProperty(c)) uns.push(c + ' ×' + un[c]);
        if (uns.length) {
            host.appendChild(_mk('div', 'bdi-intent-reason',
                                 '미지원 능력 요청: ' + uns.join(', ')));
        }
        if (m.replan_max > 3 || m.suspicious_advance_total > 0) {
            var w = [];
            if (m.replan_max > 3) w.push('재계획 최대 ' + m.replan_max + '회(쓰래싱?)');
            if (m.suspicious_advance_total) w.push('근거 없는 진행 ' + m.suspicious_advance_total);
            host.appendChild(_mk('div', 'bdi-intent-reason is-warn', w.join(' · ')));
        }
        if (m.sweeper_reopened) {
            host.appendChild(_mk('div', 'bdi-intent-reason is-warn',
                                 'sweeper 오판 복구 ' + m.sweeper_reopened + '건'));
        }
        if (m.last_sweep_at) {
            host.appendChild(_mk('div', 'bdi-intent-reason',
                                 '마지막 정리: ' + m.last_sweep_at));
        }
    }

    // ── 메모리(belief) 카드 렌더 + 편집/추가/삭제/저장 ──────────────────────────
    function _mk(tag, cls, text) {
        var e = document.createElement(tag);
        if (cls) e.className = cls;
        if (text != null) e.textContent = text;
        return e;
    }

    function renderMemory() {
        var box = $('bdi-beliefs');
        if (!box) return;
        box.innerHTML = '';

        // 카테고리 필터 칩(전체 + 각 카테고리). 개수도 함께 표시.
        var chips = _mk('div', 'mem-chips');
        var counts = { all: _facts.length };
        _facts.forEach(function (f) { counts[f.category] = (counts[f.category] || 0) + 1; });
        function chip(key, label) {
            var c = _mk('button', 'mem-chip' + (_filter === key ? ' active' : ''),
                        label + ' ' + (counts[key] || 0));
            c.addEventListener('click', function () { _filter = key; renderMemory(); });
            return c;
        }
        chips.appendChild(chip('all', '전체'));
        CATS.forEach(function (c) { chips.appendChild(chip(c.key, c.label)); });
        box.appendChild(chips);

        // 카드 목록(필터 적용). 인덱스는 _facts 기준으로 유지(편집/삭제 정확성).
        var list = _mk('div', 'mem-list');
        var shown = 0;
        _facts.forEach(function (f, idx) {
            if (_filter !== 'all' && f.category !== _filter) return;
            shown++;
            list.appendChild(memCard(f, idx));
        });
        if (!shown) {
            list.appendChild(_mk('div', 'bdi-empty',
                _facts.length ? '이 카테고리에 항목이 없습니다.'
                              : '아직 저장된 메모리가 없습니다. 대화로 쌓이거나 ＋추가로 직접 넣으세요.'));
        }
        box.appendChild(list);

        // 하단 액션(추가 / 저장). 저장은 dirty 일 때만 강조.
        var actions = _mk('div', 'mem-actions');
        var addBtn = _mk('button', 'mem-btn', '＋ 추가');
        addBtn.addEventListener('click', addMemory);
        var saveBtn = _mk('button', 'mem-btn mem-save' + (_dirty ? ' dirty' : ''),
                          _dirty ? '저장 *' : '저장');
        saveBtn.addEventListener('click', saveMemory);
        actions.appendChild(addBtn);
        actions.appendChild(saveBtn);
        box.appendChild(actions);
    }

    function memCard(f, idx) {
        var card = _mk('div', 'mem-card');

        // 카테고리 선택 + source 배지
        var head = _mk('div', 'mem-card-head');
        var sel = _mk('select', 'mem-cat');
        CATS.forEach(function (c) {
            var o = _mk('option', null, c.label); o.value = c.key;
            if (c.key === f.category) o.selected = true;
            sel.appendChild(o);
        });
        sel.addEventListener('change', function () {
            _facts[idx].category = sel.value; _dirty = true; renderMemory();
        });
        head.appendChild(sel);
        head.appendChild(_mk('span', 'mem-src ' + (f.source === 'manual' ? 'manual' : 'ai'),
                             f.source === 'manual' ? '직접' : 'AI'));
        var del = _mk('button', 'mem-del', '삭제');
        del.addEventListener('click', function () {
            _facts.splice(idx, 1); _dirty = true; renderMemory();
        });
        head.appendChild(del);
        card.appendChild(head);

        // 본문(편집 가능). blur 시 작업본에 반영.
        var ta = _mk('textarea', 'mem-text');
        ta.value = f.text;
        ta.rows = 2;
        ta.addEventListener('input', function () { _facts[idx].text = ta.value; _dirty = true; });
        card.appendChild(ta);
        return card;
    }

    function addMemory() {
        // 현재 필터가 특정 카테고리면 그 카테고리로, 아니면 long(장기) 기본.
        var cat = (_filter !== 'all') ? _filter : 'long';
        _facts.push({ text: '', category: cat, source: 'manual' });
        _dirty = true;
        renderMemory();
        // 새 카드의 textarea 에 포커스
        var tas = document.querySelectorAll('#bdi-beliefs .mem-text');
        if (tas.length) tas[tas.length - 1].focus();
    }

    function saveMemory() {
        var a = api();
        if (!a || !a.bdi_save_beliefs) { setStatus('저장 API 준비 중…', 'warn'); return; }
        // 빈 text 카드는 저장에서 제외(정리).
        var payload = _facts.filter(function (f) { return (f.text || '').trim(); })
                            .map(function (f) {
                                return { text: f.text.trim(), category: f.category, source: f.source };
                            });
        setStatus('저장 중…', '');
        a.bdi_save_beliefs(_memCid, payload).then(function (res) {
            if (!res || !res.ok) {
                setStatus('저장 실패: ' + ((res && res.error) || '알 수 없음'), 'err');
                return;
            }
            _dirty = false;
            // 백엔드가 정규화/source=manual 반영한 최종본으로 동기화.
            var b = res.beliefs || {};
            _facts = (b.facts || []).map(function (f) {
                return { text: String(f.text || ''), category: f.category || 'long', source: f.source || 'manual' };
            });
            renderMemory();
            setStatus('저장됨 ✓', 'ok');
        }).catch(function (e) { setStatus('저장 오류: ' + e, 'err'); });
    }

    var SVGNS = 'http://www.w3.org/2000/svg';

    // 흐름 레이아웃 — 세로 중앙 본선 + 비동기 belief 옆가지(우측). proactive_eval 은 분기 판단=마름모.
    // {stage, x, y, shape, branch}  좌표는 viewBox 단위. col 0=본선(중앙), col 1=우측 가지.
    var NODE_W = 116, NODE_H = 34, DIA = 42;
    var COL_MAIN = 100, COL_BRANCH = 250, ROW_H = 58, TOP = 18;
    function _row(i) { return TOP + i * ROW_H + NODE_H / 2; }

    // MAIN/BRANCH → 좌표·엣지. 여기가 유일한 배치 로직이다.
    var LAYOUT = [], EDGES = [], _maxRow = 0;
    (function buildFlow() {
        var byStage = {};
        MAIN.forEach(function (st, i) {
            var n = { stage: st, cx: COL_MAIN, cy: _row(i),
                      shape: DIAMOND[st] ? 'diamond' : 'box' };
            LAYOUT.push(n); byStage[st] = i;
            if (i > 0) EDGES.push({ from: MAIN[i - 1], to: st });
            if (i > _maxRow) _maxRow = i;
        });
        Object.keys(BRANCH).forEach(function (parent) {
            var base = byStage[parent];
            if (base == null) return;                    // 본선에 없는 부모는 무시
            var prev = parent;
            BRANCH[parent].forEach(function (st, k) {
                var r = base + k;
                LAYOUT.push({ stage: st, cx: COL_BRANCH, cy: _row(r), shape: 'box' });
                EDGES.push({ from: prev, to: st, branch: true });
                prev = st;
                if (r > _maxRow) _maxRow = r;
            });
        });
    })();
    var VIEW_W = 320, VIEW_H = TOP + (_maxRow + 1) * ROW_H + 8;

    function _el(name, attrs) {
        var e = document.createElementNS(SVGNS, name);
        for (var k in attrs) if (attrs.hasOwnProperty(k)) e.setAttribute(k, attrs[k]);
        return e;
    }
    function _nodeBox(n) {
        // 노드 중심에서 반-크기. 마름모는 별도.
        if (n.shape === 'diamond') return { cx: n.cx, cy: n.cy, hw: DIA / 2, hh: DIA / 2 };
        return { cx: n.cx, cy: n.cy, hw: NODE_W / 2, hh: NODE_H / 2 };
    }

    // 내가 보낸 메시지가 거친 처리 흐름을 SVG 플로우차트로 그린다(세로 본선+비동기 옆가지).
    // 발생한 단계만 활성색, 미발생은 흐릿. Canvas/WebGL 금지(메모)라 SVG.
    function renderTrace(trace) {
        var host = $('bdi-flow');
        if (!host) return;
        host.innerHTML = '';
        var steps = (trace && trace.steps) || [];
        if (!steps.length) {
            var empty = document.createElement('div');
            empty.className = 'bdi-empty';
            empty.textContent = '아직 처리된 턴이 없습니다.';
            host.appendChild(empty);
            return;
        }
        var byStage = {}, maxMs = 0;
        steps.forEach(function (s) {
            byStage[s.stage] = s;
            if (typeof s.ms === 'number' && s.ms > maxMs) maxMs = s.ms;
        });

        // 헤더(메시지 + 총 소요)
        var head = document.createElement('div');
        head.className = 'bdi-flow-head';
        var msg = (trace && trace.message) ? ('“' + trace.message + '”') : '';
        head.textContent = (msg ? msg + '  ·  ' : '') + '총 ' + maxMs + 'ms';
        host.appendChild(head);

        var byNode = {};
        LAYOUT.forEach(function (n) { byNode[n.stage] = n; });

        var svg = _el('svg', {
            'class': 'bdi-svg',
            viewBox: '0 0 ' + VIEW_W + ' ' + VIEW_H,
            preserveAspectRatio: 'xMidYMin meet',
        });
        // 화살촉 정의(활성/흐림 2종)
        var defs = _el('defs', {});
        defs.appendChild(_arrowMarker('bdi-arrow', 'var(--teal)'));
        defs.appendChild(_arrowMarker('bdi-arrow-dim', 'var(--text-dim)'));
        svg.appendChild(defs);

        // 1) 엣지 먼저(노드 아래 깔리게)
        EDGES.forEach(function (e) {
            var a = byNode[e.from], b = byNode[e.to];
            if (!a || !b) return;
            var active = !!(byStage[e.from] && byStage[e.to]);
            svg.appendChild(_edgePath(a, b, e.branch, active));
        });
        // 2) 노드
        LAYOUT.forEach(function (n) {
            var s = byStage[n.stage];
            svg.appendChild(_nodeGroup(n, s));
        });

        host.appendChild(svg);
        applyFlowZoom();   // 현재 줌 배율로 폭 적용
    }

    // 줌: SVG 컨테이너 폭을 _flowZoom(px)로. SVG 는 width:100%·height:auto 라 비율 유지하며 확대/축소.
    function applyFlowZoom() {
        var host = $('bdi-flow');
        if (host) host.style.width = _flowZoom + 'px';
        var lvl = $('bdi-zoom-level');
        if (lvl) lvl.textContent = Math.round(_flowZoom / VIEW_W * 100) + '%';
    }
    function flowZoomBy(delta) {
        _flowZoom = Math.max(FLOW_MIN, Math.min(FLOW_MAX, _flowZoom + delta));
        applyFlowZoom();
    }
    function flowZoomFit() {
        var sc = $('bdi-flow-scroll');
        if (sc && sc.clientWidth > 0) {
            _flowZoom = Math.max(FLOW_MIN, Math.min(FLOW_MAX, sc.clientWidth - 8));
        }
        applyFlowZoom();
    }

    function _arrowMarker(id, color) {
        var m = _el('marker', {
            id: id, markerWidth: 8, markerHeight: 8, refX: 6, refY: 3,
            orient: 'auto', markerUnits: 'userSpaceOnUse',
        });
        m.appendChild(_el('path', { d: 'M0,0 L6,3 L0,6 Z', fill: color }));
        return m;
    }

    // a→b 경로. branch=직각 엘보(옆으로 빠졌다 내려감), 아니면 수직 직선.
    function _edgePath(a, b, branch, active) {
        var ab = _nodeBox(a), bb = _nodeBox(b);
        var cls = 'bdi-edge' + (active ? '' : ' is-dim') + (branch ? ' is-branch' : '');
        var marker = active ? 'url(#bdi-arrow)' : 'url(#bdi-arrow-dim)';
        var d;
        if (branch && a.cy === b.cy) {
            // 같은 행에서 우측으로(엘보 아닌 직선): state_update_ai → belief_extract
            d = 'M ' + (ab.cx + ab.hw) + ',' + a.cy + ' L ' + (bb.cx - bb.hw - 2) + ',' + b.cy;
        } else {
            // 수직 본선 또는 가지 세로: 위 노드 아래 → 아래 노드 위
            d = 'M ' + a.cx + ',' + (ab.cy + ab.hh) + ' L ' + b.cx + ',' + (bb.cy - bb.hh - 2);
        }
        return _el('path', { 'class': cls, d: d, fill: 'none', 'marker-end': marker });
    }

    function _nodeGroup(n, s) {
        var active = !!s;
        var g = _el('g', {
            'class': 'bdi-gnode' + (active ? ' is-active' : ' is-skipped')
                     + (ASYNC[n.stage] ? ' is-async' : ''),
        });
        var t = document.createElementNS(SVGNS, 'title');
        t.textContent = s ? (s.summary || '') : '이 턴에서는 실행되지 않음';
        g.appendChild(t);

        if (n.shape === 'diamond') {
            var h = DIA / 2;
            g.appendChild(_el('polygon', {
                'class': 'bdi-shape',
                points: [n.cx, n.cy - h, n.cx + h, n.cy, n.cx, n.cy + h, n.cx - h, n.cy].join(' '),
            }));
        } else {
            g.appendChild(_el('rect', {
                'class': 'bdi-shape',
                x: n.cx - NODE_W / 2, y: n.cy - NODE_H / 2, width: NODE_W, height: NODE_H, rx: 5,
            }));
        }
        // 라벨(한국어) — 마름모는 박스보다 좁아 폰트 작게(전용 클래스)
        var lbl = _el('text', {
            'class': 'bdi-shape-label' + (n.shape === 'diamond' ? ' is-diamond' : ''),
            x: n.cx, y: n.cy - (n.shape === 'diamond' ? 0 : 3.5),
            'text-anchor': 'middle', 'dominant-baseline': 'middle',
        });
        lbl.textContent = LABELS[n.stage] || n.stage;
        g.appendChild(lbl);
        // ms(박스만, 라벨 아래)
        if (n.shape !== 'diamond') {
            var ms = _el('text', {
                'class': 'bdi-shape-ms', x: n.cx, y: n.cy + 8,
                'text-anchor': 'middle', 'dominant-baseline': 'middle',
            });
            ms.textContent = (s && typeof s.ms === 'number') ? (s.ms + 'ms') : '';
            g.appendChild(ms);
        }
        return g;
    }

    // ─── 로드 ────────────────────────────────────────────────────────────────
    // _cid 세션 기준으로 로드(null=백엔드 활성 세션). 무대 🧠 버튼이 그 탭의 cid 를 넘겨 둔다.
    function loadInitial() {
        setStatus('불러오는 중…', '');
        whenApiMethodReady('bdi_get_state', function (a) {
            a.bdi_get_state(_cid).then(function (res) {
                if (res && res.ok) { renderState(res.state); setStatus('', ''); }
                else setStatus('BDI 상태 로드 실패', 'err');
            }).catch(function () { setStatus('BDI 상태 로드 오류', 'err'); });
            if (a.bdi_get_last_trace) {
                a.bdi_get_last_trace(_cid).then(function (res) {
                    if (res && res.ok) renderTrace(res.trace);
                }).catch(function () { /* noop */ });
            }
        });
    }

    // Py→JS 푸시: 백엔드가 belief 추출/발화 결정 시 호출 → 라이브 갱신.
    // 백엔드는 활성 세션 변경만 푸시하고(_push_bdi_update), state.conversation_id 로 어느 세션인지 알린다.
    // BDI 탭이 보고 있는 세션(_cid)과 다르면 무시(다른 세션 BDI 를 이 탭에 덮어쓰지 않게).
    //   · _cid===null  → 활성/기본 세션을 보는 탭이라 어떤 푸시든 받는다(백엔드가 활성만 푸시).
    //   · _cid 지정    → 푸시 cid 와 일치할 때만 반영.
    window.bdiUpdate = function (state) {
        var pane = $(BDI_PANE);
        if (!pane || !pane.classList.contains('active')) return;   // 안 보이면 갱신 불필요(열 때 새로 로드)
        if (_cid != null && state && state.conversation_id && state.conversation_id !== _cid) return;
        // 기억 카드를 쓰는 중이면 지금은 다시 그리지 않는다 — 카드가 통째로 새로 만들어져 포커스·커서가 날아가고
        // 한글 조합이 끊겼다(감사). 저장·되돌리기 뒤에 탭을 다시 열면 새 상태가 온다.
        var ae = document.activeElement;
        var box = $('bdi-beliefs');
        if (box && ae && box.contains(ae) && (ae.tagName === 'TEXTAREA' || ae.tagName === 'INPUT')) return;
        try { renderState(state); } catch (e) { /* noop */ }
    };

    // ─── 외부 진입점 ─────────────────────────────────────────────────────────
    // cid: 이 BDI 탭이 볼 세션(null=활성). 무대 🧠 버튼이 그 탭의 cid 를 넘긴다.
    function openBdiTab(cid) {
        var next = (cid == null) ? null : cid;
        if (_dirty && next !== _cid) {
            // 다른 대화의 BDI 로 옮기면 지금 편집은 그 대화에 저장할 수 없다(renderState 주석).
            if (!confirm('저장하지 않은 기억 편집이 있습니다. 버리고 다른 대화의 BDI 를 볼까요?')) {
                ensureTab();
                activate();
                return;
            }
            _dirty = false;
        }
        _cid = next;
        // 돌아갈 채팅 pane = BDI 를 연 그 대화의 pane(없으면/기본은 MAIN CHAT).
        _returnPane = _cid ? ('pane-chat-' + _cid) : 'pane-shell';
        if (!$(_returnPane)) _returnPane = 'pane-shell';   // 그 탭이 닫혔으면 MAIN CHAT 으로
        ensureTab();
        updateTabLabel();
        activate();
        loadInitial();
    }
    window.openBdiTab = openBdiTab;

    // '← 채팅' — BDI 를 연 채팅 pane 으로 복귀(입력창도 다시 보임). 그 pane 이 사라졌으면 MAIN CHAT.
    function goBackToChat() {
        var target = $(_returnPane) ? _returnPane : 'pane-shell';
        if (window.activatePane) window.activatePane(target);
    }
    window.goBackToChat = goBackToChat;

    // 탭 라벨 — 어느 대화의 BDI 인지 표시(활성/기본은 그냥 'BDI').
    function updateTabLabel() {
        var lbl = document.querySelector('#shell-tab-bdi .tab-label');
        if (!lbl) return;
        // pane-chat-<cid> 탭의 라벨에서 대화 제목을 빌려 'BDI · 제목' 으로(없으면 'BDI').
        var title = '';
        if (_cid) {
            var srcTab = document.querySelector('.shell-tab[data-pane="pane-chat-' + _cid + '"] .tab-label');
            if (srcTab) title = srcTab.textContent || '';
        }
        lbl.textContent = title ? (TAB_LABEL + ' · ' + title) : TAB_LABEL;
    }

    // ─── 이벤트 바인딩 ─────────────────────────────────────────────────────────
    document.addEventListener('DOMContentLoaded', function () {
        if ($('bdi-refresh-btn')) $('bdi-refresh-btn').addEventListener('click', loadInitial);
        if ($('bdi-back-btn')) $('bdi-back-btn').addEventListener('click', goBackToChat);
        // 흐름도 확대/축소 버튼
        if ($('bdi-zoom-in')) $('bdi-zoom-in').addEventListener('click', function () { flowZoomBy(FLOW_STEP); });
        if ($('bdi-zoom-out')) $('bdi-zoom-out').addEventListener('click', function () { flowZoomBy(-FLOW_STEP); });
        if ($('bdi-zoom-fit')) $('bdi-zoom-fit').addEventListener('click', flowZoomFit);
        // 아코디언 토글은 settings_tab.js 가 document 전역(.settings-acc-head)으로 이미 바인딩하므로
        // 여기서 또 붙이지 않는다. (붙이면 같은 헤더에 두 핸들러가 발화해 서로 상쇄→안 펼쳐짐.)
    });
})();
