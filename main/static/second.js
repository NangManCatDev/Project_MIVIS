/**
 * JARVIS 세컨드 스크린 — 셸 (§3.6 캐릭터 상태바 · §3.7 상단바 · §5 메인 창 연동)
 *
 * 요구사항 대응
 *   FR-TOP-01~06  피벗 / VRM / 설정 / 종료(hover 시에만 경고색) / 시계 / 연동 상태
 *   FR-CHR-01~05  VRM 슬롯 · 상태+자막 · 발화 파형 · 능동 알림 · 지연/세션/가동
 *   FR-DTL-05     로그 ↔ 기기 상세 뷰 전환
 *   IPC-01~06     지표 단일 수집 수신 · 캐릭터 상태 수신 · 기기 이벤트 송신 ·
 *                 세션/지연 수신 · 창 상태 영속 · 단독 실행
 *   NFR-MOT-01    transform/opacity 만 — 파형은 scaleY, height 를 건드리지 않는다
 *   NFR-PRF-01/02 유휴 시 애니메이션 루프 정지 (발화 중에만 rAF)
 *
 * 결정 사항 반영
 *   D-1 가로 FHD 기준, 피벗(세로)은 토글로 지원
 *   D-5 메인 창이 없어도 단독 실행 — 지표·로그·기기는 그대로, 연동 값만 '—'
 *   D-6 캐릭터 능동 알림 = 임계 초과·기기 장애일 때만 + 쿨다운
 *   D-7 세컨드가 보이지 않으면 VRM 렌더 루프 정지
 */
'use strict';

window.JS2 = window.JS2 || {};

(function () {
    var WAVE_BARS = 52;
    var ALERT_COOLDOWN_MS = 60000;      // D-6 같은 사유 반복 발화 억제
    var LINK_TIMEOUT_MS = 8000;         // 메인 창 신호가 이 시간 끊기면 '대기'로

    var reduceMotion = window.matchMedia
        && window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    var state = 'idle';
    var speaking = false;
    var typeTimer = 0;
    var waveRaf = 0;
    var lastAlertAt = {};
    var linkTimer = 0;
    var vrmOn = true;

    function bridge() { return window.jarvisSecond || null; }
    function $(id) { return document.getElementById(id); }

    // ════════════════════ 상단바 ════════════════════

    var DOW = ['일', '월', '화', '수', '목', '금', '토'];
    function tickClock() {
        var t = new Date();
        var p = function (n) { return String(n).padStart(2, '0'); };
        $('clk-time').textContent = p(t.getHours()) + ':' + p(t.getMinutes()) + ':' + p(t.getSeconds());
        $('clk-date').textContent = t.getFullYear() + '.' + p(t.getMonth() + 1) + '.' + p(t.getDate())
            + ' (' + DOW[t.getDay()] + ')';
    }

    function setLink(on) {
        document.body.setAttribute('data-link', on ? 'on' : 'off');
        $('link-text').textContent = on ? '메인 창 연동 중' : '메인 창 연결 대기';
        clearTimeout(linkTimer);
        if (on) linkTimer = setTimeout(function () { setLink(false); }, LINK_TIMEOUT_MS);
    }

    function setPivot(on) {
        document.body.setAttribute('data-pivot', on ? '1' : '0');
        $('btn-pivot').setAttribute('aria-pressed', String(!!on));
        var b = bridge();
        if (b && b.saveState) b.saveState({ pivot: !!on });
        if (b && b.setPivot) b.setPivot(!!on);
        JS2.log.add('INFO', '피벗 모드 ' + (on ? 'ON' : 'OFF'), null, null);
    }

    function setVrm(on) {
        vrmOn = !!on;
        $('btn-vrm').setAttribute('aria-pressed', String(vrmOn));
        $('char-role').textContent = (vrmOn ? 'VRM 모드' : '표시 전용') + ' · 세컨드 스크린';
        paintPortrait();
        var b = bridge();
        if (b && b.saveState) b.saveState({ vrm: vrmOn });
        JS2.log.add('INFO', 'VRM 모드 ' + (vrmOn ? 'ON' : 'OFF'), null, null);
    }

    // ── FR-CHR-01 VRM 슬롯 썸네일 ────────────────────────────────────────────
    // 3D VRM 렌더러 대신 활성 캐릭터의 감정별 초상(characters/<이름>/<감정>.png)을 쓴다.
    // 설계서 §1.3 이 'VRM 모델 자체의 디자인·리깅'을 비목표로 뒀고, FR-CHR-01 이 요구하는 것도
    // 64px '썸네일'이다. 실제 3D 렌더러가 들어오면 이 슬롯을 캔버스로 바꾸면 된다
    // (미표시 시 루프 정지 계약 = 아래 visibilitychange 는 이미 준비돼 있다).
    var portrait = { base: null, emotions: null, emotion: 'neutral' };

    function paintPortrait() {
        var img = $('vrm-img'), ph = $('vrm-ph');
        if (!portrait.base || !vrmOn) {
            img.hidden = true;
            ph.hidden = false;
            ph.textContent = vrmOn ? 'VRM\nSLOT' : 'VRM\nOFF';
            return;
        }
        var e = portrait.emotion;
        if (portrait.emotions && portrait.emotions.indexOf(e) < 0) {
            e = portrait.emotions.indexOf('neutral') >= 0 ? 'neutral' : portrait.emotions[0];
        }
        var src = portrait.base.replace(/\/+$/, '') + '/' + e + '.png';
        if (img.getAttribute('src') === src) { img.hidden = false; ph.hidden = true; return; }
        // 이미지가 실제로 로드된 뒤에만 라벨을 감춘다 — 없는 파일이면 빈 칸이 남지 않게.
        var pre = new Image();
        pre.onload = function () { img.src = src; img.hidden = false; ph.hidden = true; };
        pre.onerror = function () { img.hidden = true; ph.hidden = false; };
        pre.src = src;
    }

    function setPortrait(base, emotions, emotion) {
        if (base) portrait.base = base;
        if (Array.isArray(emotions) && emotions.length) portrait.emotions = emotions;
        if (emotion) portrait.emotion = emotion;
        paintPortrait();
    }

    // ════════════════════ 중앙 패널 뷰 전환 (FR-DTL-05) ════════════════════

    function setView(v) {
        document.body.setAttribute('data-view', v);
        $('view-log').hidden = v !== 'log';
        $('view-dev').hidden = v !== 'dev';
        $('v-log').setAttribute('aria-selected', String(v === 'log'));
        $('v-dev').setAttribute('aria-selected', String(v === 'dev'));
        if (v === 'log') setMidHeader('시스템 로그', null);
    }

    function setMidHeader(title, tag) {
        $('h-mid').textContent = title;
        var el = $('mid-tag');
        if (!tag) { el.hidden = true; return; }
        el.hidden = false;
        el.className = 'stag ' + tag.cls;
        el.textContent = tag.text;
    }

    // ════════════════════ 캐릭터 상태바 (§3.6) ════════════════════

    var STATE_LABEL = { idle: '대기 중', listening: '듣는 중', thinking: '생각 중', speaking: '응답 중' };
    var stateSeq = 0;          // 상태가 바뀔 때마다 증가 — 능동 알림의 자동 복귀 판정에 쓴다

    function setState(s) {
        if (!STATE_LABEL[s]) return;
        state = s;
        stateSeq++;
        document.body.setAttribute('data-state', s);
        $('state-label').textContent = STATE_LABEL[s];      // aria-live 로 통지 (NFR-A11Y-03)
        speaking = s === 'speaking';
        if (speaking) startWave(); else stopWave();
    }

    /** FR-CHR-02 자막 타이핑 출력 */
    function say(text, isAlert) {
        var el = $('subtitle');
        clearInterval(typeTimer);
        el.classList.toggle('alert', !!isAlert);

        var s = String(text == null ? '' : text);
        if (reduceMotion) { el.textContent = s; return; }

        el.textContent = '';
        var i = 0;
        typeTimer = setInterval(function () {
            el.textContent = s.slice(0, ++i);
            if (i >= s.length) {
                clearInterval(typeTimer);
                el.appendChild(cursor());
            }
        }, 26);
    }
    function cursor() {
        var c = document.createElement('span');
        c.className = 'cur';
        return c;
    }

    /** FR-CHR-04 능동 알림 — 임계 초과·기기 장애 시 캐릭터가 먼저 발화 (D-6 쿨다운) */
    function alertOnce(key, text) {
        var now = Date.now();
        if (lastAlertAt[key] && now - lastAlertAt[key] < ALERT_COOLDOWN_MS) return;
        lastAlertAt[key] = now;
        say(text, true);
        setState('speaking');
        // 자기가 켠 발화만 되돌린다 — 그 사이 메인 창이 상태를 바꿨으면(진짜 응답 시작 등)
        // stateSeq 가 달라지므로 건드리지 않는다.
        var mine = stateSeq;
        setTimeout(function () {
            if (mine === stateSeq && state === 'speaking') setState('idle');
        }, 3200);
    }

    // FR-CHR-03 파형 — 발화 중에만 활성. transform 만 건드린다(NFR-MOT-01).
    function buildWave() {
        var w = $('wave');
        w.textContent = '';
        for (var i = 0; i < WAVE_BARS; i++) {
            var b = document.createElement('i');
            b.style.height = '18px';
            b.style.transform = 'scaleY(.11)';
            w.appendChild(b);
        }
    }
    function startWave() {
        if (reduceMotion || waveRaf) return;
        var bars = $('wave').children;
        var loop = function (t) {
            for (var i = 0; i < bars.length; i++) {
                var v = .11 + Math.abs(Math.sin(i * .42 + t / 180)) * .78 * (.45 + Math.random() * .55);
                bars[i].style.transform = 'scaleY(' + v.toFixed(3) + ')';
            }
            waveRaf = requestAnimationFrame(loop);
        };
        waveRaf = requestAnimationFrame(loop);
    }
    function stopWave() {
        if (waveRaf) { cancelAnimationFrame(waveRaf); waveRaf = 0; }
        var bars = $('wave').children;
        for (var i = 0; i < bars.length; i++) bars[i].style.transform = 'scaleY(.11)';
    }

    function fmtUptime(sec) {
        sec = Math.floor(sec || 0);
        var d = Math.floor(sec / 86400), hr = Math.floor((sec % 86400) / 3600), m = Math.floor((sec % 3600) / 60);
        if (d) return d + '일';
        if (hr) return hr + '시간';
        return m + '분';
    }

    // ════════════════════ 메인 창 연동 (§5) ════════════════════

    /** 메인 → 세컨드 (IPC-02 / IPC-04) */
    function onCharMessage(m) {
        if (!m) return;
        setLink(true);

        switch (m.type) {
            case 'state':
                setState(m.state);
                break;
            case 'say':
                say(m.text);
                if (m.emotion) setPortrait(null, null, m.emotion);
                if (m.state) setState(m.state);
                break;
            case 'meta':
                if (m.name) $('char-name').textContent = m.name;
                if (m.imageBase || m.emotions || m.emotion) {
                    setPortrait(m.imageBase, m.emotions, m.emotion);
                }
                if (m.latencyMs != null) {
                    var el = $('stat-latency');
                    el.textContent = m.latencyMs + ' ms';
                    el.className = 'v3 mono ' + (m.latencyMs < 400 ? 'ok' : m.latencyMs < 1200 ? '' : 'warn');
                }
                if (m.sessions != null) $('stat-sessions').textContent = String(m.sessions);
                break;
            case 'device':                                  // 백엔드가 민 기기 상태 변경
                JS2.devices.applyUpdate(m.device || {});
                break;
            case 'frame':                                  // 카메라 미리보기 프레임
                JS2.devices.applyFrame(m.frame || {});
                break;
            case 'log':
                JS2.log.add(m.level || 'INFO', m.message, m.deviceId || null, m.deviceName || null);
                break;
            case 'ping':
                break;
        }
    }

    /** 세컨드 → 메인 (IPC-03) — 기기 이벤트를 메인 대화 컨텍스트로 */
    function reportToMain(payload) {
        var b = bridge();
        if (b && b.reportEvent) { try { b.reportEvent(payload); } catch (e) { /* noop */ } }
    }

    // ════════════════════ 부팅 ════════════════════

    function wireTopbar() {
        $('btn-pivot').addEventListener('click', function () {
            setPivot(document.body.getAttribute('data-pivot') !== '1');
        });
        $('btn-vrm').addEventListener('click', function () { setVrm(!vrmOn); });
        $('btn-settings').addEventListener('click', function () {
            var b = bridge();
            if (b && b.openSettings) b.openSettings();
            else say('설정은 메인 창에서 열림.');
        });
        $('btn-exit').addEventListener('click', function () {
            var b = bridge();
            if (b && b.exit) b.exit();
        });
        $('btn-back').addEventListener('click', function () {
            var b = bridge();
            if (b && b.backToMain) b.backToMain();
        });
        $('v-log').addEventListener('click', function () { setView('log'); });
        $('v-dev').addEventListener('click', function () {
            setView('dev');
            // force — 내용이 그대로여도 헤더(기기명·연결 배지)는 다시 세워야 한다
            JS2.devices.renderDetail(true);
        });
    }

    function wireKeys() {
        // 키보드만으로 전 기능 도달 (§8 수용 기준)
        document.addEventListener('keydown', function (e) {
            if (e.target && /^(INPUT|SELECT|TEXTAREA)$/.test(e.target.tagName)) return;
            if (e.key === 'l' || e.key === 'ㅣ') setView('log');
            else if (e.key === 'd' || e.key === 'ㅇ') setView('dev');
            else if (e.key === 'p') setPivot(document.body.getAttribute('data-pivot') !== '1');
            else if (e.key === 'v') setVrm(!vrmOn);
            else if (e.key === '/') { e.preventDefault(); setView('log'); $('log-search').focus(); }
        });
    }

    function wireBridge() {
        var b = bridge();
        if (!b) {
            // D-5 단독 실행 — 연동 값은 '—' 로 두고 나머지는 정상 동작
            JS2.log.add('WARN', '메인 프로세스 브리지 없음 — 단독 표시 모드', null, null);
            return;
        }
        if (b.onStats) b.onStats(function (s) {
            JS2.metrics.apply(s);
            if (s && s.uptime != null) $('stat-uptime').textContent = fmtUptime(s.uptime);
        });
        if (b.onChar) b.onChar(onCharMessage);
        if (b.onDeviceUpdate) b.onDeviceUpdate(function (d) { JS2.devices.applyUpdate(d || {}); });
    }

    function restore() {
        var b = bridge();
        if (!(b && b.getState)) return Promise.resolve();
        return Promise.resolve(b.getState()).then(function (st) {
            if (!st) return;
            if (st.pivot) {
                document.body.setAttribute('data-pivot', '1');
                $('btn-pivot').setAttribute('aria-pressed', 'true');
            }
            if (st.vrm === false) setVrm(false);
            // 싱글모니터: 메인 창으로 돌아갈 길을 열어 둔다(듀얼에선 불필요해 숨김)
            if (st.single) {
                $('btn-back').hidden = false;
                $('char-role').textContent = ($('btn-vrm').getAttribute('aria-pressed') === 'true'
                    ? 'VRM 모드' : '표시 전용') + ' · 단일 모니터 전환';
            }
        }).catch(function () { /* noop */ });
    }

    function loadConfig() {
        var b = bridge();
        if (!(b && b.config)) return Promise.resolve({});
        return Promise.resolve(b.config()).catch(function () { return {}; });
    }

    function boot() {
        buildWave();
        stopWave();
        tickClock();
        setInterval(tickClock, 1000);                       // FR-TOP-05 초 단위

        JS2.log.init();
        JS2.devices.init();
        setView('log');
        wireTopbar();
        wireKeys();

        JS2.metrics.init();
        // FR-CHR-04 임계 초과 → 캐릭터 능동 발화 + 로그 (색·배지는 metrics 가 처리 → 3중 통지)
        JS2.metrics.onThreshold(function (ev) {
            JS2.log.add(ev.level === 'crit' ? 'ERROR' : 'WARN',
                ev.name + ' 사용률 ' + ev.pct + '% — ' + ev.label + ' 임계 초과', null, null);
            alertOnce('metric:' + ev.key + ':' + ev.level,
                ev.name + ' ' + ev.pct + '%까지 올라왔음. ' + (ev.level === 'crit' ? '지금 정리해야 함.' : '지켜보는 중.'));
        });

        // 브리지 구독은 config 를 기다리지 않는다 — 메인 프로세스가 창 로드 직후 밀어 주는
        // 첫 지표 스냅샷을 놓치면 1초 동안 '—' 로 남는다.
        wireBridge();
        restore();
        loadConfig().then(function (cfg) { JS2.metrics.configure(cfg || {}); });

        JS2.log.add('OK', '세컨드 스크린 준비 완료', null, null);
        say('세컨드 스크린 붙었음. 기기랑 지표는 여기서 봄.');

        // NFR-PRF-02 / D-7 — 창이 가려지면 애니메이션 루프를 멈춘다
        document.addEventListener('visibilitychange', function () {
            if (document.hidden) stopWave();
            else if (speaking) startWave();
        });
    }

    // 다른 모듈이 쓰는 셸 API
    window.JS2.shell = {
        say: say,
        alert: function (t) { alertOnce('device:' + t, t); },
        setState: setState,
        setView: setView,
        setMidHeader: setMidHeader,
        reportToMain: reportToMain
    };

    document.addEventListener('DOMContentLoaded', boot);
})();
