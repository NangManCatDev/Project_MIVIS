/**
 * MIVIS — 오디오 소스 레지스트리 (§3.12 FR-AUD)
 *
 * "Electron 에서 재생되는 **모든 소리**가 대상. 단일 음악 플레이어가 아님." (설계서 §3.12)
 *
 * ── 웹뷰에서 무엇을 얻는가 ──
 * 렌더러가 남의 출처 오디오를 **캡처**할 수는 없다. 그런데 그게 벽이 아니었다 —
 * **페이지 안에서 코드를 돌리면** 그 페이지가 자기 소리를 보는 것이라 제약이 없다.
 *
 *     media-started-playing / media-paused   재생 시작·정지 이벤트
 *     isCurrentlyAudible()                   지금 실제로 소리가 나는가 (음소거·무음 구분)
 *     setAudioMuted() / isAudioMuted()       개별 음소거
 *     getTitle()                             곡 제목(페이지 제목)
 *     executeJavaScript + element.volume     볼륨 조절·감쇠
 *     executeJavaScript + captureStream()    **파형(RMS) 레벨 미터**
 *
 * 즉 웹 소스도 전부 실측이다. 못 세우는 경우(iframe 안 플레이어·DRM·captureStream 미지원)
 * 에만 미터를 **아예 그리지 않는다** — 빈 바를 남기지 않는다(P-2).
 *
 * ── 덕킹 (FR-AUD-04) ──
 * setAudioMuted() 는 켜기/끄기뿐이라 '감쇠'가 안 된다. 대신 **executeJavaScript 로 페이지
 * 안에서** <video>/<audio> 의 volume 을 직접 내린다 — 그 코드는 페이지 자신의 컨텍스트에서
 * 돌므로 크로스 오리진 제약을 받지 않는다(실측: 1 → 0.3 → 1 복원까지 확인).
 *
 * 닿지 않는 경우가 있다: 미디어 요소 없이 Web Audio 그래프만 쓰는 플레이어, 그리고
 * **iframe 안의 플레이어**(executeJavaScript 는 최상위 프레임에서만 돈다). 그때는 음소거로
 * 물러나고 화면에도 '음소거' 라고 쓴다 — 감쇠라고 써 놓고 실제로 끄면 거짓말이다.
 *
 * 끝나면 저장해 둔 원래 볼륨으로 정확히 되돌린다. 사용자가 직접 음소거해 둔 소스는
 * 아예 건드리지 않는다(그 의사를 덮으면 안 된다).
 */
'use strict';

(function () {

    var POLL_MS = 900;          // isCurrentlyAudible 폴링 — 이벤트만으로는 무음 구간을 못 잡는다

    // 설계서 §7 D-4 를 **사용자 설정** 으로 확정했다(고정 −70% 가 기본값).
    // 감쇠량은 슬라이더로 드래그해 바꾸고 localStorage 에 남는다.
    var DUCK_KEY = 'mivis.ui.duckAmt';
    var DUCK_PCT = 70;                                   // 몇 % 낮출 것인가
    try {
        var _sv = parseInt(localStorage.getItem(DUCK_KEY), 10);
        if (_sv >= 0 && _sv <= 100) DUCK_PCT = _sv;
    } catch (e) { /* 기본값 */ }
    function duckGain() { return 1 - (DUCK_PCT / 100); }  // 말하는 동안 남길 비율

    // ── 마스터 볼륨 ──
    // 렌더러에서 OS 마스터 볼륨은 만질 수 없다. 그래서 '이 앱의 웹 소리 전체'를 뜻한다:
    // 등록된 모든 웹뷰(YouTube Music 포함)에 한 번에 걸리는 배율이다. 각 소스의 개별
    // 볼륨은 그 아래에서 비율로 유지된다(effVol 참고).
    var MASTER_KEY = 'mivis.audio.master';
    var MASTER = 1;
    try {
        var _mv = parseFloat(localStorage.getItem(MASTER_KEY));
        if (_mv >= 0 && _mv <= 1) MASTER = _mv;
    } catch (e) { /* 기본값 */ }
    var sources = [];           // {id, el, kind, label, playing, audible, muted, duckedByUs}
    var seq = 1;
    var ducking = false;
    var poll = 0;

    function $(id) { return document.getElementById(id); }
    function el(tag, cls, text) {
        var e = document.createElement(tag);
        if (cls) e.className = cls;
        if (text != null) e.textContent = text;
        return e;
    }

    // ════════════════════ 등록 ════════════════════

    /** <webview> 를 오디오 소스로 등록한다. browser.js / agent_browser.js 가 부른다. */
    function register(wv, kind, label) {
        if (!wv) return null;
        var src = {
            id: 's' + (seq++), el: wv, kind: kind || 'web',
            label: label || '웹 콘텐츠', playing: false, audible: false,
            muted: false, duckedByUs: false, duckMode: null,
            vol: null, volAt: 0, volTimer: 0, dragging: false,
            level: 0, anOk: false, anPending: false, anState: ''
        };
        sources.push(src);

        // 이벤트는 '재생 시작' 을 즉시 알려 주지만 무음·음소거를 구분하지 못한다.
        // 정확한 상태는 아래 폴링의 isCurrentlyAudible() 이 잡는다.
        wv.addEventListener('media-started-playing', function () {
            src.playing = true; ensureAnalyser(src); sync();
        });
        // 페이지가 바뀌면 주입한 분석기가 사라진다 — 다시 세운다.
        // 볼륨도 함께 되쓴다: YouTube Music 은 곡을 넘길 때(did-navigate-in-page) 자기
        // 볼륨 설정을 다시 써서 우리 마스터를 덮는다. 폴링(readVolume)이 결국 잡아내지만
        // 그때까지 최대 2초 남짓 크게 들린다 — 곡이 바뀌는 바로 그 순간이라 잘 들린다.
        // <video> 가 아직 없을 수 있어 즉시 한 번, 잠시 뒤 한 번 더 쓴다.
        var reassert = function () {
            src.anOk = false; src.level = 0;
            pushVol(src, true);
            setTimeout(function () { pushVol(src, true); }, 700);
        };
        wv.addEventListener('did-navigate', reassert);
        wv.addEventListener('did-navigate-in-page', reassert);
        wv.addEventListener('media-paused', function () { src.playing = false; sync(); });
        wv.addEventListener('page-title-updated', function (e) {
            if (e.title) { src.label = e.title; render(); }
        });
        wv.addEventListener('destroyed', function () { unregister(wv); });

        startPoll();
        render();
        return src.id;
    }

    function unregister(wv) {
        try {
            wv.executeJavaScript("(function(){if(window.__mivisKeep){window.__mivisKeep.stop=true;"
                + "try{clearInterval(window.__mivisKeep.t);}catch(e){}"
                + "try{window.__mivisKeep.ctx.close();}catch(e){}window.__mivisKeep=null;}return 1;})()")
              .catch(function () { /* 이미 닫힌 탭 */ });
        } catch (e) { /* noop */ }
        sources = sources.filter(function (s) { return s.el !== wv; });
        render();
        if (!sources.length) {
            if (poll) { clearInterval(poll); poll = 0; }
            if (lvlPoll) { clearInterval(lvlPoll); lvlPoll = 0; }
        }
    }

    // ════════════════════ 상태 ════════════════════

    var lvlPoll = 0;
    function startPoll() {
        if (!poll) poll = setInterval(sync, POLL_MS);
        if (!lvlPoll) lvlPoll = setInterval(function () {
            sources.forEach(function (s) {
                if (s.audible && !s.anOk) ensureAnalyser(s);   // 늦게 시작한 재생도 잡는다
                readLevel(s);
            });
        }, LEVEL_MS);
    }

    function sync() {
        var changed = false;
        sources.forEach(function (s) {
            var audible = false, muted = false, label = s.label;
            try { audible = !!s.el.isCurrentlyAudible(); } catch (e) { /* 아직 attach 전 */ }
            try { muted = !!s.el.isAudioMuted(); } catch (e) { /* noop */ }
            try { label = s.el.getTitle() || s.label; } catch (e) { /* noop */ }
            if (audible !== s.audible || muted !== s.muted || label !== s.label) changed = true;
            s.audible = audible; s.muted = muted; s.label = label;
        });
        sources.forEach(readVolume);
        if (changed) render();
    }

    function toggleMute(s) {
        try {
            var next = !s.el.isAudioMuted();
            var wasDucked = s.duckedByUs && s.duckMode === 'gain';
            s.el.setAudioMuted(next);
            s.muted = next;
            s.duckedByUs = false;      // 사용자가 직접 만졌다 — 덕킹 복원 대상에서 뺀다
            s.duckMode = null;
            // 낮춰 두었던 페이지 볼륨을 원래대로 다시 쓴다 — 안 쓰면 다음 폴링이 감쇠값(0.3)을 사용자 값으로
            // 받아 슬라이더가 30%로 굳고, 음소거를 풀어도 30%였다(감사).
            if (wasDucked) pushVol(s, true);
            render();
        } catch (e) { /* noop */ }
    }

    // ════════════════════ 볼륨 (드래그) ════════════════════

    // 페이지에 실제로 쓰는 볼륨은 **세 가지의 곱**이다:
    //   s.vol(그 소스의 슬라이더) × MASTER(패널 맨 위 마스터) × duckGain(말하는 중이면)
    // 예전에는 덕킹이 '현재 볼륨에 곱하고 원래 값을 따로 보관했다가 되돌리는' 방식이라
    // 마스터를 끼우면 어느 값이 원본인지 알 수 없어진다. 곱은 매번 새로 계산하고,
    // 되돌릴 때도 계산만 다시 한다 — 보관하던 origVol 이 필요 없어졌다.
    function effVol(s) {
        var base = (s.vol == null ? 1 : s.vol) * MASTER;
        if (s.duckedByUs && s.duckMode === 'gain') base *= duckGain();
        return Math.max(0, Math.min(1, base));
    }

    /** 계산한 볼륨을 그 탭의 <video>/<audio> 에 실제로 쓴다.
     *
     *  드래그 중에는 초당 수십 번 불릴 수 있어 executeJavaScript 를 그대로 흘리면 밀린다 —
     *  60ms 로 묶고 마지막 값은 반드시 보낸다(안 그러면 손을 뗀 위치와 실제 볼륨이 어긋난다). */
    // 볼륨을 쓰는 것만으로는 지켜지지 않는다 — **페이지도 같은 값을 쓴다.** YouTube Music 은
    // 곡을 넘길 때 자기 볼륨 설정을 다시 써서 우리 것을 덮는다. 폴링(readVolume)이 결국
    // 잡아내지만 그 사이 1~2초가 크게 들리고, 곡마다 반복되면 "낮춰도 자꾸 커진다" 가 된다.
    //
    // 그래서 값을 쓸 때 **상한(cap)을 페이지 안에 함께 심는다.** volumechange 를 듣고 있다가
    // 상한을 넘으면 즉시 되돌린다 — 왕복이 없어 튀는 구간 자체가 없다.
    // 내려가는 방향은 막지 않는다: 사용자가 YTM 자체 슬라이더로 더 줄이는 것은 그 뜻대로 두고,
    // readVolume 이 그 값을 '이 소스의 볼륨' 으로 받아 간다.
    function volJs(cap) {
        return "(function(c){window.__mivisVolCap=c;"
             + "var v=document.querySelector('video,audio');if(!v)return false;"
             + "v.volume=c;"
             + "if(!v.__mivisCapped){v.__mivisCapped=1;"
             + "v.addEventListener('volumechange',function(){"
             + "var k=window.__mivisVolCap;"
             // 되돌리는 것도 volumechange 를 부르지만, 그때는 이미 상한 이하라 멈춘다.
             + "if(typeof k==='number'&&v.volume>k+0.005){v.volume=k;}});}"
             + "return true;})(" + cap.toFixed(3) + ")";
    }

    function pushVol(s, final) {
        var now = Date.now();
        if (!final && (now - (s.volAt || 0)) < 60) {
            clearTimeout(s.volTimer);
            s.volTimer = setTimeout(function () { pushVol(s, true); }, 70);
            return;
        }
        s.volAt = now;
        clearTimeout(s.volTimer);
        try {
            s.el.executeJavaScript(volJs(effVol(s))).catch(function () { /* noop */ });
        } catch (e) { /* noop */ }
    }

    /** 그 소스의 볼륨(0~1). 마스터·덕킹은 여기서 곱하지 않는다 — effVol 이 한다. */
    function setVolume(s, v, final) {
        s.vol = Math.max(0, Math.min(1, Number(v) || 0));
        pushVol(s, final);
    }

    /** 페이지의 실제 볼륨을 확인한다. 두 가지 일을 한다 —
     *  밖에서 바뀐 값을 받아들이거나(사용자가 YTM 자체 슬라이더를 만졌다),
     *  우리 값을 **다시 쓴다**(페이지가 제 설정으로 덮어썼다).
     *
     *  후자가 없으면 이런 일이 난다: 마스터를 26% 로 낮춰 페이지에 0.26 을 써 뒀는데,
     *  YouTube Music 이 곡을 넘기면서 자기 볼륨(1.0)을 다시 쓴다. 그러면 own = 1.0/0.26
     *  = 3.8 이 되고, 예전 코드는 이걸 1 로 **자르기만** 했다 — s.vol 은 이미 1 이라
     *  '바뀐 게 없다' 며 아무것도 쓰지 않고 끝났다. 슬라이더는 26 인데 소리는 최대인
     *  상태로 남는다(실제로 "낮췄는데 어느 순간 다시 커진다" 로 나타났다).
     *
     *  구분 기준: own 이 1 을 넘으면 사용자가 만든 값일 수 없다(개별 볼륨의 최대가 1이다)
     *  → 페이지가 우리를 덮은 것이므로 되쓴다.
     *
     *  드래그 중에는 건드리지 않는다 — 손이 튄다. **방금 우리가 바꾼 직후도 마찬가지다**:
     *  executeJavaScript 는 비동기라 폴링이 끼어들면 아직 반영 전 값(예전 볼륨)을 읽어
     *  슬라이더를 되돌려 버린다(실측으로 45% → 100% 로 튀었다). 우리가 쓴 값이 잠시 이긴다. */
    function readVolume(s) {
        if (s.dragging) return;
        // 마스터가 거의 0 이면 나눌 수 없다 — 그때는 확인만 하고 어긋나면 되쓴다.
        var at = s.volAt || 0;
        if (Date.now() - at < 1500) return;
        try {
            s.el.executeJavaScript(
                "(function(){var v=document.querySelector('video,audio');return v?v.volume:null;})()"
            ).then(function (v) {
                if (v == null || s.dragging) return;
                // **응답 시점에도** 검사한다. 요청을 막는 것만으로는 부족하다 — 드래그
                // 직전에 이미 날아간 요청이 나중에 도착해 옛 값으로 덮는다(실측 원인).
                if ((s.volAt || 0) !== at) return;

                var want = effVol(s);
                if (Math.abs(v - want) < 0.01) return;      // 우리가 쓴 그대로다 — 할 일 없음

                if (MASTER <= 0.01) { pushVol(s, true); return; }
                var scale = MASTER * ((s.duckedByUs && s.duckMode === 'gain') ? duckGain() : 1);
                var own = v / scale;

                // 덕킹 중에는 밖에서 바뀐 값을 '사용자 뜻' 으로 받지 않는다 — 우리가 낮춰
                // 둔 중이라, 받아들이면 그 낮춘 값이 평상시 볼륨으로 굳는다.
                if (s.duckedByUs || own > 1.001) { pushVol(s, true); return; }

                own = Math.max(0, Math.min(1, own));
                if (Math.abs((s.vol == null ? -1 : s.vol) - own) > 0.01) { s.vol = own; render(); }
            }).catch(function () { /* noop */ });
        } catch (e) { /* noop */ }
    }

    // ════════════════════ 레벨 미터 (FR-AUD-03) ════════════════════
    //
    // 렌더러가 남의 출처 오디오를 **캡처**할 수는 없다. 하지만 `.volume` 을 만질 때와 똑같이,
    // **페이지 안에서** WebAudio 를 돌리면 된다. 거기서는 그 페이지가 자기 소리를 보는 것이라
    // 크로스 오리진 제약이 없다.
    //
    // createMediaElementSource 를 쓰지 않는다 — 그건 요소의 출력을 AudioContext 로 **재라우팅**
    // 해서, 컨텍스트가 죽거나 정지하면 소리가 아예 끊긴다(되돌릴 수도 없다).
    // 대신 captureStream() 으로 **병렬 탭**을 뽑는다. 원래 출력 경로는 그대로다.
    // analyser 를 destination 에 연결하지 않는 것도 같은 이유(이중 출력 방지).

    var LEVEL_MS = 120;

    var SETUP_JS = "(function(){try{"
        + "if(window.__mivisKeep) return 'ok:reuse';"
        + "var v=document.querySelector('video,audio');"
        + "if(!v) return 'no-media';"
        + "if(!v.captureStream) return 'no-captureStream';"
        + "var st=v.captureStream();"
        + "if(!st.getAudioTracks().length) return 'no-audio-track';"
        + "var C=window.AudioContext||window.webkitAudioContext; if(!C) return 'no-audiocontext';"
        + "var ctx=new C();"
        + "var src=ctx.createMediaStreamSource(st);"
        + "var an=ctx.createAnalyser(); an.fftSize=512; an.smoothingTimeConstant=0.6;"
        + "src.connect(an);"                       // destination 에는 연결하지 않는다
        + "var buf=new Uint8Array(an.fftSize);"
        + "window.__mivisKeep={ctx:ctx,src:src,an:an,st:st,stop:false,t:0};"   // GC 방지
        + "window.__mivisLevel=0;"
        // rAF 가 아니라 setInterval 이다. 배경(숨은) 웹뷰에서는 rAF 가 **아예 멈춘다** —
        // YouTube Music 은 평소 탭이 숨어 있어서, rAF 로 돌리면 미터가 굳은 채로 남는다.
        // 30Hz 면 RMS 미터로 충분하고 숨어 있어도 계속 돈다.
        + "window.__mivisKeep.t=setInterval(function(){var k=window.__mivisKeep;"
        + "if(!k||k.stop){try{clearInterval(k&&k.t);}catch(e){}return;}"
        + "an.getByteTimeDomainData(buf);var s=0;"
        + "for(var i=0;i<buf.length;i++){var d=(buf[i]-128)/128;s+=d*d;}"
        + "window.__mivisLevel=Math.sqrt(s/buf.length);},33);"
        + "return 'ok:'+ctx.state;}catch(e){return 'ERR:'+e.name;}})()";

    function ensureAnalyser(s) {
        if (s.anPending || s.anOk) return;
        s.anPending = true;
        try {
            s.el.executeJavaScript(SETUP_JS).then(function (r) {
                s.anPending = false;
                s.anState = String(r || '');
                s.anOk = s.anState.indexOf('ok') === 0;
                render();
            }).catch(function () { s.anPending = false; });
        } catch (e) { s.anPending = false; }
    }

    function readLevel(s) {
        if (!s.anOk) return;
        try {
            // 페이지가 바뀌면 주입한 것이 통째로 사라진다 → -1 로 알아채고 다시 세운다.
            s.el.executeJavaScript("(window.__mivisKeep ? window.__mivisLevel : -1)")
                .then(function (v) {
                    if (v == null) return;
                    if (v < 0) { s.anOk = false; ensureAnalyser(s); return; }
                    s.level = v;
                    paintMeter(s);
                }).catch(function () { s.anOk = false; });
        } catch (e) { /* noop */ }
    }

    /** 미터만 따로 갱신한다 — 초당 8회 전체 렌더는 낭비다. */
    function paintMeter(s) {
        var box = $('audio-web');
        if (!box) return;
        var w = box.querySelector('.wsrc-wrap[data-sid="' + s.id + '"]');
        if (!w || !w._parts || !w._parts.meter) return;
        // RMS 는 음악에서 대개 0.05~0.25 다. 제곱근으로 눌러야 눈에 보이는 폭으로 움직인다.
        var shown = s.muted ? 0 : Math.min(1, Math.sqrt(s.level || 0) * 2.2);
        w._parts.meter.style.transform = 'scaleX(' + shown.toFixed(3) + ')';
    }

    // ════════════════════ 덕킹 (FR-AUD-04) ════════════════════

    /** TTS 가 말하는 동안 웹 소리를 낮춘다.
     *
     *  setAudioMuted() 는 켜기/끄기뿐이라 '감쇠'가 안 된다. 대신 **페이지 안에서** JS 를
     *  실행해 <video>/<audio> 의 volume 을 직접 내린다 — executeJavaScript 는 그 페이지의
     *  컨텍스트에서 돌므로 크로스 오리진 제약을 받지 않는다(실측 확인: 1 → 0.3 → 1).
     *
     *  미디어 요소가 없거나(Web Audio 만 쓰는 플레이어) 주입이 실패하면 음소거로 물러난다.
     *  어느 쪽인지 화면에 그대로 쓴다 — '감쇠 −70%' 라고 써 놓고 실제로는 음소거면 거짓말이다.
     */
    function duck(on) {
        if (on === ducking) return;
        ducking = on;
        sources.forEach(function (s) { if (on) applyDuck(s); else undoDuck(s); });
    }

    // 말하기는 짧다. 그래서 이 함수에는 **두 가지 규칙**이 있다.
    //
    //  1) 상태(duckedByUs/duckMode)를 비동기 응답을 기다렸다가 세우면 안 된다.
    //     그 사이에 말이 끝나 undoDuck 이 지나가면, 그때는 아직 duckedByUs 가 false 라
    //     undoDuck 이 "걸린 게 없다" 며 그냥 돌아간다. 뒤늦게 도착한 응답이 볼륨만 낮추고
    //     되돌릴 사람은 이미 지나갔다 — **음악이 줄어든 채로 남는다.**
    //  2) 볼륨 쓰기를 응답 뒤로 미루면 안 된다. 같은 웹뷰로 가는 executeJavaScript 는
    //     보낸 순서대로 도착하므로, 여기서 **즉시** 보내야 undoDuck 의 복원이 항상 뒤에 온다.
    //     조회(요소가 있나?) 후 쓰기로 나누면 그 순서 보장이 깨진다.
    //
    // 그래서 조회와 쓰기를 한 번의 호출로 합치고, 상태는 먼저 세운다.
    function applyDuck(s) {
        if (s.duckedByUs) return;                 // 두 번 걸면 볼륨이 곱해진다
        try {
            if (s.el.isAudioMuted()) return;      // 사용자가 이미 끈 소스는 건드리지 않는다
        } catch (e) { return; }

        s.duckedByUs = true;
        s.duckMode = 'gain';                      // 아래에서 실패하면 'mute' 로 내린다
        // 이번 덕킹의 번호 — 응답이 늦게 와서 그 사이 덕킹이 풀렸으면(또는 새 덕킹이면) 끄지 않는다. 예전엔 무거운
        // 페이지의 늦은 응답이 풀린 뒤에 음소거를 걸었고, 되돌릴 사람이 없어 그 소스가 영구히 꺼졌다(감사).
        var gen = s.duckGen = (s.duckGen || 0) + 1;
        function fallbackMute() {
            if (!s.duckedByUs || s.duckGen !== gen) return;
            try { s.el.setAudioMuted(true); s.duckMode = 'mute'; } catch (e) { /* noop */ }
        }
        var js = "(function(){var m=document.querySelectorAll('video,audio');"
               + "if(!m.length)return false;"
               + "m.forEach(function(e){e.volume=" + effVol(s).toFixed(3) + ";});return true;})()";
        try {
            s.el.executeJavaScript(js).then(function (ok) {
                // 미디어 요소가 없다(Web Audio 만 쓰는 플레이어) — 끄는 수밖에 없다.
                if (!ok) fallbackMute();
                sync(); render();
            }).catch(function () {
                fallbackMute();
                sync(); render();
            });
        } catch (e) {
            try { s.el.setAudioMuted(true); s.duckMode = 'mute'; } catch (e2) { /* noop */ }
        }
        render();
    }

    function undoDuck(s) {
        if (!s.duckedByUs) return;
        if (s.duckMode === 'mute') {
            try { s.el.setAudioMuted(false); } catch (e) { /* noop */ }
            s.duckedByUs = false; s.duckMode = null;
            sync(); render();
            return;
        }
        // 감쇠 표시를 먼저 내린 뒤 다시 계산해 쓴다 — effVol 이 duckGain 을 빼고 계산한다.
        s.duckedByUs = false; s.duckMode = null;
        pushVol(s, true);
        sync(); render();
    }

    // ════════════════════ 렌더 ════════════════════

    // 행을 **다시 만들지 않고 제자리에서 갱신**한다.
    // 통째로 새로 그리면 제목이 바뀌거나 상태가 변할 때마다 드래그하던 슬라이더가
    // 손 밑에서 사라진다(실제로 그랬다). 소스가 추가·제거될 때만 DOM 을 다시 만든다.

    function buildRow(s) {
        var wrap = el('div', 'wsrc-wrap');
        wrap.dataset.sid = s.id;

        var row = el('div', 'asrc wsrc');
        var name = el('span', 'asrc-n mq');
        var inner = el('span', 'mq-i');          // FR-AUD-05 말줄임 + hover 시 좌우 이동
        name.appendChild(inner);
        row.appendChild(name);

        var state = el('span', 'asrc-s');
        row.appendChild(state);

        var mb = el('button', 'asrc-mute');
        mb.type = 'button';
        mb.addEventListener('click', function () { toggleMute(s); });
        row.appendChild(mb);
        wrap.appendChild(row);

        // ── 볼륨 슬라이더 (마우스 드래그) ──
        // 커스텀 div 대신 range 입력이다 — 드래그는 물론 화살표 키·Home/End 가
        // 공짜로 따라온다(NFR-A11Y: 키보드만으로 전 기능 도달).
        var vrow = el('div', 'vrow');
        var sl = document.createElement('input');
        sl.type = 'range'; sl.min = '0'; sl.max = '100'; sl.step = '1';
        sl.className = 'vsl';
        var vpct = el('span', 'vpct mono');

        sl.addEventListener('pointerdown', function () { s.dragging = true; });
        var end = function () { s.dragging = false; setVolume(s, sl.value / 100, true); };
        sl.addEventListener('pointerup', end);
        sl.addEventListener('pointercancel', end);
        sl.addEventListener('change', end);           // 키보드 조작도 확정 처리
        sl.addEventListener('input', function () {
            vpct.textContent = sl.value + '%';
            setVolume(s, sl.value / 100, false);
        });

        vrow.appendChild(sl); vrow.appendChild(vpct);
        wrap.appendChild(vrow);

        // 레벨 미터 (FR-AUD-03) — 페이지 안 AnalyserNode 가 준 실제 RMS.
        var m = el('div', 'asrc-m');
        var mi = document.createElement('i');
        m.setAttribute('aria-hidden', 'true');
        m.appendChild(mi);
        row.appendChild(m);

        wrap._parts = { row: row, inner: inner, state: state, mute: mb, sl: sl, pct: vpct, meter: mi };
        return wrap;
    }

    function paintRow(wrap, s) {
        var p = wrap._parts;
        var live = s.audible && !s.muted;        // 감쇠 중이어도 소리는 난다 → live 유지

        p.row.className = 'asrc wsrc' + (live ? ' on' : '');
        if (p.inner.textContent !== s.label) { p.inner.textContent = s.label; p.inner.title = s.label; }

        // FR-AUD-04 '감쇠량 표시' — 실제로 한 일을 그대로 쓴다.
        var txt;
        if (s.duckedByUs) txt = (s.duckMode === 'gain') ? ('감쇠 −' + DUCK_PCT + '%') : 'TTS 중 음소거';
        else if (s.muted) txt = '음소거';
        else txt = live ? '재생 중' : (s.playing ? '무음' : '정지');
        if (p.state.textContent !== txt) p.state.textContent = txt;
        p.state.className = 'asrc-s' + (s.duckedByUs ? ' duck' : '');

        p.mute.textContent = s.muted ? '🔇' : '🔊';
        p.mute.className = 'asrc-mute' + (s.muted ? ' on' : '');
        var ml = (s.muted ? '음소거 해제' : '음소거') + ': ' + s.label;
        p.mute.setAttribute('aria-label', ml);
        p.mute.title = ml;

        // 드래그 중에는 슬라이더 값을 절대 덮지 않는다 — 손이 튄다.
        if (!s.dragging) {
            var pct = String(Math.round((s.vol == null ? 1 : s.vol) * 100));
            if (p.sl.value !== pct) p.sl.value = pct;
            var pt = pct + '%';
            if (p.pct.textContent !== pt) p.pct.textContent = pt;
        }
        p.sl.disabled = !!s.muted;
        p.sl.setAttribute('aria-label', '볼륨: ' + s.label);

        // 분석기를 못 세운 소스는 미터를 아예 그리지 않는다 — 빈 바를 두지 않는다(P-2).
        // (iframe 안 플레이어, DRM, captureStream 미지원 등)
        p.meter.parentNode.hidden = !s.anOk;
        if (!s.anOk) p.meter.style.transform = 'scaleX(0)';
    }

    function render() {
        var box = $('audio-web');
        if (!box) return;

        // 음악(YouTube Music)은 여기 줄로 그리지 않는다 — 패널 위쪽 Now Playing 카드가
        // 곡·진행·조작을 전부 담당한다(audio_panel.js). 같은 소스를 두 번 그리면
        // 볼륨 슬라이더가 둘이 되어 어느 쪽이 진짜인지 알 수 없다.
        var webs = sources.filter(function (s) { return s.kind !== 'music'; });

        var duckRow = $('duck-row');
        if (duckRow) duckRow.hidden = !sources.length;

        if (!webs.length) {
            box.textContent = '';
            var none = el('div', 'asrc off');
            none.appendChild(el('span', 'asrc-n', '웹 콘텐츠'));
            none.appendChild(el('span', 'asrc-s', '소스 없음'));
            box.appendChild(none);
            return;
        }

        // 소스 집합이 그대로면 DOM 을 재사용한다.
        var have = {};
        Array.prototype.forEach.call(box.querySelectorAll('.wsrc-wrap'), function (w) {
            have[w.dataset.sid] = w;
        });
        var want = {};
        webs.forEach(function (s) { want[s.id] = true; });

        Object.keys(have).forEach(function (id) {
            if (!want[id]) have[id].remove();
        });
        var empty = box.querySelector('.asrc.off');
        if (empty) empty.remove();

        webs.forEach(function (s) {
            var w = have[s.id];
            if (!w) { w = buildRow(s); box.appendChild(w); }
            paintRow(w, s);
        });
    }

    // ════════════════════ 공개 ════════════════════

    /** 감쇠량(%) 설정. 덕킹 중이면 즉시 다시 적용해 드래그가 바로 들린다. */
    function setDuckPct(pct) {
        pct = Math.max(0, Math.min(100, Math.round(Number(pct) || 0)));
        if (pct === DUCK_PCT) return;
        DUCK_PCT = pct;
        try { localStorage.setItem(DUCK_KEY, String(pct)); } catch (e) { /* noop */ }
        if (ducking) {
            // 이미 낮춰 둔 상태 → 원래대로 올렸다가 새 비율로 다시 낮춘다.
            sources.forEach(undoDuck);
            sources.forEach(applyDuck);
        }
        render();
    }

    /** 마스터 볼륨(0~1). 등록된 모든 웹 소스에 즉시 반영된다. */
    function setMaster(v, final) {
        MASTER = Math.max(0, Math.min(1, Number(v) || 0));
        try { localStorage.setItem(MASTER_KEY, String(MASTER)); } catch (e) { /* noop */ }
        sources.forEach(function (s) { pushVol(s, !!final); });
    }

    window.MivisAudio = {
        register: register,
        setDuckPct: setDuckPct,
        duckPct: function () { return DUCK_PCT; },
        setMaster: setMaster,
        master: function () { return MASTER; },
        /** 패널이 종류별로 나눠 그릴 수 있게 — 'music'(YouTube Music)은 Now Playing 카드가,
         *  나머지 'web' 은 믹서의 '웹 콘텐츠' 줄이 담당한다. */
        sources: function (kind) {
            return sources.filter(function (s) { return !kind || s.kind === kind; })
                          .map(function (s) {
                              return { id: s.id, kind: s.kind, label: s.label, audible: s.audible,
                                       muted: s.muted, level: s.level, vol: s.vol, anOk: s.anOk };
                          });
        },
        unregister: unregister,
        duck: duck,
        /** 상단 상태·다른 패널이 쓸 수 있게 — 지금 소리 내는 웹 소스가 있는가. */
        anyPlaying: function () {
            return sources.some(function (s) { return s.audible && !s.muted; });
        },
        list: function () { return sources.map(function (s) { return { label: s.label, audible: s.audible, muted: s.muted }; }); }
    };

    document.addEventListener('DOMContentLoaded', function () {
        // 감쇠량 슬라이더 — 드래그하면 즉시 들린다(덕킹 중이면 바로 다시 적용).
        var amt = $('duck-amt'), amtV = $('duck-amt-v');
        if (amt) {
            amt.value = String(DUCK_PCT);
            if (amtV) amtV.textContent = '−' + DUCK_PCT + '%';
            amt.addEventListener('input', function () {
                if (amtV) amtV.textContent = '−' + amt.value + '%';
                setDuckPct(amt.value);
            });
        }
        render();
    });
})();
