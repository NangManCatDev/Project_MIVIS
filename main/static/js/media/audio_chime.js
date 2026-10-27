/**
 * MIVIS — 알림음 (§3.3 FR-NTF + §3.12 FR-AUD)
 *
 * ── 왜 만들었나 ──
 * 오디오 패널에 '알림음' 줄을 두려면 **그 줄이 가리키는 소리가 실제로 있어야 한다**(P-2).
 * 이 앱에는 알림이 있었지만(notify.js — 응답 완료 / 작업 실패 / 기기 임계) 전부 조용했다.
 * 그래서 소리를 새로 만든다. 없는 것을 화면에만 그리는 대신, 진짜를 하나 늘린다.
 *
 * ── 왜 wav 파일이 아닌가 ──
 * WebAudio 로 그 자리에서 합성한다. 파일이 없으니 팩 동기화·경로·포맷 문제가 없고,
 * 무엇보다 **소리가 렌더러 안에 있어서** 레벨·볼륨·음소거가 전부 실측이 된다.
 * (TTS 는 Python 이 winsound 로 내보내 렌더러가 만질 수 없고, 웹은 웹뷰 안에 있다.
 *  알림음만은 우리 것이라 정직하게 다 된다.)
 *
 * ── 레벨은 지어내지 않는다 ──
 * 출력에 AnalyserNode 를 물려 실제 RMS 를 읽는다. 봉투(envelope)를 계산해 흉내 내면
 * 볼륨을 줄여도 미터가 그대로 튀어 거짓말이 된다.
 *
 * ── 자동재생 정책 ──
 * AudioContext 는 사용자 제스처 전에는 'suspended' 로 태어난다. 첫 클릭/키 입력에서
 * 한 번 resume 하고, 울릴 때마다도 한 번 더 시도한다(창을 만진 적 없는데 알림이 먼저
 * 오는 경우가 있다 — 그때는 소리가 안 나는 게 맞고, 조용히 넘어간다).
 */
'use strict';

(function () {

    var VOL_KEY = 'mivis.audio.chimeVol';
    var MUTE_KEY = 'mivis.audio.chimeMuted';

    var ctx = null, master = null, analyser = null, buf = null;
    var vol = 0.6, muted = false;
    var lastAt = 0;

    try {
        var v = parseFloat(localStorage.getItem(VOL_KEY));
        if (v >= 0 && v <= 1) vol = v;
        muted = localStorage.getItem(MUTE_KEY) === '1';
    } catch (e) { /* 기본값 */ }

    function ensureCtx() {
        if (ctx) return ctx;
        var C = window.AudioContext || window.webkitAudioContext;
        if (!C) return null;
        try {
            ctx = new C();
            master = ctx.createGain();
            master.gain.value = muted ? 0 : vol;
            analyser = ctx.createAnalyser();
            analyser.fftSize = 256;
            analyser.smoothingTimeConstant = 0.5;
            buf = new Uint8Array(analyser.fftSize);
            // master → analyser → destination. analyser 를 지나가게 두면 실제로 나가는
            // 소리를 그대로 재는 것이라, 볼륨을 줄이면 미터도 같이 줄어든다.
            master.connect(analyser);
            analyser.connect(ctx.destination);
        } catch (e) { ctx = null; }
        return ctx;
    }

    function resume() {
        var c = ensureCtx();
        if (c && c.state === 'suspended') { try { c.resume(); } catch (e) { /* noop */ } }
        return c;
    }

    // ── 소리 모양 ────────────────────────────────────────────────────────────
    // 짧고 부드럽게. 길거나 날카로우면 알림이 아니라 방해가 된다.
    // ok  : 두 음이 올라간다(완료)      err  : 두 음이 크게 내려간다(실패)
    // warn: 살짝 내려간다(주의)          info : 한 음만 짧게
    // level 이름 네 가지는 notify.js 의 것과 정확히 같다 — 거기서 그대로 넘어온다.
    var TONES = {
        ok:   [[880, 0], [1174.66, 0.09]],
        warn: [[698.46, 0], [587.33, 0.10]],
        err:  [[493.88, 0], [329.63, 0.11]],
        info: [[659.25, 0]]
    };

    /** 알림음 한 번. level 은 notify.js 의 'ok' | 'err' | 'info'. */
    function play(level) {
        if (muted) return false;
        var c = resume();
        if (!c || c.state !== 'running') return false;

        // 알림이 몰아치면 소리가 겹쳐 뭉갠다 — 120ms 안에 온 것은 하나로 친다.
        var now = Date.now();
        if (now - lastAt < 120) return false;
        lastAt = now;

        var notes = TONES[level] || TONES.info;
        var t0 = c.currentTime;
        for (var i = 0; i < notes.length; i++) {
            var freq = notes[i][0], at = t0 + notes[i][1];
            var osc = c.createOscillator();
            var g = c.createGain();
            osc.type = 'sine';
            osc.frequency.setValueAtTime(freq, at);
            // 클릭음 방지: 0 에서 올렸다가 지수적으로 내린다(0 으로는 못 내려 아주 작은 값까지).
            g.gain.setValueAtTime(0.0001, at);
            g.gain.exponentialRampToValueAtTime(0.9, at + 0.012);
            g.gain.exponentialRampToValueAtTime(0.0001, at + 0.22);
            osc.connect(g);
            g.connect(master);
            osc.start(at);
            osc.stop(at + 0.26);
        }
        return true;
    }

    /** 지금 실제로 나가고 있는 소리의 크기(0~1). 안 울리면 0 이다. */
    function level() {
        if (!analyser || !buf) return 0;
        try {
            analyser.getByteTimeDomainData(buf);
            var s = 0;
            for (var i = 0; i < buf.length; i++) { var d = (buf[i] - 128) / 128; s += d * d; }
            return Math.sqrt(s / buf.length);
        } catch (e) { return 0; }
    }

    function setVolume(v) {
        vol = Math.max(0, Math.min(1, Number(v) || 0));
        if (master) master.gain.value = muted ? 0 : vol;
        try { localStorage.setItem(VOL_KEY, String(vol)); } catch (e) { /* noop */ }
        return vol;
    }

    function setMuted(on) {
        muted = (on == null) ? !muted : !!on;
        if (master) master.gain.value = muted ? 0 : vol;
        try { localStorage.setItem(MUTE_KEY, muted ? '1' : '0'); } catch (e) { /* noop */ }
        return muted;
    }

    /** 오디오 장치 표본율(48000 등). 패널 머리의 '스피커 · 48 kHz' 가 이 값을 쓴다. */
    function sampleRate() {
        var c = ensureCtx();
        return c ? c.sampleRate : 0;
    }

    window.MivisChime = {
        play: play,
        test: function () { return play('ok'); },
        level: level,
        volume: function () { return vol; },
        setVolume: setVolume,
        muted: function () { return muted; },
        setMuted: setMuted,
        sampleRate: sampleRate,
        ready: function () { return !!(ctx && ctx.state === 'running'); }
    };

    // 첫 사용자 동작에서 컨텍스트를 깨운다(자동재생 정책). 한 번이면 되므로 즉시 뗀다.
    function wake() {
        resume();
        document.removeEventListener('pointerdown', wake, true);
        document.removeEventListener('keydown', wake, true);
    }
    document.addEventListener('pointerdown', wake, true);
    document.addEventListener('keydown', wake, true);
})();
