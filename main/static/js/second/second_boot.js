/**
 * MIVIS 세컨드 스크린 — 연결 게이트.
 *
 * 설계서: MIVIS_부팅화면_요구사항설계서_v2.md §8
 *
 * 핵심 원칙: **세컨드는 초기화하지 않는다. 연결만 한다.**
 *   메인 창은 하위 시스템 6~9종을 기동하느라 10초가 걸리지만, 세컨드가 하는 일은
 *   "이미 도는 메인 프로세스에 붙는 것"뿐이다. 여기에 메인과 같은 단계 목록을 그리면
 *   거짓말이 되고, 3초짜리 연출을 넣으면 일부러 느리게 만드는 셈이다.
 *   정상 경로에서 이 오버레이는 1초 안에 사라진다.
 *
 * 단계는 **실제로 왕복이 일어나는 것만** 넣었다:
 *   bridge  window.mivisSecond 존재            (preload_second.js)
 *   main    deviceList() 왕복 성공             ← 메인 창이 살아 있다는 유일한 증거
 *   stats   첫 지표 스냅샷 도착                 (main.js 가 창 로드 직후 한 장 민다)
 *   cfg     ui.second 설정 로드                (임계값 등)
 *
 * ⚠ 설계서 §8.2 의 'VRM 렌더러 · 18 mesh' 는 넣지 않았다. 세컨드에 3D VRM 렌더러는
 *   없다 — 활성 캐릭터의 감정 초상 PNG 를 쓴다(second.js 주석 참조). 게다가 그 초상은
 *   메인 앱이 캐릭터를 푸시할 때(부팅 ~10초 지점) 도착하므로, 그걸 기다리면 세컨드가
 *   메인의 부팅 시간에 묶인다. 초상은 도착하는 대로 채워지고, 게이트는 기다리지 않는다.
 */
'use strict';

(function () {

    var MK = {
        wait: '<svg width="11" height="11" viewBox="0 0 24 24" fill="currentColor"><circle cx="12" cy="12" r="4"/></svg>',
        run:  '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6"><path d="M21 12a9 9 0 1 1-3-6.7"/></svg>',
        ok:   '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>',
        err:  '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.8" stroke-linecap="round"><path d="M12 7v6M12 17h.01"/></svg>'
    };

    var STEPS = [
        { k: 'bridge', n: '브리지 연결' },
        { k: 'main',   n: '메인 창 연결' },
        { k: 'stats',  n: '지표 구독' },
        { k: 'cfg',    n: '설정 로드' },
        // 세컨드 자신은 여기서 이미 준비가 끝났다. 그런데 **두 화면의 인트로는 같이 끝나야 한다** —
        // 세컨드는 연결만 하므로 2.6초면 되지만 메인은 하위 시스템 8종 때문에 7~18초다.
        // 먼저 열어 버리면 듀얼 모니터에서 한쪽만 살아난 채로 몇 초가 흐른다.
        { k: 'mainui', n: '메인 화면 준비' }
    ];

    /* 메인 창 유무의 **권위 있는 답은 main.js 의 py-request 타임아웃(6초)** 이다.
       그보다 먼저 끊으면, 메인 창이 죽은 게 아니라 단지 느릴 때(실측 1779ms — 메인 창의
       WS 가 Python 에 붙기를 기다린다) 거짓으로 '실행되어 있지 않습니다' 를 띄운다.
       여기 가드는 IPC 자체가 멎은 경우만 잡는 백스톱이라 그 위에 둔다. */
    var MAIN_PROBE_MS = 8000;
    var STATS_WAIT_MS = 4000;

    /* 메인 인트로를 기다리는 상한. 메인은 최악의 경우 백엔드 11.3초 + 게이트 대기 15초 ≈ 26초,
       필수 단계가 실패하면 사용자가 버튼을 누를 때까지 아예 진입하지 않는다.
       그때까지 대시보드를 잠가 두면 손해다 — 세컨드는 곁눈질 감시 화면이다. */
    var MAIN_WAIT_MS = 40000;

    var B = document.body, gate = null, elSteps = null, closed = false, solo = false;
    // 12초 안전망이 비켜설 때 — 실패 화면(다시 연결 단추가 거기 있다)과 메인 인트로 대기(상한 40초)는 각자 결말이 있다.
    var ownEnding = false;
    // 위에 덮인 인트로(boot_intro.js — 메인과 같은 그림, 소리 없음). 없거나 터져도 연결은 계속된다.
    var intro = null;
    function introCall(method, arg) {
        try { if (intro && typeof intro[method] === 'function') intro[method](arg); } catch (e) { /* noop */ }
    }
    var t0 = (window.performance && performance.now) ? performance.now() : Date.now();

    function $(id) { return document.getElementById(id); }
    function bridge() { return window.mivisSecond || null; }
    // 메인 준비 신호는 처음부터 듣는다 — 세컨드 창이 메인보다 늦게 뜨면(다시 열기·새로고침) main.js 가 로드 직후 바로
    // 보내는데, waitMainUi 에서야 구독하면 그 신호를 놓쳐 상한(40초)까지 기다렸다(최종 검수).
    var mainReadySeen = false;
    try {
        var _b0 = bridge();
        if (_b0 && _b0.onMainReady) _b0.onMainReady(function () { mainReadySeen = true; });
    } catch (e) { /* 구 preload */ }
    function byKey(k) { for (var i = 0; i < STEPS.length; i++) if (STEPS[i].k === k) return STEPS[i]; return null; }
    function esc(t) { return String(t == null ? '' : t).replace(/&/g, '&amp;').replace(/</g, '&lt;'); }

    function render() {
        if (!elSteps) return;
        elSteps.innerHTML = STEPS.map(function (s) {
            var st = s.state || 'wait';
            return '<div class="sgst ' + st + '"><span class="mk">' + MK[st] + '</span>' +
                   '<span>' + esc(s.n) + '</span>' +
                   '<span class="ms">' + esc(st === 'ok' ? (s.ok || '') : st === 'err' ? '실패' : '') + '</span></div>';
        }).join('');
    }

    function mark(k, state, detail) {
        var s = byKey(k); if (!s) return;
        s.state = state;
        if (detail) s.ok = detail;
        if (state === 'run') {
            $('sg-sub').innerHTML = '<b>' + esc(s.n) + '</b> 진행 중…';
            introCall('step', s.n);
        }
        render();
        try { if (window.JS2 && JS2.log) JS2.log.add(state === 'err' ? 'ERROR' : 'INFO',
            s.n + (state === 'ok' ? ' 완료' + (detail ? ' · ' + detail : '') : state === 'err' ? ' 실패' : ' 시작'),
            null, null); } catch (e) { /* 로그 모듈이 아직 없으면 조용히 넘어간다 */ }
    }

    function setLinkChip(state, text) {
        B.setAttribute('data-link', state);
        var t = $('link-text'); if (t) t.textContent = text;
    }

    /** 게이트를 닫고 패널을 데이터 도착 순서대로 순차 점등 (FR-SEC-02/03). */
    function openDashboard() {
        if (closed) return;
        closed = true;
        introCall('leave');      // 로고가 다가오며 사라진다 — 게이트(.5s 페이드)와 같이 걷힌다
        var panels = [].slice.call(document.querySelectorAll('.main .pnl'));
        var dock = document.querySelector('.dockbar');
        if (dock) panels.push(dock);
        panels.forEach(function (p, i) {
            p.style.setProperty('--lit-i', i);
            p.classList.add('lit');
        });
        B.setAttribute('data-gate', '0');
        window.__mivisSecondReady = true;
        try { document.dispatchEvent(new CustomEvent('mivis:second-ready', { detail: { solo: solo } })); }
        catch (e) { /* noop */ }
    }

    function fail(reason, code) {
        ownEnding = true;
        mark('main', 'err');
        $('sg-title').textContent = '메인 창을 찾을 수 없습니다';
        $('sg-sub').innerHTML = '<b style="color:var(--dang)">' + esc(reason) + '</b>';
        // 원인 코드를 남긴다 — '연결 실패' 만 보고는 무엇을 고쳐야 할지 알 수 없다.
        $('sg-hint').textContent = '단독 모드에서는 기기 제어와 로그만 사용할 수 있습니다.' +
            (code ? '  (' + code + ')' : '');
        $('sg-acts').hidden = false;
        introCall('reveal', reason);   // 인트로를 걷고 분기(메인 창 실행·단독 모드·다시 연결)를 보인다
        setLinkChip('err', '연결 실패');
        try { if (window.JS2 && JS2.log) JS2.log.add('ERROR', '메인 창 연결 실패 — ' + reason +
            (code ? ' [' + code + ']' : ''), null, null); } catch (e) { /* noop */ }
    }

    function done() {
        $('sg-title').textContent = '연결 완료';
        $('sg-sub').innerHTML = '<b>메인 창과 동기화되었습니다.</b>';
        setLinkChip('on', '메인 창 연동 중');
        setTimeout(openDashboard, 320);
    }

    /* ── 연결 절차 ─────────────────────────────────────────────────────────── */

    function run() {
        STEPS.forEach(function (s) { delete s.state; delete s.ok; });
        $('sg-acts').hidden = true;
        $('sg-hint').textContent = '';
        $('sg-title').textContent = '메인 창을 기다리는 중';
        setLinkChip('wait', '메인 창 연결 중');
        render();

        var b = bridge();
        mark('bridge', 'run');
        if (!b) {
            // D-5 단독 실행 — preload 가 없다(브라우저로 연 경우 등). 연결 자체가 불가능하다.
            mark('bridge', 'err');
            fail('브리지가 없습니다 (창을 MIVIS 로 실행해야 합니다)', 'no-bridge');
            return;
        }
        mark('bridge', 'ok', '준비됨');

        /* 메인 창이 살아 있는가 — **Electron 에 직접 묻는다.**
           예전엔 deviceList() 왕복으로 판정했는데, 그 경로는 메인 렌더러의 WS 를 타고
           Python 까지 간다. '메인 창이 있나'를 묻고서 실제로는 '백엔드가 떴나'를 재고 있었고,
           백엔드 WS 가 수 초 걸리는 탓에 멀쩡한 실행에서 6초 타임아웃 → 거짓 실패가 났다.
           (실측: 어떤 날은 1779ms 로 통과, 어떤 날은 timeout — 순전히 운이었다.)
           지금은 mainAlive() 가 Python 없이 1ms 안에 답한다. */
        mark('main', 'run');
        var mt0 = now();
        var settled = false;
        var guard = setTimeout(function () {
            if (settled) return;
            settled = true;
            fail('메인 프로세스가 응답하지 않습니다', 'probe-guard ' + MAIN_PROBE_MS + 'ms');
        }, MAIN_PROBE_MS);

        var probe = b.mainAlive ? b.mainAlive()
                                : Promise.resolve(true);   // 구 preload — 판정 불가면 통과시킨다
        Promise.resolve(probe).then(function (alive) {
            if (settled) return;
            settled = true;
            clearTimeout(guard);
            if (!alive) { fail('메인 창이 실행되어 있지 않습니다', 'no_main'); return; }
            mark('main', 'ok', Math.round(now() - mt0) + 'ms');
            waitStats();
        }, function () {
            if (settled) return;
            settled = true;
            clearTimeout(guard);
            fail('메인 프로세스 호출이 거부되었습니다', 'reject');
        });
    }

    function now() { return (window.performance && performance.now) ? performance.now() : Date.now(); }

    function waitStats() {
        mark('stats', 'run');
        var b = bridge(), got = false, st0 = now();
        var finish = function (detail) {
            if (got) return; got = true;
            mark('stats', detail ? 'ok' : 'err', detail);
            loadCfg();
        };
        try { b.onStats(function () { finish(Math.round(now() - st0) + 'ms'); }); }
        catch (e) { /* noop */ }
        // 메인이 이미 첫 스냅샷을 보낸 뒤라면 다시 오지 않는다(1초 주기라 곧 온다).
        setTimeout(function () { if (!got) finish('지연'); }, STATS_WAIT_MS);
    }

    function loadCfg() {
        mark('cfg', 'run');
        var b = bridge();
        Promise.resolve(b.config ? b.config() : {}).then(function (cfg) {
            var n = cfg ? Object.keys(cfg).length : 0;
            mark('cfg', 'ok', n ? n + '항목' : '기본값');
            waitMainUi();
        }, function () { mark('cfg', 'ok', '기본값'); waitMainUi(); });
    }

    /** 메인 인트로가 끝나기를 기다린다 — 두 화면이 같은 순간에 열리도록. */
    function waitMainUi() {
        ownEnding = true;               // 이 대기에는 자기 상한(MAIN_WAIT_MS)이 있다
        mark('mainui', 'run');
        $('sg-sub').innerHTML = '<b>메인 화면</b> 준비를 기다리는 중…';
        var b = bridge(), got = false, w0 = now();
        var go = function (detail, state) {
            if (got) return; got = true;
            mark('mainui', state || 'ok', detail);
            done();
        };
        if (mainReadySeen) { go('이미 준비됨'); return; }
        try {
            if (b.onMainReady) b.onMainReady(function () { go(Math.round(now() - w0) + 'ms'); });
            else go('신호 없음');        // 구 preload — 기다릴 방법이 없으면 기다리지 않는다
        } catch (e) { go('신호 없음'); }
        setTimeout(function () {
            if (got) return;
            // 메인이 필수 실패로 멈춰 서 있을 수 있다. 대시보드를 영영 잠가 두지 않는다.
            go('메인 지연 — 먼저 시작', 'err');
        }, MAIN_WAIT_MS);
    }

    /* ── 단독 모드 (§8.3 FR-SEC-07~10) ─────────────────────────────────────── */

    function goSolo() {
        solo = true;
        STEPS.forEach(function (s) { if (s.state !== 'ok') { s.state = 'err'; } });
        render();
        setLinkChip('solo', '단독 모드');
        try {
            if (window.JS2 && JS2.shell) {
                JS2.shell.say('메인 창 없이 도는 중. 기기 제어랑 로그만 됨.');
            }
            if (window.JS2 && JS2.log) {
                JS2.log.add('WARN', '단독 모드 — 메인 창 연결 없이 기기 제어·로그만 동작', null, null);
            }
        } catch (e) { /* noop */ }
        openDashboard();
    }

    document.addEventListener('DOMContentLoaded', function () {
        gate = $('sgate');
        elSteps = $('sg-steps');
        if (!gate || !elSteps) return;
        // 소리는 메인 화면만 낸다 — 두 창이 같은 순간에 울리면 겹친다.
        var introEl = $('second-intro');
        if (introEl && window.MivisIntro) {
            try { intro = window.MivisIntro.mount(introEl, { sound: false }); } catch (e) { intro = null; }
        }

        $('sg-solo').addEventListener('click', goSolo);
        $('sg-retry').addEventListener('click', run);
        $('sg-launch').addEventListener('click', function () {
            // 메인 창은 세컨드가 띄울 수 없다(같은 Electron 앱의 다른 창이고, 죽었다면
            // 프로세스 자체가 없다). 정직하게 안내하고 재연결만 제공한다.
            $('sg-hint').textContent = 'MIVIS 를 다시 실행해 주세요 (python run.py). 실행되면 [다시 연결] 을 누르세요.';
        });

        // second.js 보다 먼저 돌아야 패널 점등 클래스가 어긋나지 않는다(스크립트 순서로 보장).
        run();

        /* 안전망: 어떤 이유로든 12초 안에 결론이 안 나면 대시보드를 연다.
           세컨드는 곁눈질 감시 화면이다 — 연결이 안 됐다고 화면 자체를 잠가 두면 손해다. */
        setTimeout(function () {
            // 실패 화면을 12초 뒤 강제로 닫으면 [다시 연결]을 누를 곳이 없어지고, 메인 인트로 대기(40초)보다 먼저
            // 열면 두 화면 인트로가 따로 끝났다(감사).
            if (!closed && !ownEnding) {
                try { if (window.JS2 && JS2.log) JS2.log.add('WARN', '연결 확인 지연 — 화면을 먼저 엽니다', null, null); }
                catch (e) { /* noop */ }
                openDashboard();
            }
        }, 12000);
    });
})();
