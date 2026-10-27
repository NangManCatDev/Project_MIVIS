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
        settling: true,   // 아직 길이를 못 얻었는가(전환 직후·로딩 중)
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
        // ── 진행/길이의 1순위 출처: YTM 이 스스로 그리는 시간 표시("2:17 / 2:40") ──
        // 한 문자열이라 위치와 길이가 **애초에 같은 곡의 것**이다. <video> 를 직접 읽으면
        // 곡이 넘어가는 동안 '새 길이 + 옛 위치' 같은 짝이 나오는데 여기서는 그럴 수 없다.
        // 못 읽으면 -1 을 돌려 아래에서 <video> 로 물러난다.
        + "var pt=function(x){x=String(x||'').trim();if(!/^[0-9]+(:[0-9]{1,2})+$/.test(x))return -1;"
        + "var p=x.split(':').map(Number);if(p.some(isNaN))return -1;"
        + "var s=0;for(var i=0;i<p.length;i++)s=s*60+p[i];return s;};"
        + "var tp=g('.time-info').split('/');"
        + "var bcur=tp.length===2?pt(tp[0]):-1,bdur=tp.length===2?pt(tp[1]):-1;"
        + "return {ok:!!v,loading:!ti,"
        + "title:ti,artist:g('.byline'),art:im?String(im.src||''):'',"
        + "bcur:bcur,bdur:bdur,"
        // 폴백용 <video> 값. duration 은 로드 전 NaN 이다 — ||0 으로 눌러 NaN 이 새지 않게.
        + "paused:v?!!v.paused:true,cur:v?(v.currentTime||0):0,dur:v?(v.duration||0):0,"
        + "muted:v?!!v.muted:false,rs:v?(v.readyState||0):0,"
        + "repeatMode:rp?String(rp.getAttribute('aria-label')||''):''};"
        + "}catch(e){return {ok:false,loading:true,err:String(e&&e.name)};}})()";

    // ── 진행/길이를 어떻게 정하나 ──
    // 처음에는 <video> 의 currentTime/duration 을 조합했다. 그런데 곡이 넘어가는 동안 그
    // 요소는 '새 길이 + 옛 위치' 같은 어긋난 짝을 잠시 들고 있다(실측: 실제 2:45 곡이
    // 4:03/4:43 으로 표시됐다). currentSrc·제목·readyState 로 그 순간을 골라내려 했지만,
    // 신호마다 바뀌는 시점이 달라 손잡이가 오히려 더 왔다갔다했다.
    //
    // 그래서 **YTM 이 스스로 그리는 시간 표시를 그대로 읽는다.** "2:17 / 2:40" 은 한
    // 문자열이라 위치와 길이가 애초에 같은 곡의 것이다 — 어긋난 짝이 만들어질 수가 없다.
    // 그 화면은 사용자가 YTM 에서 보는 것과도 정확히 같다.
    //
    // 못 읽을 때만(표시가 아직 비었거나 형식이 다를 때) <video> 로 물러나고, 그때는
    // readyState 와 cur ≤ dur 로 한 번 더 거른다.
    var READY_ENOUGH = 3;
    var fails = 0;
    var seekHoldUntil = 0;      // 탐색 직후, 실제 위치가 목표에 닿을 때까지 목표를 유지
    // 표시가 따라오는 데 실측 ~300ms 였다. 버퍼링·느린 기기를 감안해 넉넉히 잡는다 —
    // 짧으면 유예가 먼저 끝나 손잡이가 탐색 전 자리로 되돌아간다.
    var SEEK_HOLD_MS = 2500;

    // refresh 는 두 곳에서 부른다 — 0.5초 폴링과, 조작(재생/다음/탐색) 직후. 그래서 응답이
    // **겹칠 수 있다.** 먼저 보낸 요청이 늦게 도착하면 옛 값이 새 값을 덮어써서 진행바가
    // 앞뒤로 튄다(곡을 넘길 때처럼 요청이 몰리는 순간에 잘 난다). 순번을 매겨 늦게 온
    // 옛 응답은 버린다.
    var reqSeq = 0, doneSeq = 0;

    function refresh() {
        var my = ++reqSeq;
        return exec(POLL_JS).then(function (r) {
            if (my <= doneSeq) return st;      // 더 새 응답이 이미 반영됐다
            doneSeq = my;
            // 폴링이 실패해도 알던 것을 버리지 않는다. 예전엔 3회 실패에 settling 을 세웠는데,
            // settling 은 '길이를 아직 모른다' 는 뜻이라 의미가 섞였다 — 잠깐 응답이 없었다는
            // 이유로 **사용자의 슬라이더 조작이 무시되고** 손잡이가 옛 자리로 되돌아갔다.
            // 웹뷰가 정말 죽으면 destroyed → teardown 이 up=false 로 알려 준다.
            if (!r) { fails++; return st; }
            fails = 0;

            var keys = ['ok', 'loading', 'title', 'artist', 'art', 'paused', 'repeatMode'];
            for (var i = 0; i < keys.length; i++) {
                var k = keys[i];
                if (r[k] !== undefined && st[k] !== r[k]) st[k] = r[k];
            }
            // 음소거는 웹뷰 단위다(mute()). <video>.muted 는 늘 false 라 그 값으로 덮으면 0.5초 안에 아이콘이
            // '소리 켜짐'으로 돌아가고, 다시 누르면 오히려 켜졌다(감사). 웹뷰에 직접 묻는다.
            try { st.muted = !!wv.isAudioMuted(); } catch (e) { /* noop */ }

            // 위치·길이는 **반드시 한 곳에서 짝으로** 가져온다. 두 출처를 섞으면 곡이
            // 넘어가는 순간 어긋난 짝이 만들어진다(그게 손잡이가 왔다갔다한 원인이다).
            var cur = -1, dur = -1;
            if (r.bdur > 0 && r.bcur >= 0 && r.bcur <= r.bdur + 1) {
                cur = r.bcur; dur = r.bdur;                     // YTM 표시 — 언제나 짝이 맞는다
            } else if (!(st.dur > 0) && r.rs >= READY_ENOUGH && r.dur > 0 && r.cur <= r.dur + 1) {
                // <video> 폴백은 **아직 아무것도 모를 때만** 쓴다(첫 로드, 표시가 없는 플레이어).
                // 이미 곡을 따라가는 중에 여기로 물러나면, 표시가 잠깐 비는 전환 순간에
                // '새 길이 + 옛 위치' 를 그대로 받아들여 손잡이가 튄다 — 실제로 그랬다.
                cur = r.cur; dur = r.dur;
            }

            if (dur > 0) {
                st.dur = dur;
                var c = Math.max(0, Math.min(cur, dur));
                // 방금 탐색했다면 실제 위치가 목표 근처로 올 때까지 목표를 유지한다.
                // 안 그러면 손을 뗀 순간 손잡이가 **탐색 전 자리로 되돌아갔다가** 다시 간다.
                // 탐색 직후 <video> 는 바로 옮겨지지만 YTM 표시는 뒤늦게 따라온다(실측 ~300ms).
                // 유예는 그 지연을 넉넉히 덮되(SEEK_HOLD_MS), 표시가 목표 부근에 닿으면
                // 그 즉시 푼다 — 실제로 탐색이 실패했다면 유예가 끝나고 진실이 드러난다.
                if (Date.now() >= seekHoldUntil || Math.abs(c - st.cur) < 3) {
                    st.cur = c;
                    seekHoldUntil = 0;
                }
            }
            // 짝을 못 얻었으면 **알던 값을 그대로 둔다.** 0 으로 지우면 '—' 가 깜빡이고,
            // 한쪽만 갱신하면 어긋난 짝이 된다. 잠깐 멈춰 있는 편이 둘 다보다 낫다.
            st.settling = !(st.dur > 0);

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
        // 렌더러가 죽으면(크래시·메모리 부족) destroyed 는 오지 않는다 — 폴링이 null 만 받아 '재생 중'으로 얼고
        // 진행바만 흘렀다(감사). 정지로 표시하고 다시 띄운다(탭·자리는 그대로).
        wv.addEventListener('render-process-gone', function () {
            st.paused = true; st.loading = true; emit();
            var dead = wv;
            setTimeout(function () { try { if (dead === wv) dead.reload(); } catch (e) { teardown(); } }, 1000);
        });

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

    /** 초 단위 탐색. YTM 진행바를 흉내 내지 않고 <video> 를 직접 옮긴다(정확하다).
     *
     *  길이를 아직 모르면(곡 전환 중) 아무것도 하지 않는다 — 그때의 길이는 옛 곡의 것일 수
     *  있어서, 그 값으로 계산한 위치로 뛰면 엉뚱한 데로 간다("갑자기 이동"의 원인).
     *
     *  화면은 **먼저** 목표로 옮긴다. 응답을 기다렸다 옮기면 손을 뗀 뒤 손잡이가 잠깐 옛
     *  자리로 돌아갔다가 다시 가는 왕복이 보인다. */
    function seek(sec) {
        if (!(st.dur > 0)) return Promise.resolve(st);
        var t = Math.max(0, Math.min(Number(sec) || 0, st.dur));
        st.cur = t;
        seekHoldUntil = Date.now() + SEEK_HOLD_MS;
        emit();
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
