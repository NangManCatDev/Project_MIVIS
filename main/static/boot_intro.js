/**
 * MIVIS 부팅 인트로 — 스팀 빅픽처(스팀 덱) 시작 화면처럼.
 *
 *   어둠 → 빛줄기 → 로고가 빛으로 그려짐 → 번쩍(+효과음) → 'MIVIS' → 숨 쉬며 대기 → 확대되며 진입
 *
 * 그림·움직임은 style.css(#boot-intro), 마크업은 index.html(첫 페인트부터 덮는다). 여기는
 *   · 효과음 — WebAudio 로 그 자리에서 합성한다(스팀 소리를 베끼지 않는다. 알림음 audio_chime.js 와 같은
 *     음량·음소거 설정을 따른다).
 *   · 대기 중 한 줄 — 지금 무엇을 기다리는지(boot_screen.js 가 step 으로 알려 준다).
 *   · 진단 HUD 로 넘기기 — 필수 실패·45초 초과면 저절로, 'D' 로는 언제든. 진단 화면(단계·로그·다시 시도)은
 *     하나도 없애지 않았다 — 인트로는 그 위에 덮인 막일 뿐이다.
 *   · 건너뛰기 — 등장 연출 중 아무 키·클릭이면 바로 대기 모습으로.
 *
 * boot_screen.js 가 부른다: MivisBootIntro.step(이름) · .reveal(이유) · .leave()
 */
'use strict';

(function () {
    var INTRO_MS = 2800;               // 등장 연출 길이(CSS 타임라인과 같다)
    var el = document.getElementById('boot-intro');
    if (!el) return;
    var statusEl = document.getElementById('bi-status');
    var t0 = Date.now(), revealed = false, left = false, holdTimer = null;

    function phase(p) { el.setAttribute('data-phase', p); }
    holdTimer = setTimeout(function () { if (!revealed && !left) phase('hold'); }, INTRO_MS);

    // ── 효과음 ───────────────────────────────────────────────────────────
    // 0.2s 빛줄기와 함께 '쉬익'(대역 잡음이 위로 쓸려 올라감), 1.9s 번쩍과 함께 맑은 화음 두 음 + 잔향.
    function chimeSettings() {
        var vol = 0.6, muted = false;
        try {
            var v = parseFloat(localStorage.getItem('mivis.audio.chimeVol'));
            if (v >= 0 && v <= 1) vol = v;
            muted = localStorage.getItem('mivis.audio.chimeMuted') === '1';
        } catch (e) { /* 기본값 */ }
        return { vol: vol, muted: muted };
    }
    function playIntroSound() {
        var st = chimeSettings();
        if (st.muted || st.vol <= 0) return;
        var AC = window.AudioContext || window.webkitAudioContext;
        if (!AC) return;
        var ctx;
        try { ctx = new AC(); } catch (e) { return; }
        var go = function () {
            if (ctx.state !== 'running') { try { ctx.close(); } catch (e) { /* noop */ } return; }   // 자동재생이 막혔다 — 조용히
            var now = ctx.currentTime, out = ctx.createGain();
            out.gain.value = 0.55 * st.vol;
            // 잔향 비슷하게 — 짧은 지연 되먹임
            var dl = ctx.createDelay(1), fb = ctx.createGain(), wet = ctx.createGain();
            dl.delayTime.value = 0.19; fb.gain.value = 0.32; wet.gain.value = 0.35;
            out.connect(ctx.destination); out.connect(dl); dl.connect(fb); fb.connect(dl); dl.connect(wet); wet.connect(ctx.destination);

            // 쉬익 — 백색 잡음을 대역 필터로 쓸어 올린다
            var len = Math.floor(ctx.sampleRate * 1.1), buf = ctx.createBuffer(1, len, ctx.sampleRate), d = buf.getChannelData(0);
            for (var i = 0; i < len; i++) d[i] = Math.random() * 2 - 1;
            var noise = ctx.createBufferSource(), bp = ctx.createBiquadFilter(), ng = ctx.createGain();
            noise.buffer = buf; bp.type = 'bandpass'; bp.Q.value = 1.4;
            bp.frequency.setValueAtTime(260, now + 0.2);
            bp.frequency.exponentialRampToValueAtTime(3800, now + 1.05);
            ng.gain.setValueAtTime(0.0001, now + 0.2);
            ng.gain.exponentialRampToValueAtTime(0.32, now + 0.75);
            ng.gain.exponentialRampToValueAtTime(0.0001, now + 1.25);
            noise.connect(bp); bp.connect(ng); ng.connect(out);
            noise.start(now + 0.2); noise.stop(now + 1.3);

            // 화음 — 번쩍과 함께. 기음 + 한 옥타브 위 배음을 살짝.
            [[659.25, 1.9], [987.77, 2.02], [1318.5, 2.14]].forEach(function (n, k) {
                var o = ctx.createOscillator(), o2 = ctx.createOscillator(), g = ctx.createGain();
                o.type = 'sine'; o2.type = 'triangle';
                o.frequency.value = n[0]; o2.frequency.value = n[0] * 2;
                var at = now + n[1], peak = (k === 2 ? 0.10 : 0.16);
                g.gain.setValueAtTime(0.0001, at);
                g.gain.exponentialRampToValueAtTime(peak, at + 0.02);
                g.gain.exponentialRampToValueAtTime(0.0001, at + 1.6);
                var g2 = ctx.createGain(); g2.gain.value = 0.18;
                o.connect(g); o2.connect(g2); g2.connect(g); g.connect(out);
                o.start(at); o2.start(at); o.stop(at + 1.7); o2.stop(at + 1.7);
            });
            setTimeout(function () { try { ctx.close(); } catch (e) { /* noop */ } }, 4200);
        };
        if (ctx.state === 'suspended' && ctx.resume) ctx.resume().then(go, go); else go();
    }
    var reduce = false;
    try { reduce = window.matchMedia('(prefers-reduced-motion: reduce)').matches; } catch (e) { /* noop */ }
    if (!reduce) playIntroSound();

    // ── 건너뛰기 · 자세히 ─────────────────────────────────────────────────
    function skip() {
        if (revealed || left || el.getAttribute('data-skip') === '1') return;
        if (Date.now() - t0 >= INTRO_MS) return;
        el.setAttribute('data-skip', '1');
        clearTimeout(holdTimer);
        phase('hold');
    }
    function toggleDetails() {
        if (left) return;
        if (revealed) { revealed = false; phase('hold'); }
        else { revealed = true; phase('hidden'); }
    }
    document.addEventListener('keydown', function (e) {
        if (left || !document.getElementById('boot-intro')) return;
        if (window.__mivisBootDone) return;
        if (e.isComposing || e.keyCode === 229) return;
        if ((e.key === 'd' || e.key === 'D' || e.key === 'ㅇ') && !e.ctrlKey && !e.altKey && !e.metaKey) {
            e.preventDefault();
            toggleDetails();
            return;
        }
        skip();
    }, true);
    el.addEventListener('click', skip);

    // ── 부팅 화면이 부르는 것 ─────────────────────────────────────────────
    window.MivisBootIntro = {
        /** 지금 기다리는 일 한 줄('언어 모델' → '언어 모델 준비 중'). */
        step: function (name) {
            if (statusEl && name) statusEl.textContent = String(name) + ' 준비 중';
        },
        /** 필수 실패·너무 오래 걸림 — 진단 화면을 보여 준다(다시 시도·로그가 거기 있다). */
        reveal: function (why) {
            if (left) return;
            revealed = true;
            clearTimeout(holdTimer);
            phase('hidden');
            if (statusEl && why) statusEl.textContent = String(why);
        },
        /** 진입 — 로고가 다가오며 사라진다. 부모(#loading-screen)도 같이 걷힌다. */
        leave: function () {
            if (left) return;
            left = true;
            clearTimeout(holdTimer);
            if (revealed) return;          // 진단 화면을 보는 중이었다 — 그 화면의 퇴장 연출을 그대로 둔다
            if (statusEl) statusEl.textContent = '';
            phase('leave');
        },
        isRevealed: function () { return revealed; }
    };
})();
