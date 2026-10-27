/**
 * MIVIS — 집중 모드 (§3.16 FR-FOC / §3.17 FR-FXA / §4.4 치수)
 *
 * 장문 읽기 전용 모드. 주변 패널을 걷어내고 본문만 남긴다.
 *
 * ── 왜 opacity 가 아니라 display:none 인가 (FR-FOC-02) ──
 * opacity 만 0 으로 두면 요소가 그리드 자리를 계속 차지해 본문이 넓어지지 않는다.
 * 그런데 display 는 트랜지션이 안 된다 — 그래서 §3.17 대로 **상태 전환 앞뒤에
 * 키프레임을 끼우는 2단계** 방식을 쓴다: 이탈 애니메이션 → (끝나면) 상태 전환.
 *
 * ── 왜 ch 가 아니라 px 인가 (FR-FOC-05) ──
 * ch 는 '0' 글자 폭 기준이라 한글 전각에서 예측이 안 된다. 88vw 상한을 함께 걸어
 * 초광폭 모니터에서 줄이 길어지는 것도 막는다.
 *
 * ── 컨테이너 보정 (FR-FOC-06) ──
 * 지정 폭은 **본문 텍스트**의 폭이다. 아바타(28px)와 간격(18px)이 앞에 붙으므로
 * 컨테이너는 지정폭 + 46px 이어야 실제 글줄이 지정 폭이 된다.
 */
'use strict';

(function () {

    var LS_KEY = 'mivis.ui.focus';           // FocusPrefs — electron-store 대신 localStorage
    // 집중 모드의 글자 크기는 **평상시(--fs-7 = 21px)보다 반드시 커야** 한다 — 같으면
    // 모드를 켠 보람이 없다. 기본은 한 단계 위, 하한도 평상시 아래로 못 내려가게 잡는다.
    var FS_MIN = 19, FS_MAX = 31, FS_STEP = 2, FS_DEF = 23;
    var WIDTHS = { s: 's', m: 'm', l: 'l' };

    var on = false;
    var fxBusy = false;                       // FR-FXA-06 전환 중 재입력 차단
    var prefs = { width: 'm', fontSize: FS_DEF };

    function $(id) { return document.getElementById(id); }

    // ── 집중 모드는 **대화 화면 전용**이다 (FR-FOC) ──────────────────────────
    // `body.focus` 는 앱 그리드를 1열로 접고 좌우 컬럼·독을 없앤다. 그런데 웹뷰·설정·
    // 터미널 pane 도 같은 `#panes` 안에 있어서, 대화가 아닌 탭에서 켜면 **그 pane 이
    // 창을 통째로 덮는다** — 사용자에게는 그냥 '전체화면이 됐다'로 보인다(실측 신고).
    // 폭·글자 크기·말풍선 여백 같은 나머지 규칙도 전부 대화 본문 기준이라 웹뷰에는
    // 의미가 없다.
    //
    // 판정은 **활성 pane 을 직접 읽어서** 한다. body.pane-no-input 이 같은 뜻이지만
    // 그건 chat_tab.js 의 __onPaneChange 가 붙이고, 이 파일은 그 체인의 어느 위치에
    // 있는지 보장할 수 없다 — 순서에 기대면 한 틱 늦은 값을 본다.
    function activePaneId() {
        var el = document.querySelector('#panes > .pane.active');
        return (el && el.id) || 'pane-shell';
    }
    function isChatPane() {
        var pid = activePaneId();
        if (!(pid === 'pane-shell' || pid.indexOf('pane-chat-') === 0)) return false;
        // EDU 는 pane-shell 안의 iframe 이라 pane id 로는 안 갈린다. 거기서 켜면
        // iframe 이 창 전체로 늘어난다 — 같은 증상이다.
        return !document.body.classList.contains('mode-edu');
    }
    // 실제로 클래스를 붙이는 **유일한 지점**. on(사용자 의사)과 화면 적용을 분리해,
    // 대화가 아닌 탭에서는 켜 둔 상태여도 레이아웃을 건드리지 않는다. 대화로 돌아오면
    // 저절로 다시 걸린다.
    function applyFocusClass() {
        document.body.classList.toggle('focus', on && isChatPane());
        var btn = $('btn-focus'), ctl = $('focus-ctl');
        if (btn) btn.setAttribute('aria-pressed', String(on && isChatPane()));
        if (ctl) ctl.hidden = !(on && isChatPane());
    }
    function reduced() {
        return window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    }

    // ── 영속 ────────────────────────────────────────────────────────────────
    function load() {
        try {
            var v = JSON.parse(localStorage.getItem(LS_KEY) || 'null');
            if (v && WIDTHS[v.width]) prefs.width = v.width;
            if (v && v.fontSize >= FS_MIN && v.fontSize <= FS_MAX) prefs.fontSize = v.fontSize;
        } catch (e) { /* 기본값 유지 */ }
    }
    function save() {
        try { localStorage.setItem(LS_KEY, JSON.stringify(prefs)); } catch (e) { /* noop */ }
    }

    // ── 적용 ────────────────────────────────────────────────────────────────
    function apply() {
        var b = document.body;
        b.setAttribute('data-rw', prefs.width);
        b.style.setProperty('--fsz', prefs.fontSize + 'px');

        var v = $('fz-val');
        if (v) v.textContent = String(prefs.fontSize);
        var dn = $('fz-down'), up = $('fz-up');
        if (dn) dn.disabled = prefs.fontSize <= FS_MIN;
        if (up) up.disabled = prefs.fontSize >= FS_MAX;

        var seg = document.querySelectorAll('#focus-ctl [data-rw]');
        Array.prototype.forEach.call(seg, function (x) {
            x.setAttribute('aria-pressed', String(x.getAttribute('data-rw') === prefs.width));
        });
    }

    function setWidth(w) { if (WIDTHS[w]) { prefs.width = w; apply(); save(); remeasure(); } }
    function setFont(px) {
        px = Math.max(FS_MIN, Math.min(FS_MAX, px));
        if (px === prefs.fontSize) return;
        prefs.fontSize = px; apply(); save(); remeasure();
    }

    // ── 전환 후 재측정 (FR-FOC-14) ──────────────────────────────────────────
    // 캔버스류(지구본·Live2D)는 CSS 폭이 바뀌어도 스스로 알지 못한다. 애니메이션이
    // 도는 동안 크기가 계속 변하므로 한 번이 아니라 0/60/200/380ms 네 번 두드린다.
    function remeasure() {
        [0, 60, 200, 380].forEach(function (ms) {
            setTimeout(function () {
                try { window.dispatchEvent(new Event('resize')); } catch (e) { /* noop */ }
                if (window.MivisLive2D && typeof window.MivisLive2D.resize === 'function') {
                    try { window.MivisLive2D.resize(); } catch (e) { /* noop */ }
                }
                // 로그는 바닥에 붙어 있어야 한다 — 폭이 바뀌면 줄 수가 달라진다.
                var sc = document.querySelector('.pane.active .chat-scroll, .pane.active #chat-scroll, #chat-scroll');
                if (sc) sc.scrollTop = sc.scrollHeight;
            }, ms);
        });
    }

    // ── 진입 / 해제 (FR-FOC-01, FR-FXA-01~05) ───────────────────────────────
    function fxTargets() {
        // 매번 다시 찾는다 — 탭이 생기고 사라지므로 캐시하면 사라진 노드를 잡는다.
        return {
            left:  document.querySelector('.lcol'),
            right: [document.querySelector('.col-tm'), document.querySelector('.col-wg')].filter(Boolean),
            dock:  document.querySelector('.dock')
        };
    }

    function animate(elm, name, ms, delay) {
        if (!elm) return;
        elm.style.animation = name + ' ' + ms + 'ms var(--ease2) ' + (delay || 0) + 'ms both';
    }
    function clearAnim(list) {
        list.forEach(function (e) { if (e) e.style.animation = ''; });
    }

    function setOn(next) {
        if (fxBusy || next === on) return;
        // 대화가 아닌 탭에서는 켜지지 않는다. 여기서 막지 않으면 아무 변화도 없는
        // 토글이 되어 사용자가 '고장났다'고 느낀다.
        if (next && !isChatPane()) return;
        on = next;

        var t = fxTargets();
        var all = [t.left].concat(t.right, [t.dock]).filter(Boolean);
        var btn = $('btn-focus'), ctl = $('focus-ctl');

        function swap() {
            applyFocusClass();
            clearAnim(all);
            apply();
            syncChip();
            remeasure();
            fxBusy = false;
        }

        // FR-FXA-07 — 동작 축소 선호 시 즉시 전환
        if (reduced()) { swap(); return; }

        fxBusy = true;
        if (on) {
            // 진입: 좌측은 좌로, 우측 컬럼은 우로(35ms 시차), 독은 아래로 이탈
            animate(t.left, 'fxOutL', 240, 0);
            t.right.forEach(function (e, i) { animate(e, 'fxOutR', 240, 35 * (i + 1)); });
            animate(t.dock, 'fxOutD', 240, 0);
            setTimeout(function () {
                swap();
                // 이탈이 끝난 뒤 본문을 살짝 확대 — 자리가 넓어졌다는 신호
                var chat = document.querySelector('.stage');
                if (chat) {
                    chat.style.animation = 'fxGrow 420ms var(--ease2) both';
                    setTimeout(function () { chat.style.animation = ''; }, 440);
                }
            }, 290);
        } else {
            swap();
            fxBusy = true;
            var chat = document.querySelector('.stage');
            if (chat) chat.style.animation = 'fxShrink 340ms var(--ease3) both';
            animate(t.left, 'fxInL', 340, 0);
            t.right.forEach(function (e, i) { animate(e, 'fxInR', 340, 35 * (i + 1)); });
            animate(t.dock, 'fxInD', 340, 0);
            setTimeout(function () {
                clearAnim(all.concat([chat]));
                fxBusy = false;
                remeasure();
            }, 420);
        }
    }

    // ── 캐릭터 부재를 상태 칩으로 대체 (FR-FOC-11) ──────────────────────────
    // 집중 모드에선 캐릭터가 내려가므로 "지금 무엇을 하고 있는지"를 알 길이 칩뿐이다.
    // 의도(intent)는 BDI 진행바가 알려 주고(없으면 상태 이름), 실행 중이면 점이 깜빡인다.
    var STATE_KO = { idle: '대기', listening: '듣는 중', thinking: '생각 중', speaking: '말하는 중' };
    var intent = null;

    function syncChip() {
        var chip = $('stage-char');
        if (!chip) return;
        if (!on) {
            if (chip.dataset.orig) { chip.textContent = chip.dataset.orig; delete chip.dataset.orig; }
            chip.classList.remove('chip-focus');
            return;
        }
        if (!chip.dataset.orig) chip.dataset.orig = chip.textContent;
        var st = document.body.getAttribute('data-state') || 'idle';
        chip.textContent = '집중 모드 · ' + (intent || STATE_KO[st] || '대기');
        chip.classList.add('chip-focus');
        chip.classList.toggle('running', st === 'thinking' || st === 'speaking');
    }
    /** BDI 진행바(P6)가 현재 의도를 알려 주면 칩이 그걸 쓴다. */
    window.MivisFocusIntent = function (text) { intent = text || null; syncChip(); };

    function watchState() {
        if (!window.MutationObserver) return;
        new MutationObserver(function () { if (on) syncChip(); })
            .observe(document.body, { attributes: true, attributeFilter: ['data-state'] });
    }

    function toggle() { setOn(!on); }
    window.MivisFocus = {
        toggle: toggle,
        set: setOn,
        isOn: function () { return on; },
        reapply: applyFocusClass,          // 학습 모드 전환 등 isChatPane 이 바뀌었을 때 다시 판정

        setWidth: setWidth,
        setFont: setFont
    };

    // ── 바인딩 ──────────────────────────────────────────────────────────────
    document.addEventListener('DOMContentLoaded', function () {
        load(); apply(); watchState();

        var btn = $('btn-focus');
        if (btn) btn.addEventListener('click', toggle);

        var ctl = $('focus-ctl');
        if (ctl) {
            ctl.addEventListener('click', function (e) {
                var w = e.target.closest && e.target.closest('[data-rw]');
                if (w) { setWidth(w.getAttribute('data-rw')); return; }
                if (e.target.id === 'fz-down') setFont(prefs.fontSize - FS_STEP);
                if (e.target.id === 'fz-up') setFont(prefs.fontSize + FS_STEP);
            });
        }

        // 탭이 바뀌면 적용 여부를 다시 판정한다. **체인 위치에 의존하지 않도록**
        // 이전 훅을 먼저 부르고, 판정은 pane 을 직접 읽어서 한다.
        var _prevPaneHook = window.__onPaneChange;
        window.__onPaneChange = function (pid) {
            if (_prevPaneHook) { try { _prevPaneHook(pid); } catch (e2) { /* noop */ } }
            try { applyFocusClass(); remeasure(); } catch (e2) { /* noop */ }
        };

        document.addEventListener('keydown', function (e) {
            // 입력 중에는 단축키를 먹지 않는다. 한글 조합 중(229)에도 가로채지 않는다.
            var t = e.target;
            // SELECT 도 '입력 중' 이다 — 빠졌던 탓에 설정 화면의 콤보(캐릭터·제공자·
            // 프롬프트·TTS 유형/모델·음성 언어)에 포커스를 둔 채 f/ㄹ 을 누르면 집중 모드가
            // 토글됐다. 콤보는 첫 글자로 항목을 찾는 키 입력을 정상적으로 쓴다.
            var typing = t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA'
                               || t.tagName === 'SELECT' || t.isContentEditable);
            if (e.isComposing || e.keyCode === 229) return;

            if ((e.ctrlKey || e.metaKey) && on) {
                if (e.key === '=' || e.key === '+') { setFont(prefs.fontSize + FS_STEP); e.preventDefault(); return; }
                if (e.key === '-' || e.key === '_') { setFont(prefs.fontSize - FS_STEP); e.preventDefault(); return; }
                if (e.key === '0') { setFont(FS_DEF); e.preventDefault(); return; }
            }
            if (typing) return;
            // 빅픽처 중엔 집중 모드를 켜지 않는다 — 조절 단추는 숨은 채 body.focus 가 켜지고 빅픽처를 끈 뒤에도 남았다.
            if (document.body.classList.contains('bp')) return;
            if (e.key === 'f' || e.key === 'F' || e.key === 'ㄹ') { toggle(); e.preventDefault(); return; }
            if (e.key === 'Escape' && on) { setOn(false); e.preventDefault(); }
        });
    });
})();
