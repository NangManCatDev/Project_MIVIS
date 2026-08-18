/**
 * MIVIS — Health (운동·식단 일지)
 *
 * 빠른 도구 타일을 누르면 새 탭이 열린다. **날짜별 일지**다 — 날짜 하나를 고르면 그날의
 * 모든 기록이 한 장에 나온다. 기본은 오늘.
 *
 * 탭 골격은 `char_create_tab.js:14-75` 와 같은 형태다(pane 은 index.html 에 정적으로 있고
 * 여기서는 탭 버튼만 만든다). `apps.js` 는 손대지 않는다 — 타일이 이미 등록돼 있다.
 *
 * ⚠ **여기서 throw 하면 흔적 없이 먹통이 된다.** `apps.js` 의 launchApp 은
 *   `try { fn(); } catch (e) {}` 로 예외를 삼킨다. 사용자에게는 '눌러도 아무 일 없는 버튼'
 *   으로만 보인다. 그래서 진입점을 통째로 감싸고 실패를 알림으로 내보낸다.
 */
'use strict';

(function () {

    var PANE = 'pane-health';
    var TAB_LABEL = 'Health';
    var _tabCreated = false;
    var _day = null;            // 'YYYY-MM-DD' — 지금 보고 있는 날
    var _kind = 'exercise';     // 추가 폼에서 고른 종류
    var _busy = false;

    var DOW = ['일', '월', '화', '수', '목', '금', '토'];

    // 종류별 폼 정의. 라벨·단위·placeholder 가 한 곳에 모여 있어야 추가할 때 한 군데만 본다.
    var KINDS = {
        exercise: {
            label: '운동', unit: '분', amountLabel: '시간',
            title: { label: '종목', ph: '달리기' },
            extra: 'intensity',
        },
        meal: {
            label: '식단', unit: '인분', amountLabel: '양',
            title: { label: '음식', ph: '김치찌개' },
            extra: 'slot',
        },
        body:  { label: '체중', unit: 'kg', amountLabel: '체중', title: null, extra: 'fat' },
        sleep: { label: '수면', unit: '시간', amountLabel: '잔 시간', title: null, extra: null },
        water: { label: '물',  unit: 'L',   amountLabel: '마신 양', title: null, extra: null },
    };
    var SLOTS = [['breakfast', '아침'], ['lunch', '점심'], ['dinner', '저녁'], ['snack', '간식']];
    var INTENSITY = [['easy', '가볍게'], ['normal', '보통'], ['hard', '힘들게']];

    function $(id) { return document.getElementById(id); }
    function api() { return (window.pywebview && window.pywebview.api) ? window.pywebview.api : null; }
    function esc(s) {
        return String(s == null ? '' : s).replace(/[&<>"]/g, function (c) {
            return ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c];
        });
    }
    // 한글 조합 중에는 확정하지 않는다 — 없으면 '김치찌개' 조합 중 Enter 가 두 건을 만든다.
    function composing(e) { return e.isComposing || e.keyCode === 229; }

    // pywebview 는 api 객체가 먼저 뜨고 메서드는 잠깐 뒤에 함수로 붙는다(특히 풀스크린).
    // 객체 유무가 아니라 **그 메서드가 함수인지**를 폴링해야 빈손 로드를 막는다.
    function whenApiMethodReady(name, cb, tries) {
        tries = (tries == null) ? 50 : tries;
        var a = api();
        if (a && typeof a[name] === 'function') { cb(a); return; }
        if (tries <= 0) { setStatus('Health API 를 불러오지 못했습니다', 'err'); return; }
        setTimeout(function () { whenApiMethodReady(name, cb, tries - 1); }, 100);
    }

    function setStatus(msg, kind) {
        var el = $('hl-status');
        if (!el) return;
        el.textContent = msg || '';
        el.className = 'ed-status' + (kind ? ' ' + kind : '');
    }

    // ── 날짜 ────────────────────────────────────────────────────────────────
    function todayKey() {
        var d = new Date();
        return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0')
             + '-' + String(d.getDate()).padStart(2, '0');
    }
    function shiftDay(key, delta) {
        var p = String(key).split('-');
        var d = new Date(+p[0], +p[1] - 1, +p[2]);
        d.setDate(d.getDate() + delta);
        return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0')
             + '-' + String(d.getDate()).padStart(2, '0');
    }
    function labelDay(key) {
        var p = String(key).split('-');
        var d = new Date(+p[0], +p[1] - 1, +p[2]);
        var s = p[0] + '.' + p[1] + '.' + p[2] + ' (' + DOW[d.getDay()] + ')';
        if (key === todayKey()) return s + ' · 오늘';
        return s;
    }
    function fmtTime(iso) {
        var t = String(iso || '').split('T')[1] || '';
        return t.slice(0, 5) || '--:--';
    }

    // ── 숫자 표기 ───────────────────────────────────────────────────────────
    // 라틴 단위는 숫자+공백(`72.4 kg`), 한글 조수사는 붙여쓰기(`32분`). 저장소 규칙과 같다.
    function unitJoin(v, unit) {
        if (v == null) return '—';
        var n = (Math.round(v * 10) / 10);
        var s = (n % 1 === 0) ? String(n) : n.toFixed(1);
        return /^[a-zA-Z]/.test(unit) ? (s + ' ' + unit) : (s + unit);
    }

    // ── 탭 생성/활성화 (char_create_tab.js 와 같은 골격) ─────────────────────
    function ensureTab() {
        if (_tabCreated) return;
        var tabbar = $('shell-tabs');
        if (!tabbar) return;
        var tab = document.createElement('button');
        tab.className = 'shell-tab';
        tab.setAttribute('role', 'tab');
        tab.dataset.pane = PANE;
        tab.id = 'shell-tab-health';
        var label = document.createElement('span');
        label.className = 'tab-label';
        label.textContent = TAB_LABEL;
        var close = document.createElement('span');
        close.className = 'tab-close';
        close.textContent = '×';
        close.title = '닫기';
        tab.appendChild(label); tab.appendChild(close);
        tabbar.appendChild(tab);
        tab.addEventListener('click', function (ev) { if (ev.target === close) return; activate(); });
        close.addEventListener('click', function (ev) { ev.stopPropagation(); closeTab(); });
        _tabCreated = true;
    }
    function activate() { if (window.activatePane) window.activatePane(PANE); }
    function closeTab() {
        var tab = $('shell-tab-health');
        var wasActive = tab && tab.classList.contains('active');
        if (tab && tab.parentNode) tab.parentNode.removeChild(tab);
        _tabCreated = false;
        if (wasActive && window.activatePane) window.activatePane('pane-shell');
    }

    // ── 추가 폼 ─────────────────────────────────────────────────────────────
    function renderForm() {
        var box = $('hl-form');
        if (!box) return;
        var k = KINDS[_kind] || KINDS.exercise;
        var h = '';
        if (k.title) {
            h += '<label class="settings-field"><span class="settings-label">' + esc(k.title.label)
               + '</span><input type="text" id="hl-title" class="settings-input" placeholder="'
               + esc(k.title.ph) + '"></label>';
        }
        h += '<label class="settings-field"><span class="settings-label">' + esc(k.amountLabel)
           + '</span><input type="number" id="hl-amount" class="settings-input" step="0.1" min="0"'
           + ' placeholder="' + esc(k.unit) + '"></label>';

        if (k.extra === 'slot') {
            h += segRow('hl-slot', '끼니', SLOTS, 'lunch');
            h += '<label class="settings-field"><span class="settings-label">칼로리</span>'
               + '<input type="number" id="hl-kcal" class="settings-input" min="0"'
               + ' placeholder="비워 두면 AI 가 추정합니다"></label>';
        } else if (k.extra === 'intensity') {
            h += segRow('hl-intensity', '강도', INTENSITY, 'normal');
            h += '<label class="settings-field"><span class="settings-label">소모 칼로리</span>'
               + '<input type="number" id="hl-kcal" class="settings-input" min="0"'
               + ' placeholder="비워 두면 AI 가 추정합니다"></label>';
        } else if (k.extra === 'fat') {
            h += '<label class="settings-field"><span class="settings-label">체지방률</span>'
               + '<input type="number" id="hl-fat" class="settings-input" step="0.1" min="0"'
               + ' placeholder="% (선택)"></label>';
        }
        h += '<label class="settings-field"><span class="settings-label">메모</span>'
           + '<input type="text" id="hl-note" class="settings-input" placeholder="선택"></label>';
        box.innerHTML = h;

        // Enter 로 저장 — 조합 중에는 무시한다.
        Array.prototype.forEach.call(box.querySelectorAll('input'), function (inp) {
            inp.addEventListener('keydown', function (e) {
                if (composing(e)) return;
                if (e.key === 'Enter') { e.preventDefault(); save(); }
            });
        });
        bindSeg(box);
    }
    function segRow(id, label, pairs, def) {
        var s = '<div class="settings-field"><span class="settings-label">' + esc(label)
              + '</span><div class="fseg" id="' + id + '" role="group">';
        pairs.forEach(function (p) {
            s += '<button type="button" data-v="' + p[0] + '" aria-pressed="'
               + (p[0] === def ? 'true' : 'false') + '">' + esc(p[1]) + '</button>';
        });
        return s + '</div></div>';
    }
    function bindSeg(root) {
        Array.prototype.forEach.call(root.querySelectorAll('.fseg'), function (seg) {
            seg.addEventListener('click', function (ev) {
                var b = ev.target.closest ? ev.target.closest('button[data-v]') : null;
                if (!b || !seg.contains(b)) return;
                Array.prototype.forEach.call(seg.querySelectorAll('button'), function (x) {
                    x.setAttribute('aria-pressed', String(x === b));
                });
            });
        });
    }
    function segValue(id, def) {
        var seg = $(id);
        if (!seg) return def;
        var on = seg.querySelector('button[aria-pressed="true"]');
        return on ? on.dataset.v : def;
    }

    // ── 저장 ────────────────────────────────────────────────────────────────
    function save() {
        if (_busy) return;
        var a = api();
        if (!a || typeof a.health_add !== 'function') { setStatus('저장할 수 없습니다', 'err'); return; }
        var k = KINDS[_kind] || KINDS.exercise;
        var amountEl = $('hl-amount');
        var amount = amountEl && amountEl.value !== '' ? Number(amountEl.value) : null;
        if (amount == null || !isFinite(amount)) {
            setStatus(k.amountLabel + '을(를) 적어 주세요', 'warn');
            if (amountEl) amountEl.focus();
            return;
        }
        var title = ($('hl-title') || {}).value || '';
        var kcalEl = $('hl-kcal');
        var kcal = kcalEl && kcalEl.value !== '' ? Number(kcalEl.value) : null;
        var detail = {};
        if (_kind === 'meal') detail.slot = segValue('hl-slot', 'lunch');
        if (_kind === 'exercise') detail.intensity = segValue('hl-intensity', 'normal');
        if (_kind === 'body' && $('hl-fat') && $('hl-fat').value !== '') {
            detail.fat_pct = Number($('hl-fat').value);
        }

        // 오늘이 아닌 날에 적으면 시각을 모른다. **정오**로 둔다 — 자정은 전날/다음날
        // 경계에 걸려 어느 날 기록인지 흔들린다.
        var at = (_day === todayKey()) ? new Date().toISOString().slice(0, 19)
                                       : (_day + 'T12:00:00');

        _busy = true;
        setStatus('저장 중…');
        a.health_add({
            kind: _kind, day: _day, at: at, title: title, amount: amount,
            unit: k.unit, kcal: kcal, detail: detail,
            note: ($('hl-note') || {}).value || '',
        }).then(function (res) {
            _busy = false;
            if (!res || !res.ok) {
                setStatus((res && res.reason) || '저장하지 못했습니다', 'err');
                return;
            }
            setStatus('기록했습니다', 'ok');
            var savedKind = _kind;
            renderForm();                       // 입력칸 비우기
            load(_day);
            // 칼로리를 안 적었으면 **저장 뒤에** 추정한다(식단=섭취, 운동=소모).
            // 한 번의 왕복으로 묶지 않는 이유: 추정이 실패해도 기록은 남아야 한다.
            if ((savedKind === 'meal' || savedKind === 'exercise') && kcal == null && title) {
                estimate(savedKind, res.entry, title, amount);
            }
        }, function (e) {
            _busy = false;
            setStatus('저장하지 못했습니다: ' + e, 'err');
        });
    }

    function estimate(kind, entry, title, amount) {
        var a = api();
        if (!a || typeof a.health_estimate !== 'function' || !entry || !entry.id) return;
        setStatus(kind === 'exercise' ? '소모 칼로리 추정 중…' : '칼로리 추정 중…');
        a.health_estimate(kind, title, amount).then(function (r) {
            if (!r || !r.ok) {
                // 실패해도 기록은 그대로다. 왜 비었는지만 말한다(P-2).
                setStatus((r && r.reason) || '칼로리를 추정하지 못했습니다', 'warn');
                return;
            }
            var d = entry.detail || {};
            ['protein', 'carb', 'fat'].forEach(function (n) { if (r[n] != null) d[n] = r[n]; });
            a.health_update(entry.id, { kcal: r.kcal, estimated: 1, detail: d })
                .then(function () { setStatus('칼로리를 추정했습니다', 'ok'); load(_day); });
        }, function () { setStatus('칼로리를 추정하지 못했습니다', 'warn'); });
    }

    function remove(id) {
        var a = api();
        if (!a || typeof a.health_delete !== 'function') return;
        a.health_delete(id).then(function (r) {
            if (r && r.ok) { setStatus('지웠습니다', 'ok'); load(_day); }
            else setStatus((r && r.reason) || '지우지 못했습니다', 'err');
        });
    }

    // ── 렌더 ────────────────────────────────────────────────────────────────
    function renderSummary(t) {
        var box = $('hl-summary'), note = $('hl-sum-note');
        if (!box) return;
        var cells = [
            ['섭취', t.intake_kcal == null ? null : unitJoin(t.intake_kcal, 'kcal')],
            ['소모', t.burn_kcal == null ? null : unitJoin(t.burn_kcal, 'kcal')],
            ['운동', t.exercise_min == null ? null : unitJoin(t.exercise_min, '분')],
            ['체중', t.weight == null ? null : unitJoin(t.weight, 'kg')],
            ['수면', t.sleep == null ? null : unitJoin(t.sleep, '시간')],
            ['물', t.water == null ? null : unitJoin(t.water, 'L')],
        ];
        box.innerHTML = cells.map(function (c) {
            // 값이 없으면 '—' 다. 0 으로 채우면 '안 적은 날' 과 '0 인 날' 이 같아 보인다.
            return '<div class="hl-cell"><div class="hl-cell-k">' + esc(c[0]) + '</div>'
                 + '<div class="hl-cell-v mono">' + esc(c[1] == null ? '—' : c[1]) + '</div></div>';
        }).join('');
        if (note) note.textContent = '';
    }

    /* 목표 대비 진행.
       ⚠ **같은 진행바가 항목마다 다른 뜻이다.** 섭취 120% 는 나쁜 소식이고 운동 120%
       는 좋은 소식이다. 그래서 색만으로 말하지 않고(팔레트 P-3 — 색 단독 금지) 상태를
       글자로 함께 적는다: 달성 / 초과 / 남음 / 아직. */
    var GOAL_ORDER = ['kcal_in', 'kcal_burn', 'exercise_min', 'exercise_days',
                      'water', 'sleep', 'weight'];
    var STATE_TEXT = { hit: '달성', over: '초과', under: '더 필요', ok: '여유', none: '아직 없음' };

    function renderProgress(prog) {
        var box = $('hl-progress');
        if (!box) return;
        var keys = GOAL_ORDER.filter(function (k) { return prog && prog[k]; });
        if (!keys.length) {
            // 목표가 없으면 진행바를 아예 그리지 않는다 — 분모 없는 막대는
            // 사용자에게 존재하지 않는 목표를 읽게 만든다.
            box.innerHTML = '';
            return;
        }
        box.innerHTML = keys.map(function (k) {
            var p = prog[k];
            var right, fill = 0, cls = p.state;
            if (p.state === 'none') {
                right = '아직 없음';
            } else if (p.direction === 'target') {
                var r = p.remain;
                right = (Math.abs(r) < 0.05) ? '달성'
                      : (r > 0 ? unitJoin(r, p.unit) + ' 남음' : unitJoin(-r, p.unit) + ' 아래');
                fill = 100;
            } else {
                fill = Math.max(0, Math.min(100, p.pct));
                right = unitJoin(p.current, p.unit) + ' / ' + unitJoin(p.target, p.unit)
                      + ' · ' + p.pct + '%';
            }
            return '<div class="hl-goal ' + cls + '">'
                 + '<div class="hl-goal-top"><span class="hl-goal-k">' + esc(p.label) + '</span>'
                 + '<span class="hl-goal-s">' + esc(STATE_TEXT[p.state] || '') + '</span>'
                 + '<span class="hl-goal-v mono">' + esc(right) + '</span></div>'
                 + '<div class="gbar"><i style="width:' + fill + '%"></i></div></div>';
        }).join('');
    }

    function renderGoalForm(goals) {
        var box = $('hl-goals');
        if (!box || box.dataset.filled === '1') {
            // 한 번 그린 뒤에는 값만 맞춘다 — 매번 다시 그리면 타이핑 중에 칸이 날아간다.
            if (box) {
                Array.prototype.forEach.call(box.querySelectorAll('input[data-g]'), function (i) {
                    if (document.activeElement !== i) {
                        var v = (goals || {})[i.dataset.g];
                        i.value = (v == null ? '' : v);
                    }
                });
            }
            return;
        }
        var SPEC = [
            ['kcal_in', '하루 섭취', 'kcal'], ['kcal_burn', '하루 소모', 'kcal'],
            ['exercise_min', '하루 운동', '분'], ['exercise_days', '주 운동 일수', '일'],
            ['water', '하루 물', 'L'], ['sleep', '하루 수면', '시간'],
            ['weight', '목표 체중', 'kg'],
        ];
        box.innerHTML = SPEC.map(function (s) {
            var v = (goals || {})[s[0]];
            return '<label class="settings-field"><span class="settings-label">' + esc(s[1])
                 + '</span><input type="number" step="0.1" min="0" class="settings-input"'
                 + ' data-g="' + s[0] + '" placeholder="' + esc(s[2]) + '" value="'
                 + (v == null ? '' : v) + '"></label>';
        }).join('');
        box.dataset.filled = '1';
        Array.prototype.forEach.call(box.querySelectorAll('input'), function (inp) {
            inp.addEventListener('keydown', function (e) {
                if (composing(e)) return;
                if (e.key === 'Enter') { e.preventDefault(); saveGoals(); }
            });
        });
    }

    function saveGoals() {
        var box = $('hl-goals'), a = api();
        if (!box || !a || typeof a.health_set_goals !== 'function') return;
        var f = {};
        Array.prototype.forEach.call(box.querySelectorAll('input[data-g]'), function (i) {
            f[i.dataset.g] = (i.value === '' ? null : Number(i.value));
        });
        setStatus('목표 저장 중…');
        a.health_set_goals(f).then(function (r) {
            if (r && r.ok) { setStatus('목표를 저장했습니다', 'ok'); load(_day); }
            else setStatus((r && r.reason) || '목표를 저장하지 못했습니다', 'err');
        }, function (e) { setStatus('목표를 저장하지 못했습니다: ' + e, 'err'); });
    }

    function renderList(entries) {
        var box = $('hl-list'), cnt = $('hl-count');
        if (!box) return;
        if (cnt) cnt.textContent = entries.length ? (entries.length + '건') : '';
        if (!entries.length) {
            box.innerHTML = '<div class="bdi-empty">이 날의 기록이 없습니다. 위에서 하나 적어 두세요.</div>';
            return;
        }
        box.innerHTML = entries.map(function (e) {
            var k = KINDS[e.kind] || {};
            var d = e.detail || {};
            var bits = [];
            if (e.amount != null) bits.push(unitJoin(e.amount, e.unit || k.unit || ''));
            if (e.kcal != null) bits.push((e.estimated ? '약 ' : '') + unitJoin(e.kcal, 'kcal'));
            if (d.slot) bits.push((SLOTS.filter(function (s) { return s[0] === d.slot; })[0] || [, d.slot])[1]);
            if (d.intensity) bits.push((INTENSITY.filter(function (s) { return s[0] === d.intensity; })[0] || [, d.intensity])[1]);
            if (d.fat_pct != null) bits.push('체지방 ' + d.fat_pct + '%');
            // ⚠ .mem-cat/.mem-src/.mem-del 은 .mem-card 안에서만 스타일이 걸린다.
            return '<div class="mem-card" data-id="' + e.id + '">'
                 + '<div class="mem-card-head">'
                 + '<span class="mem-cat">' + esc(fmtTime(e.at)) + ' · ' + esc(k.label || e.kind) + '</span>'
                 + (e.estimated ? '<span class="mem-src ai">추정</span>' : '')
                 + '<button type="button" class="hl-edit" title="고치기">고치기</button>'
                 + '<button type="button" class="mem-del" title="지우기">✕</button>'
                 + '</div>'
                 + '<div class="hl-card-body">' + esc(e.title || '')
                 + (bits.length ? '<span class="mono hl-bits"> ' + esc(bits.join(' · ')) + '</span>' : '')
                 + '</div>'
                 + (e.note ? '<div class="hl-note">' + esc(e.note) + '</div>' : '')
                 + '</div>';
        }).join('');
        Array.prototype.forEach.call(box.querySelectorAll('.mem-del'), function (b) {
            b.addEventListener('click', function () {
                var card = b.closest('.mem-card');
                if (card) remove(Number(card.dataset.id));
            });
        });
        Array.prototype.forEach.call(box.querySelectorAll('.hl-edit'), function (b) {
            b.addEventListener('click', function () {
                var card = b.closest('.mem-card');
                if (!card) return;
                var id = Number(card.dataset.id);
                var hit = entries.filter(function (x) { return x.id === id; })[0];
                if (hit) openEditor(card, hit);
            });
        });
    }

    /* 카드 자리에서 바로 고친다.
       왜 별도 화면이 아닌가: 고칠 것은 대개 숫자 하나(‘32분’ 을 ‘23분’ 으로)다. 그걸
       위해 화면을 옮기면 어느 기록을 고치는 중인지 놓친다. 카드가 그 자리에서 폼이 된다.
       ⚠ 저장소의 UPDATABLE 화이트리스트가 kind·source 를 막으므로, 여기서 무엇을
       보내든 종류가 바뀌지는 않는다. */
    function openEditor(card, e) {
        if (card.querySelector('.hl-editor')) return;      // 이미 열려 있다
        var k = KINDS[e.kind] || {};
        var d = e.detail || {};
        var box = document.createElement('div');
        box.className = 'hl-editor';
        box.innerHTML =
            (k.title ? '<label class="settings-field"><span class="settings-label">'
                     + esc(k.title.label) + '</span><input type="text" class="settings-input" '
                     + 'data-f="title" value="' + esc(e.title || '') + '"></label>' : '')
          + '<label class="settings-field"><span class="settings-label">'
          + esc(k.amountLabel || '값') + '</span><input type="number" step="0.1" min="0" '
          + 'class="settings-input" data-f="amount" value="'
          + (e.amount == null ? '' : e.amount) + '"></label>'
          + '<label class="settings-field"><span class="settings-label">칼로리</span>'
          + '<input type="number" min="0" class="settings-input" data-f="kcal" value="'
          + (e.kcal == null ? '' : e.kcal) + '"></label>'
          + '<label class="settings-field"><span class="settings-label">메모</span>'
          + '<input type="text" class="settings-input" data-f="note" value="'
          + esc(e.note || '') + '"></label>'
          + '<div class="tts-row"><button type="button" class="toolbar-btn hl-save-edit">저장</button>'
          + '<button type="button" class="toolbar-btn hl-cancel-edit">취소</button></div>';
        card.appendChild(box);
        var first = box.querySelector('input');
        if (first) { first.focus(); first.select(); }

        function commit() {
            var f = {};
            Array.prototype.forEach.call(box.querySelectorAll('input[data-f]'), function (inp) {
                var name = inp.dataset.f, v = inp.value;
                if (name === 'amount' || name === 'kcal') f[name] = (v === '' ? null : Number(v));
                else f[name] = v;
            });
            // 사람이 숫자를 직접 고쳤으면 그건 더 이상 추정치가 아니다.
            if (e.estimated && f.kcal !== e.kcal) f.estimated = 0;
            var a = api();
            if (!a || typeof a.health_update !== 'function') { setStatus('고칠 수 없습니다', 'err'); return; }
            setStatus('저장 중…');
            a.health_update(e.id, f).then(function (r) {
                if (r && r.ok) { setStatus('고쳤습니다', 'ok'); load(_day); }
                else setStatus((r && r.reason) || '고치지 못했습니다', 'err');
            }, function (err) { setStatus('고치지 못했습니다: ' + err, 'err'); });
        }
        box.querySelector('.hl-save-edit').addEventListener('click', commit);
        box.querySelector('.hl-cancel-edit').addEventListener('click', function () { box.remove(); });
        Array.prototype.forEach.call(box.querySelectorAll('input'), function (inp) {
            inp.addEventListener('keydown', function (ev) {
                if (composing(ev)) return;            // 한글 조합 중에는 확정하지 않는다
                if (ev.key === 'Enter') { ev.preventDefault(); commit(); }
                if (ev.key === 'Escape') { ev.preventDefault(); box.remove(); }
            });
        });
    }

    /* 최근 7일 추세. `sysmon.js` 의 spark() 는 0..max 정규화라 체중처럼 범위가 좁은 값
       (71.8~73.1)이 화면에서 직선이 된다. 여기서는 **데이터의 min~max** 로 정규화한다. */
    function sparkRange(points) {
        var vals = points.filter(function (v) { return v != null; });
        if (vals.length < 2) return null;
        var lo = Math.min.apply(null, vals), hi = Math.max.apply(null, vals);
        var span = (hi - lo) || 1;
        var n = points.length, out = [];
        for (var i = 0; i < n; i++) {
            if (points[i] == null) continue;
            var x = (n === 1) ? 0 : (i / (n - 1)) * 100;
            var y = 39 - ((points[i] - lo) / span) * 38;
            out.push(x.toFixed(1) + ',' + y.toFixed(1));
        }
        return { points: out.join(' '), lo: lo, hi: hi };
    }

    function renderTrend(days) {
        var box = $('hl-trend');
        if (!box) return;
        var keys = [];
        for (var i = 6; i >= 0; i--) keys.push(shiftDay(todayKey(), -i));
        var byDay = {};
        (days || []).forEach(function (d) { byDay[d.day] = d; });

        var rows = [
            ['체중', 'weight', 'kg'],
            ['섭취', 'intake_kcal', 'kcal'],
            ['운동', 'exercise_min', '분'],
        ];
        var html = rows.map(function (r) {
            var series = keys.map(function (k) {
                var v = byDay[k] ? byDay[k][r[1]] : null;
                return (v == null) ? null : Number(v);
            });
            var sp = sparkRange(series);
            var last = null;
            for (var j = series.length - 1; j >= 0; j--) { if (series[j] != null) { last = series[j]; break; } }
            if (!sp) {
                return '<div class="hl-trend-row"><span class="hl-trend-k">' + esc(r[0]) + '</span>'
                     + '<span class="bdi-empty hl-trend-empty">기록이 두 번 이상 쌓이면 추세를 그립니다</span></div>';
            }
            return '<div class="hl-trend-row"><span class="hl-trend-k">' + esc(r[0]) + '</span>'
                 + '<svg class="spark spark-sm" viewBox="0 0 100 40" preserveAspectRatio="none" aria-hidden="true">'
                 + '<polyline points="' + sp.points + '"/></svg>'
                 + '<span class="hl-trend-v mono">' + esc(unitJoin(last, r[2])) + '</span></div>';
        }).join('');
        box.innerHTML = html;
    }

    // ── 로드 ────────────────────────────────────────────────────────────────
    function load(day) {
        _day = day || _day || todayKey();
        var lbl = $('hl-date');
        if (lbl) lbl.textContent = labelDay(_day);
        var jump = $('hl-jump');
        if (jump) jump.value = _day;

        whenApiMethodReady('health_day', function (a) {
            a.health_day(_day).then(function (res) {
                if (!res || !res.ok) {
                    setStatus((res && res.reason) || '기록을 불러오지 못했습니다', 'err');
                    var box = $('hl-list');
                    if (box) {
                        box.innerHTML = '<div class="bdi-empty">기록을 불러오지 못했습니다 — '
                                      + esc((res && res.reason) || '알 수 없는 오류') + '</div>';
                    }
                    return;
                }
                setStatus('');
                renderSummary(res.totals || {});
                renderProgress(res.progress || {});
                renderGoalForm(res.goals || {});
                renderList(res.entries || []);
            }, function (e) { setStatus('불러오지 못했습니다: ' + e, 'err'); });

            if (typeof a.health_range === 'function') {
                a.health_range(shiftDay(todayKey(), -6), todayKey()).then(function (r) {
                    if (r && r.ok) renderTrend(r.days || []);
                }, function () { /* 추세는 없어도 본 기능은 돈다 */ });
            }
        });
    }

    // ── 진입점 ──────────────────────────────────────────────────────────────
    window.openHealth = function () {
        // ⚠ apps.js:119 가 예외를 삼킨다 → 여기서 throw 하면 '고장난 버튼' 이 된다.
        try {
            ensureTab();
            activate();
            if (!_day) _day = todayKey();
            renderForm();
            load(_day);
        } catch (e) {
            if (typeof window.MivisNotify === 'function') {
                window.MivisNotify('err', 'Health', '화면을 열지 못했습니다: ' + e);
            }
            if (window.console) console.error('[health] openHealth 실패:', e);
        }
    };
    // --shot 검증 스크립트가 화면을 다시 그리게 하는 훅.
    window.MivisHealthRefresh = function () { if (_day) load(_day); };

    document.addEventListener('DOMContentLoaded', function () {
        var prev = $('hl-prev'), next = $('hl-next'), today = $('hl-today'), jump = $('hl-jump');
        if (prev) prev.addEventListener('click', function () { load(shiftDay(_day || todayKey(), -1)); });
        if (next) next.addEventListener('click', function () { load(shiftDay(_day || todayKey(), 1)); });
        if (today) today.addEventListener('click', function () { load(todayKey()); });
        if (jump) jump.addEventListener('change', function () { if (jump.value) load(jump.value); });
        var save_ = $('hl-save');
        if (save_) save_.addEventListener('click', save);
        var gs = $('hl-goals-save');
        if (gs) gs.addEventListener('click', saveGoals);
        // ⚠ `.fseg` 선택자를 문서 전역으로 쓰면 집중 모드 컨트롤까지 잡는다. pane 안으로 좁힌다.
        var kindSeg = $('hl-kind');
        if (kindSeg) {
            kindSeg.addEventListener('click', function (ev) {
                var b = ev.target.closest ? ev.target.closest('button[data-hk]') : null;
                if (!b) return;
                _kind = b.dataset.hk;
                Array.prototype.forEach.call(kindSeg.querySelectorAll('button'), function (x) {
                    x.setAttribute('aria-pressed', String(x === b));
                });
                renderForm();
            });
        }
    });
}());
