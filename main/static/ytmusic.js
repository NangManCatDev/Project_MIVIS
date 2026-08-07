/**
 * MIVIS — YouTube Music 브리지 (§3.12 FR-AUD)
 *
 * ── 왜 audio_sources.js 와 나누는가 ──
 * audio_sources.js 는 "Electron 에서 나는 **모든** 소리"를 다루는 일반 레지스트리다(볼륨·
 * 음소거·덕킹·레벨). 음악도 거기에 소스로 얹는다. 다만 **한 곡을 조작하는 일**
 * (재생/다음/탐색/지금 뭐가 나오는지)은 성격이 달라 이 파일로 분리한다.
 *
 * ── 무엇을 읽고 무엇을 누르는가 (전부 실측 확인) ──
 * webview.executeJavaScript 는 그 페이지의 컨텍스트에서 돌기 때문에 크로스 오리진 제약이
 * 없다 — 볼륨·RMS 를 이미 그렇게 얻고 있다. 로그인된 YTM 에서 아래를 직접 확인했다:
 *
 *     ytmusic-player-bar .title / .byline / img   곡 · 아티스트 · 앨범아트
 *     video .currentTime / .duration / .paused    진행 · 길이 · 재생여부 (탐색도 여기로)
 *     #play-pause-button / .next-button / .previous-button / .repeat / .shuffle   조작
 *
 * 조작은 executeJavaScript(js, **true**) 로 보낸다. 두 번째 인자가 '사용자 제스처' 표시다 —
 * 빼면 자동재생 정책에 막혀 **조용히 실패한다**(반환값은 true 인데 소리가 안 난다).
 *
 * ── '이전에 듣던 곡'을 어떻게 되살리나 ──
 * 우리가 저장하지 않는다. 로그인된 YTM 은 페이지를 열기만 해도 직전 세션의 곡을 **그 위치에
 * 일시정지 상태로** 복원한다(실측: 28:39/37:33 지점에서 멈춘 채로 떴다). 그래서 기동 후
 * 배경에 한 번 띄워 두는 것이 곧 "언제든 틀 수 있는 상태"다. 곡 목록·재생위치를 우리가
 * 따로 적어 두면 YTM 이 아는 것과 어긋나기만 한다.
 *
 * ── 숨어 있는데 왜 안 멈추나 ──
 * 활성이 아닌 pane 은 display:none 이라 크로미움이 타이머를 조인다. 두 가지로 막는다:
 *   1) webpreferences="backgroundThrottling=no"
 *   2) 레벨 측정 루프를 rAF 가 아니라 setInterval 로 돌린다(audio_sources.js SETUP_JS).
 *      rAF 는 숨은 프레임에서 아예 멈춘다 — 미터가 굳는다.
 * 소리 자체는 숨어도 계속 난다(배경 탭과 같다).
 *
 * ── 창은 하나뿐이다 ──
 * 빠른 도구의 'YT Music' 타일도 여기로 온다(apps.js). 새 브라우저 탭을 또 열면 플레이어가
 * 둘이 되어 어느 쪽이 소리를 내는지 알 수 없다. show() 는 이미 떠 있는 그 웹뷰를 탭으로
 * 보여줄 뿐, 새로 만들지 않는다. DOM 에서 옮기지도 않는다 — <webview> 는 자리를 옮기면
 * 게스트가 다시 로드돼 재생이 끊긴다.
 */
'use strict';

(function () {

    var HOME = 'https://music.youtube.com/';
    var POLL_MS = 500;
    var PID = 'pane-ytmusic';

    var wv = null, pane = null, tab = null, tabLabel = null;
    var domReady = false, poll = 0, starting = false;

    var st = {
        up: false,        // 웹뷰가 떠 있는가
        loading: true,    // 아직 플레이어를 못 잡았는가
        ok: false,        // <video> 가 잡혔는가
        title: '', artist: '', art: '',
        paused: true, cur: 0, dur: 0, muted: false, repeatMode: ''
    };
    var subs = [];

    function emit() {
        for (var i = 0; i < subs.length; i++) {
            try { subs[i](st); } catch (e) { /* 구독자 하나가 죽어도 나머지는 돈다 */ }
        }
    }

    function exec(js, gesture) {
        if (!wv || !domReady) return Promise.resolve(null);
        try {
            return wv.executeJavaScript(js, !!gesture).catch(function () { return null; });
        } catch (e) { return Promise.resolve(null); }
    }

    // ════════════════════ 상태 읽기 ════════════════════
    // 한 번의 executeJavaScript 로 전부 가져온다 — 항목마다 왕복하면 500ms 주기에
    // 여러 번 오가며 값들이 서로 다른 시점의 것이 된다(진행바가 튄다).

    var POLL_JS = "(function(){try{"
        + "var v=document.querySelector('video');"
        + "var b=document.querySelector('ytmusic-player-bar');"
        + "var g=function(s){var e=b&&b.querySelector(s);return e?(e.textContent||'').trim():'';};"
        + "var im=b&&b.querySelector('img');"
        + "var rp=document.querySelector('.repeat');"
        + "var ti=g('.title');"
        + "return {ok:!!v,loading:!ti,"
        + "title:ti,artist:g('.byline'),art:im?String(im.src||''):'',"
        // duration 은 로드 전 NaN 이다 — ||0 으로 눌러 화면에 NaN 이 새지 않게 한다.
        + "paused:v?!!v.paused:true,cur:v?(v.currentTime||0):0,dur:v?(v.duration||0):0,"
        + "muted:v?!!v.muted:false,"
        + "repeatMode:rp?String(rp.getAttribute('aria-label')||''):''};"
        + "}catch(e){return {ok:false,loading:true,err:String(e&&e.name)};}})()";

    function refresh() {
        return exec(POLL_JS).then(function (r) {
            if (!r) return st;
            var changed = false;
            var keys = ['ok', 'loading', 'title', 'artist', 'art', 'paused', 'muted', 'repeatMode'];
            for (var i = 0; i < keys.length; i++) {
                var k = keys[i];
                if (r[k] !== undefined && st[k] !== r[k]) { st[k] = r[k]; changed = true; }
            }
            // 진행/길이는 매 폴링마다 바뀐다 — 변경 판정에서 빼고 항상 반영한다.
            if (typeof r.cur === 'number') st.cur = r.cur;
            if (typeof r.dur === 'number') st.dur = r.dur;
            emit();
            return st;
        });
    }

    function startPoll() {
        if (poll) return;
        poll = setInterval(refresh, POLL_MS);
        refresh();
    }
    function stopPoll() { if (poll) { clearInterval(poll); poll = 0; } }

    // ════════════════════ 생성 ════════════════════

    /** 배경에 YTM 웹뷰를 띄운다(이미 있으면 아무것도 하지 않는다). */
    function ensure() {
        if (wv) return true;
        var host = document.getElementById('panes');
        if (!host || typeof window.activatePane !== 'function') return false;   // pywebview 폴백
        if (!('createElement' in document) || !window.chrome) { /* webview 미지원이어도 아래에서 조용히 실패 */ }

        starting = true;
        pane = document.createElement('div');
        pane.className = 'pane ytm-pane';
        pane.id = PID;

        wv = document.createElement('webview');
        wv.className = 'browser-webview ytm-webview';
        wv.setAttribute('src', HOME);
        wv.setAttribute('partition', 'persist:mivis-browser');   // 로그인 세션 공유(브라우저 탭과 같은 것)
        wv.setAttribute('allowpopups', '');
        wv.setAttribute('webpreferences', 'backgroundThrottling=no');   // 숨어 있어도 타이머 유지

        pane.appendChild(wv);
        host.appendChild(pane);

        wv.addEventListener('dom-ready', function () {
            domReady = true; st.up = true; starting = false;
            startPoll();
            emit();
        });
        // 로그인이 풀렸거나 네트워크가 없으면 로드 자체가 실패한다 — 화면에 사유를 쓴다.
        wv.addEventListener('did-fail-load', function (e) {
            if (e && e.isMainFrame === false) return;      // 하위 프레임 실패는 흔하고 무해하다
            starting = false;
            st.loading = false; st.ok = false;
            st.title = ''; st.artist = '연결 실패';
            emit();
        });
        wv.addEventListener('destroyed', function () { teardown(); });

        // 오디오 소스로 등록 — 마스터 볼륨·덕킹·레벨 미터가 전부 여기에 걸린다.
        if (window.MivisAudio) window.MivisAudio.register(wv, 'music', 'YouTube Music');

        emit();
        return true;
    }

    function teardown() {
        stopPoll();
        if (window.MivisAudio && wv) { try { window.MivisAudio.unregister(wv); } catch (e) { /* noop */ } }
        wv = null; pane = null; domReady = false;
        st.up = false; st.ok = false; st.loading = true;
        emit();
    }

    // ════════════════════ 탭으로 보이기 ════════════════════

    /** 배경에 있던 그 웹뷰를 셸 탭으로 드러낸다. 새로 만들지 않는다(재생이 끊긴다). */
    function show() {
        if (!ensure()) return false;
        if (!tab) {
            var bar = document.getElementById('shell-tabs');
            if (bar) {
                tab = document.createElement('button');
                tab.className = 'shell-tab';
                tab.dataset.pane = PID;
                tab.title = 'YouTube Music';
                tabLabel = document.createElement('span');
                tabLabel.className = 'tab-label';
                tabLabel.textContent = 'YT Music';
                tab.appendChild(tabLabel);
                // 닫기(×)를 두지 않는다 — 닫으면 배경 재생까지 사라져 '언제든 틀 수 있는 상태'가
                // 깨진다. 다른 탭을 누르면 그냥 배경으로 돌아간다.
                tab.addEventListener('click', function () { window.activatePane(PID); });
                bar.appendChild(tab);
            }
        }
        window.activatePane(PID);
        return true;
    }

    // ════════════════════ 조작 ════════════════════
    // 전부 '사용자 제스처'로 보낸다(두 번째 인자 true). 안 그러면 자동재생 정책에 막힌다.

    function click(sel) {
        return exec('(function(){var e=document.querySelector(' + JSON.stringify(sel) + ');'
                  + 'if(!e)return false;e.click();return true;})()', true);
    }

    function toggle() { return click('#play-pause-button').then(refresh); }
    function next()   { return click('.next-button').then(refresh); }
    function prev()   { return click('.previous-button').then(refresh); }
    function repeat() { return click('.repeat').then(refresh); }

    /** 재생 중이면 그대로 둔다 — toggle 로 부르면 눌렀는데 꺼지는 일이 생긴다. */
    function play() {
        if (!st.paused && st.ok) return Promise.resolve(st);
        return toggle();
    }
    function pause() {
        if (st.paused) return Promise.resolve(st);
        return toggle();
    }

    /** 초 단위 탐색. YTM 진행바를 흉내 내지 않고 <video> 를 직접 옮긴다(정확하다). */
    function seek(sec) {
        var t = Math.max(0, Number(sec) || 0);
        return exec('(function(){var v=document.querySelector("video");if(!v)return false;'
                  + 'v.currentTime=' + t.toFixed(2) + ';return true;})()', true).then(refresh);
    }

    /** 음소거는 웹뷰 단위로 건다 — 페이지 안 volume 을 만지면 마스터 볼륨과 뒤엉킨다. */
    function mute(on) {
        if (!wv) return false;
        try {
            var v = (on == null) ? !wv.isAudioMuted() : !!on;
            wv.setAudioMuted(v);
            st.muted = v;
            emit();
            return v;
        } catch (e) { return false; }
    }

    // ════════════════════ 공개 ════════════════════

    window.MivisYTM = {
        ensure: ensure,
        show: show,
        play: play, pause: pause, toggle: toggle,
        next: next, prev: prev, repeat: repeat,
        seek: seek, mute: mute,
        refresh: refresh,
        state: function () { return st; },
        isUp: function () { return !!wv; },
        webview: function () { return wv; },
        onUpdate: function (fn) { if (typeof fn === 'function') { subs.push(fn); fn(st); } }
    };

    /** 빠른 도구의 'YT Music' 타일(apps.js action). 배경 웹뷰를 탭으로 드러낸다.
     *  <webview> 가 없는 환경(pywebview)에서는 평범한 브라우저 탭으로 물러난다. */
    window.openYtMusic = function () {
        if (show()) return true;
        if (typeof window.openBrowserTab === 'function') {
            window.openBrowserTab(HOME, 'YT Music');
            return true;
        }
        return false;
    };

    // 기동 직후가 아니라 조금 늦게 띄운다 — 첫 화면이 그려지기 전에 크로미움 프로세스를
    // 하나 더 만들면 시작이 눈에 띄게 느려진다. 사용자가 볼 것부터 보여주고 뒤에서 준비한다.
    document.addEventListener('DOMContentLoaded', function () {
        setTimeout(function () {
            try { ensure(); } catch (e) { /* webview 미지원 환경 — 패널이 '준비 안 됨'으로 표시 */ }
        }, 4000);
    });
})();
