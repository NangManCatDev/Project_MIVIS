/**
 * MIVIS 부팅 화면 — 원형 HUD.
 *
 * 설계서: MIVIS_부팅화면_요구사항설계서_v2.md (시각 구조)
 *         MIVIS_로딩화면_요구사항설계서_v2.md (단계·배관, 실측 기반)
 *
 * ⚠ 이 파일이 존재하는 이유:
 *   예전에는 preload.js 가 DOMContentLoaded + **1800ms 고정**으로 오버레이를 닫았다.
 *   실측상 서비스 초기화는 그로부터 약 8.6초 뒤에 끝난다 — 즉 사용자는 준비되지 않은
 *   화면을 8.6초 동안 보고 있었다. 그래서 **타이머로 닫지 않는다.** 아래 함수로만 닫는다.
 *
 *     window.bootStep({key, state, detail, ms})   단계 하나의 상태
 *     window.bootLog({level, tag, msg})           부팅 로그 한 줄
 *     window.bootDone({elapsedMs})                백엔드가 자기 순서를 끝냈다
 *
 *   ⚠ bootDone == 진입이 아니다. 음성 엔진은 백엔드 시퀀스 **밖**(백그라운드 스레드)에서
 *     돌아 7초쯤 늦게 끝난다. 진입은 **모든 게이트 단계가 확정된 뒤**에 일어난다.
 *
 *   보내는 쪽은 셋이고 전부 **이미 있던 길**이다(새 채널을 만들지 않았다):
 *     · Python 백엔드 : ws_gui._send("bootStep"/"bootLog"/"bootDone", …)
 *     · Electron 메인 : ipcRenderer 'boot:step' → preload 가 중계
 *     · 렌더러 자신   : 이 파일과 live2d.js 가 직접 호출
 *
 * 두 가지가 **일부러 없다**:
 *   · 백분율 아크 — LLM 이 OpenAI API 라 로드할 바이트가 없다. 총량을 아는 단계가 하나도 없다.
 *   · '캐시' 상태 — 재기동으로 빨라지는 단계가 실측상 없다. 근거 없는 상태는 오탐만 만든다.
 */
'use strict';

(function () {

    /* ── 단계 정의 ────────────────────────────────────────────────────────────
       gate  : 진입을 막는가. **링 세그먼트는 gate 단계만** 채운다 —
               링은 '지금 내가 기다리는 것'이고, 아닌 것을 올리면 뜻이 흐려진다.
       soft  : 연성 게이트. 다른 게이트가 다 끝났는데 아직 돌고 있으면 강등한다.
       critical: 실패 시 '시작하기' 를 숨기는가
       BDI_edu(학습 서버)는 **일부러 없다** — 외부 프로젝트이고 배포판에서 격리된다. */
    var STEPS = [
        { k: 'boot', n: '기동 준비',    d: '모니터 배치 · 백엔드 기동',  critical: true,  gate: true },
        { k: 'cfg',  n: '설정 · 캐릭터', d: '설정 파일과 활성 캐릭터',    critical: true,  gate: true },
        { k: 'db',   n: '로컬 저장소',   d: '대화·사용 기록 DB',          critical: true,  gate: true },
        { k: 'ui',   n: '화면',          d: '스크립트 · 폰트 · 스타일',   critical: true,  gate: true },
        { k: 'ext',  n: '일정 · 위치',   d: '캘린더와 길찾기 연동',       critical: false, gate: true, soft: true,
                     run: '캘린더 조회 중', late: '진입 후 계속 조회합니다',
                     off: '일정 위젯 · 길찾기' },
        { k: 'llm',  n: '언어 모델',     d: '대화 모델 연결과 도구 등록',  critical: true,  gate: true, retry: true },
        { k: 'mem',  n: '대화 기억',     d: '직전 세션 복원',             critical: true,  gate: true },
        // 진입을 여기까지 기다린다. 실측상 백엔드 시퀀스(11.3s)보다 7초 늦게 끝나므로
        // 부팅이 그만큼 길어진다 — 대신 첫 발화가 무음일 일이 없다.
        // 비필수라 실패는 막지 않고, 너무 늦으면 GATE_WAIT_MS 가 끊는다.
        { k: 'tts',  n: '음성 엔진',     d: '음성 합성 서비스 연결',      critical: false, gate: true,
                     run: '엔진 응답 대기', late: '진입 후 계속 준비합니다',
                     off: '음성 합성 · 덕킹 · 다시 듣기' },
        { k: 'l2d',  n: '캐릭터 무대',   d: 'Live2D 모델 로드',           critical: false, gate: false,
                     late: '진입 후 계속 준비합니다', off: '움직이는 캐릭터(이미지로 대체)' }
    ];

    /* 실제로 존재하는 단축키만 (FR-AUX-02). focus_mode.js / shell.js 에서 확인한 것. */
    var TIPS = [['F', ' 를 누르면 집중 모드'], ['Ctrl + T', ' 로 새 대화']];

    /* 판정이 오지 않아도 진입 수단은 준다. 닫지는 않는다.
       정상 경로는 백엔드 11.3초 + 음성 엔진 대기 ≈ 18초, 최악이라도 GATE_WAIT_MS 가
       26초에 끊는다 — 45초면 그보다 한참 뒤다. 진짜로 멎었을 때만 뜬다. */
    var ESCAPE_MS = 45000;

    /* 백엔드가 끝난 뒤 남은 게이트 단계를 기다리는 상한.
       음성 엔진 실측 13.6초(백엔드 완료 시점 기준 +6.4초)인데, 한 번은 52초까지 걸린 적이 있다.
       그런 날까지 사용자를 붙잡아 둘 이유는 없다 — 비필수 단계는 여기서 끊고 진입한다. */
    var GATE_WAIT_MS = 15000;

    var STATE_KO = { wait: '대기', run: '진행 중', ok: '완료', off: '꺼짐', err: '실패' };
    var PHASE_TIP = {
        'SYSTEM INITIALIZATION': { t: '초기화 중', d: '하위 시스템을 순차적으로 기동하고 있습니다.' },
        'READY':                 { t: '준비 완료', d: '진입에 필요한 구성 요소가 모두 정상입니다.' },
        'READY (PARTIAL)':       { t: '부분 기동', d: '일부 구성 요소 없이 시작합니다.' },
        'INITIALIZATION FAILED': { t: '초기화 실패', d: '필수 구성 요소를 불러오지 못해 진입할 수 없습니다.' }
    };

    /* ── HUD 기하 ── */
    var CX = 320, CY = 320, RSEG = 250, GAPDEG = 4;
    var GATE = STEPS.filter(function (s) { return s.gate; });   // 링에 올릴 단계
    var N = GATE.length;
    var CIRC = 2 * Math.PI * RSEG, SEGL = CIRC / N - (GAPDEG / 360 * CIRC);

    var root = null, els = {}, tipEl = null;
    var t0 = nowMs(), timer = null, entered = false, done = false, tipI = 0;
    // backendDone: 백엔드가 자기 순서를 끝냈다. done: 최종 판정까지 끝났다(진입 직전).
    // 둘을 나눈 이유 — 음성 엔진처럼 백엔드 시퀀스 **밖에서** 도는 게이트 단계가 있다.
    var backendDone = false, gateTimer = null;
    var LOG = [], filt = 'all', selTag = null;

    function nowMs() { return (window.performance && performance.now) ? performance.now() : Date.now(); }
    function $(id) { return document.getElementById(id); }
    function byKey(k) { for (var i = 0; i < STEPS.length; i++) if (STEPS[i].k === k) return STEPS[i]; return null; }
    function esc(t) {
        return String(t == null ? '' : t).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
    }
    function polar(r, deg) {
        var a = (deg - 90) * Math.PI / 180;
        return [CX + r * Math.cos(a), CY + r * Math.sin(a)];
    }
    function names(arr) {
        var o = []; for (var i = 0; i < arr.length; i++) o.push(arr[i].n); return o.join(' · ');
    }
    function failedSteps() {
        return STEPS.filter(function (s) { return s.state === 'err'; });
    }

    /* ── HUD ───────────────────────────────────────────────────────────────── */

    function hudInit() {
        var t = '', i;
        for (i = 0; i < 72; i++) {
            var big = i % 6 === 0;
            var p1 = polar(big ? 292 : 296, i * 5), p2 = polar(304, i * 5);
            t += '<line class="bs-tick' + (big ? ' big' : '') + '" x1="' + p1[0] + '" y1="' + p1[1] +
                 '" x2="' + p2[0] + '" y2="' + p2[1] + '"/>';
        }
        els.ticks.innerHTML = t;

        var track = '', live = '';
        for (i = 0; i < N; i++) {
            var off = -i * CIRC / N;
            track += '<circle class="bs-seg track" id="bs-trk' + i + '" cx="' + CX + '" cy="' + CY + '" r="' + RSEG +
                     '" stroke-dasharray="' + SEGL + ' ' + (CIRC - SEGL) + '" stroke-dashoffset="' + off + '"/>';
            live += '<circle class="bs-seg wait" id="bs-seg' + i + '" cx="' + CX + '" cy="' + CY + '" r="' + RSEG +
                    '" stroke-dasharray="0 ' + CIRC + '" stroke-dashoffset="' + off + '"/>';
        }
        els.segring.innerHTML = track + live;

        els.slbls.innerHTML = GATE.map(function (s, j) {
            var p = polar(272, (j + .5) * (360 / N));
            return '<g><rect class="bs-slbg" id="bs-lbg' + j + '" rx="9"/>' +
                   '<text class="bs-slbl" id="bs-lbl' + j + '" x="' + p[0] + '" y="' + p[1] +
                   '" text-anchor="middle" dominant-baseline="middle">' + esc(s.n) + '</text></g>';
        }).join('');
        // 텍스트를 실제로 재서 캡슐을 뒤에 깐다 — 폰트가 늦게 붙어도 맞도록 load 후 한 번 더.
        fitLabels();
        if (document.fonts && document.fonts.ready) document.fonts.ready.then(fitLabels);

        els.brks.innerHTML = [45, 135, 225, 315].map(function (d) {
            var a = polar(312, d - 7), b = polar(312, d + 7), c = polar(324, d);
            return '<path class="bs-brk" d="M' + a[0] + ' ' + a[1] + ' A312 312 0 0 1 ' + b[0] + ' ' + b[1] + '"/>' +
                   '<line class="bs-brk" x1="' + c[0] + '" y1="' + c[1] +
                   '" x2="' + (a[0] + b[0]) / 2 + '" y2="' + (a[1] + b[1]) / 2 + '"/>';
        }).join('');
        els.pall.textContent = N;
    }

    function fitLabels() {
        requestAnimationFrame(function () {
            for (var j = 0; j < N; j++) {
                var tx = $('bs-lbl' + j), rc = $('bs-lbg' + j);
                if (!tx || !rc) continue;
                var b;
                try { b = tx.getBBox(); } catch (e) { continue; }
                rc.setAttribute('x', b.x - 10); rc.setAttribute('y', b.y - 5);
                rc.setAttribute('width', b.width + 20); rc.setAttribute('height', b.height + 10);
            }
        });
    }

    /* ── 링은 '물이 차오르듯' 시계방향으로만 찬다 ──────────────────────────────
       단계가 끝나는 대로 제자리에서 켜면 링 여기저기가 따로 번쩍인다 — 실제로 그렇게
       보였다. `boot`(Electron)·`ui`(렌더러)·`cfg`(백엔드)는 소유자가 달라 완료 순서가
       화면 순서와 어긋나기 때문이다.

       그래서 채움 높이(fillTo)를 **앞에서부터 연속으로 끝난 개수**로만 정의한다.
       중간이 비면 물은 거기서 멈추고, 그 칸이 끝나는 순간 밀린 만큼 이어서 차오른다.
       뒤 칸이 먼저 끝나도 미리 켜지지 않는다 — 물은 건너뛰지 않는다. */

    var fillNow = 0, fillTo = 0, fillRaf = 0, fillLast = 0;
    var FILL_MS_PER_SEG = 420;

    function resolved(s) { return s.state === 'ok' || s.state === 'off' || s.state === 'err'; }

    /** 앞에서부터 연속으로 끝난 칸 수 = 물이 차올라야 할 높이. */
    function computeFillTo() {
        var n = 0;
        for (var i = 0; i < GATE.length; i++) {
            if (!resolved(GATE[i])) break;
            n++;
        }
        return n;
    }

    function paintFill() {
        GATE.forEach(function (s, j) {
            var seg = $('bs-seg' + j), trk = $('bs-trk' + j), lbl = $('bs-lbl' + j);
            if (!seg) return;
            var frac = Math.max(0, Math.min(1, fillNow - j));
            // 물이 지나간 칸은 **그 단계의 상태 색**을 갖는다(완료 민트 / 실패 코럴 / 꺼짐 흐림).
            var cls = frac > 0 ? (s.state === 'err' ? 'err' : s.state === 'off' ? 'off' : 'ok') : 'wait';
            seg.setAttribute('class', 'bs-seg ' + cls);
            seg.setAttribute('stroke-dasharray', (SEGL * frac) + ' ' + (CIRC - SEGL * frac));
            // 물이 다음으로 향하는 칸(=첫 미완료)이 진행 중이면 그 **트랙**을 맥동시킨다.
            // 채우지 않는다 — 채워 두면 물이 차오를 자리가 없다.
            if (trk) trk.setAttribute('class', 'bs-seg track' +
                (frac === 0 && s.state === 'run' && j === fillTo ? ' pulse' : ''));
            if (lbl) {
                lbl.setAttribute('class', 'bs-slbl ' +
                    (frac > 0.35 ? cls : (s.state === 'run' && j === fillTo ? 'run' : '')));
            }
        });
    }

    /* ── 코어 오브 — 링과 같은 사건을 공유한다 ─────────────────────────────────
       중앙이 링과 무관하게 혼자 맥동하면 겉돈다. 물이 한 칸 찰 때마다 오브에서
       파문을 한 번 내보내, 둘이 같은 일을 겪고 있다는 것만 몸으로 알린다.
       정보는 하나도 늘지 않는다 — 새로 읽을 것이 없다. */

    var rippleI = 0, filledSegs = 0;

    function ripple() {
        var rs = root.querySelectorAll('.bs-ripple');
        if (!rs.length) return;
        var el = rs[rippleI++ % rs.length];
        el.classList.remove('on');
        void el.offsetWidth;          // 리플로우로 애니메이션을 처음부터 다시 돌린다
        el.classList.add('on');
    }

    /** 지금까지 일어난 **가장 나쁜 일**을 오브 색으로. */
    function updateMood() {
        var mood = 'ok';
        for (var i = 0; i < STEPS.length; i++) {
            if (STEPS[i].state !== 'err') continue;
            if (STEPS[i].critical) { mood = 'err'; break; }
            mood = 'warn';
        }
        if (root.dataset.mood !== mood) root.dataset.mood = mood;
    }

    function tickFill() {
        fillRaf = 0;
        var t = nowMs(), dt = Math.min(160, t - fillLast);
        fillLast = t;
        if (fillNow < fillTo) {
            fillNow = Math.min(fillTo, fillNow + dt / FILL_MS_PER_SEG);
            paintFill();
            var done = Math.floor(fillNow + 1e-6);
            if (done > filledSegs) { filledSegs = done; ripple(); }
            fillRaf = requestAnimationFrame(tickFill);
        } else {
            fillNow = fillTo;
            paintFill();
            if (fillTo > filledSegs) { filledSegs = fillTo; ripple(); }
        }
    }

    function reducedMotion() {
        try { return matchMedia('(prefers-reduced-motion: reduce)').matches; } catch (e) { return false; }
    }

    function hudUpdate() {
        fillTo = computeFillTo();
        if (fillNow > fillTo) fillNow = fillTo;      // 강등 등으로 칸이 줄면 되돌린다
        // 채움은 장식이 아니라 상태 표시다 — 모션을 줄이는 설정에서도 없애지 않고 즉시 반영한다.
        if (reducedMotion()) { fillNow = fillTo; paintFill(); }
        else paintFill();
        if (fillNow < fillTo && !fillRaf) {
            fillLast = nowMs();
            fillRaf = requestAnimationFrame(tickFill);
        }
        els.pdone.textContent = GATE.filter(resolved).length;
        els.pall.textContent = GATE.length;
    }

    /** 진입 직전에 남은 물을 즉시 채운다 — 오버레이가 사라지는데 링이 덜 찬 채로 남으면 안 된다. */
    function snapFill() {
        fillTo = computeFillTo();
        fillNow = fillTo;
        if (fillRaf) { cancelAnimationFrame(fillRaf); fillRaf = 0; }
        paintFill();
    }

    /* ── 로그 ───────────────────────────────────────────────────────────────── */

    function stamp() {
        var d = new Date(), p = function (n) { return String(n).padStart(2, '0'); };
        return p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds());
    }
    function addLog(level, tag, msg) {
        var lv = String(level || 'INFO').toUpperCase();
        LOG.push({ t: stamp(), lv: lv, tag: String(tag || 'sys'), msg: String(msg == null ? '' : msg) });
        if (LOG.length > 600) LOG.shift();          // 부팅 로그가 무한히 자라지 않게
        if (!entered) renderLog();
    }
    function passes(l) {
        if (l.lv === 'DEBUG' && root.dataset.verbose !== '1') return false;
        if (filt === 'warn' && l.lv !== 'WARN' && l.lv !== 'ERROR') return false;
        return true;
    }
    function renderLog() {
        if (!els.logb) return;
        var rows = LOG.filter(passes);
        els.logb.innerHTML = rows.map(function (l) {
            return '<div class="bs-lg ' + l.lv.toLowerCase() + (selTag && l.tag !== selTag ? ' dim' : '') + '">' +
                   '<span class="t">[' + l.t + ']</span><span class="lv">' + esc(l.lv) + '</span>' +
                   '<span class="tag">[' + esc(l.tag) + ']</span>' +
                   '<span class="msg">' + esc(l.msg) + '</span></div>';
        }).join('');
        els.logb.scrollTop = els.logb.scrollHeight;
        els.lcount.textContent = rows.length + '줄';
        var s = byKey(selTag);
        els.lfilter.textContent = (s ? '단계: ' + s.n : '필터 없음') +
            (root.dataset.verbose === '1' ? ' · verbose' : '') +
            (filt === 'warn' ? ' · 경고 이상' : '');
    }
    function logText() {
        return LOG.map(function (l) {
            return '[' + l.t + '] ' + l.lv.padEnd(5) + ' [' + l.tag + '] ' + l.msg;
        }).join('\r\n');
    }

    /* ── 단계 목록 ──────────────────────────────────────────────────────────── */

    function badgeOf(s) {
        var st = s.state || 'wait';
        if (st === 'err') return s.det || '실패';
        if (st === 'off') return '꺼짐';
        if (st === 'ok') return '완료';
        if (st === 'run') return s.gate ? '진행 중' : '준비 중';
        return '대기';
    }
    function rowHTML(s, no) {
        var st = s.state || 'wait';
        var ds = (st === 'run' && !s.gate) ? (s.late || '나중에 준비됩니다')
               : (st === 'ok' || st === 'off') ? (s.det || s.d) : s.d;
        return '<button type="button" class="bs-st ' + st + '" data-k="' + s.k + '" data-tip="step"' +
               ' aria-pressed="' + (selTag === s.k) + '">' +
               '<span class="no">' + (no != null ? String(no).padStart(2, '0') : '··') + '</span>' +
               '<span class="nm">' + esc(s.n) + '</span>' +
               '<span class="ds">' + esc(ds) + '</span><span class="bs-sp"></span>' +
               '<span class="badge">' + esc(badgeOf(s)) + '</span>' +
               '<span class="ms">' + (s.ms != null ? fmtMs(s.ms) : '') + '</span></button>';
    }
    function fmtMs(ms) { return ms >= 1000 ? (ms / 1000).toFixed(1) + 's' : Math.round(ms) + 'ms'; }

    function render() {
        var late = STEPS.filter(function (s) { return !s.gate; });
        els.steps.innerHTML = GATE.map(function (s, i) { return rowHTML(s, i + 1); }).join('');
        els.late.innerHTML = late.map(function (s) { return rowHTML(s, null); }).join('');
        els.latehd.hidden = late.length === 0;

        Array.prototype.forEach.call(root.querySelectorAll('.bs-st'), function (b) {
            b.addEventListener('click', function () {
                selTag = (selTag === b.dataset.k) ? null : b.dataset.k;
                render(); renderLog();
            });
        });

        var f = failedSteps()[0];
        els.errbox.hidden = !f;
        if (f) {
            els.errbox.innerHTML = '<div><span class="k">✕ ' + esc(f.n) + ' 실패</span> — ' +
                esc(f.det || '사유 없음') + '</div>' +
                (f.stack || []).map(function (d) { return '<div>· ' + esc(d) + '</div>'; }).join('');
        }
        hudUpdate();
        updateMood();
        if (tipEl && tipEl.classList.contains('on')) {
            var hov = root.querySelector('.bs-st:hover, [data-tip="phase"]:hover');
            if (hov) showTip(hov, hov.dataset.tip);
        }
    }

    function setPhase(t) { els.phase.textContent = t; }
    function setStat(t, color) {
        els.cstat.textContent = t;
        els.cstat.style.color = color || '';
    }

    /** 위에 덮인 인트로(boot_intro.js)에 알린다. 인트로가 없거나 터져도 부팅은 계속된다. */
    function intro(method, arg) {
        try {
            var I = window.MivisBootIntro;
            if (I && typeof I[method] === 'function') I[method](arg);
        } catch (e) { /* 연출 때문에 부팅이 막히면 안 된다 */ }
    }

    /* ── 공개 API ───────────────────────────────────────────────────────────── */

    window.bootLog = function (rec) {
        if (!rec) return;
        addLog(rec.level, rec.tag, rec.msg);
    };

    window.bootStep = function (step) {
        if (!step) return;
        var s = byKey(step.key);
        if (!s) return;
        if (entered) { residue(s, step); return; }

        var prev = s.state;
        s.state = step.state;
        if (step.ms != null) s.ms = step.ms;
        if (step.stack) s.stack = step.stack;
        s.det = (step.detail != null && step.detail !== '') ? step.detail : '';

        if (step.state === 'run' && s.gate) {
            setStat(s.n.toUpperCase().replace(/ · /g, ' ') + '…');
            intro('step', s.n);
            if (prev !== 'run') addLog('INFO', s.k, s.d + ' 시작');
        } else if (step.state === 'ok' && prev !== 'ok') {
            addLog('OK', s.k, '완료' + (s.det ? ' · ' + s.det : '') + (s.ms != null ? ' (' + fmtMs(s.ms) + ')' : ''));
        } else if (step.state === 'off' && prev !== 'off') {
            addLog('INFO', s.k, '건너뜀 · ' + (s.det || '설정에서 꺼짐'));
        } else if (step.state === 'err' && prev !== 'err') {
            addLog(s.critical ? 'ERROR' : 'WARN', s.k, '실패 · ' + (s.det || '사유 없음'));
            (s.stack || []).forEach(function (d) { addLog('DEBUG', s.k, d); });
        }
        render();
        // 백엔드가 이미 끝났다면, 이 단계가 마지막 걸림돌이었을 수 있다.
        if (backendDone) settle(false);
    };

    /** 링에서 빠진 단계가 생기면 분할 수가 달라진다 — 다시 그린다. */
    function rebuildRing() {
        GATE = STEPS.filter(function (s) { return s.gate; });
        N = GATE.length; SEGL = CIRC / N - (GAPDEG / 360 * CIRC);
        hudInit();
    }

    function unresolvedGate() {
        return GATE.filter(function (s) { return !resolved(s); });
    }

    /**
     * 백엔드가 자기 순서를 끝냈다는 신호. **이것만으로 진입하지 않는다** —
     * 음성 엔진처럼 백엔드 시퀀스 밖에서 도는 게이트 단계가 남아 있을 수 있다.
     * 실측: 백엔드 완료 T+11.3s, 음성 엔진 완료 T+18.4s.
     */
    window.bootDone = function (info) {
        if (backendDone || entered) return;
        backendDone = true;

        /* 연성 게이트 강등 — 아직 도는 soft 단계는 기다리지 않는다.
           일정 조회는 주요 기능이 아니므로 부팅을 붙잡으면 안 된다. */
        var demoted = STEPS.filter(function (s) { return s.soft && s.gate && s.state === 'run'; });
        if (demoted.length) {
            demoted.forEach(function (s) {
                s.gate = false;
                addLog('WARN', s.k, '아직 조회 중 — 기다리지 않고 진입합니다');
            });
            rebuildRing();
        }
        render();
        startGateWait();
        settle(false);
    };

    /** 남은 게이트 단계를 무한정 기다리지 않는다(설계서 §5.1). */
    function startGateWait() {
        if (gateTimer || !unresolvedGate().length) return;
        addLog('INFO', 'sys', '남은 단계 대기 — ' + names(unresolvedGate()));
        gateTimer = setTimeout(function () {
            gateTimer = null;
            var stuck = unresolvedGate().filter(function (s) { return !s.critical; });
            stuck.forEach(function (s) {
                s.gate = false;
                addLog('WARN', s.k, Math.round(GATE_WAIT_MS / 1000) +
                       '초 안에 끝나지 않아 기다리지 않고 진입합니다');
            });
            if (stuck.length) { rebuildRing(); render(); }
            settle(true);
        }, GATE_WAIT_MS);
    }

    /**
     * 최종 판정. 백엔드가 끝났고 **모든 게이트 단계가 확정**돼야 진입한다.
     * force=true 는 대기 상한이 끊은 경우(남은 비필수 단계는 이미 강등돼 있다).
     */
    function settle(force) {
        if (!backendDone || entered || done) return;
        var rest = unresolvedGate();
        if (rest.length && !force) {
            // 아직 기다린다 — **무엇을** 기다리는지 말한다. 침묵하면 멈춘 것처럼 보인다.
            setStat(rest[0].n.toUpperCase().replace(/ · /g, ' ') + ' 대기…');
            intro('step', rest[0].n);
            return;
        }
        done = true;
        if (gateTimer) { clearTimeout(gateTimer); gateTimer = null; }
        root.setAttribute('data-done', '1');
        render();

        var failed = failedSteps();
        var hard = failed.filter(function (f) { return f.critical; });
        var soft = failed.filter(function (f) { return !f.critical; });

        if (hard.length) {
            /* 필수 실패 — 여기서만 사용자에게 묻는다. */
            setPhase('INITIALIZATION FAILED');
            setStat('FAILED', 'var(--coral)');
            addLog('ERROR', 'sys', '필수 단계 실패 · 진입 차단 — ' + names(hard));
            showActs(hard);
            intro('reveal', names(hard) + ' 실패');      // 인트로를 걷고 진단 화면(다시 시도)을 보인다
            return;
        }
        if (soft.length) {
            /* 비필수 실패 — **버튼을 띄우지 않는다.** 물어보면 자리를 비운 사이 부팅이
               버튼 앞에서 멈춘다. 사유만 남기고 진입하고, 재시도는 진입 후 해당 위젯에서. */
            setPhase('READY (PARTIAL)');
            setStat('PARTIAL', 'var(--butter)');
            addLog('WARN', 'sys', '부분 기동 · ' + names(soft) + ' 없이 시작합니다');
            setTimeout(enter, 900);
            return;
        }

        setPhase('READY');
        setStat('READY', 'var(--mint)');
        var pending = STEPS.filter(function (s) {
            return !s.gate && s.state !== 'ok' && s.state !== 'off' && s.state !== 'err';
        });
        addLog('OK', 'sys', pending.length ? ('진입 · 계속 준비 중 — ' + names(pending))
                                           : '모든 시스템 정상');
        setTimeout(enter, 900);
    };

    /* 옛 이름 — ws_gui.hide_loading() 과 chat.js 가 쓰던 진입점. 강제 종료로 동작한다. */
    window.hideLoadingScreen = function () { enter(); };

    /* ── 진입 후에도 안 끝난 단계 ─────────────────────────────────────────────
       로딩이 끝나도 끝나지 않은 게 있다는 사실을 숨기지 않는다. 오버레이가 사라진
       뒤의 상태 변화는 알림으로 넘겨, 실패했을 때 "왜 소리가 안 나지" 로 끝나지 않게 한다.
       진행 중(run)은 알리지 않는다 — 그건 소음이다. **끝났을 때만** 말한다. */

    function residue(s, step) {
        s.state = step.state;
        s.det = step.detail || '';
        if (!window.MivisNotify) return;
        try {
            if (step.state === 'err') {
                window.MivisNotify('warn', s.n + ' 준비 실패', s.det || '사용할 수 없습니다');
            } else if (step.state === 'ok' && s.notifyOk) {
                window.MivisNotify('ok', s.n + ' 준비 완료', s.det || '');
            }
        } catch (e) { /* noop */ }
    }
    function markPending() {
        STEPS.forEach(function (s) {
            if (!s.gate && s.state !== 'ok' && s.state !== 'off' && s.state !== 'err') s.notifyOk = true;
        });
    }

    /* ── 진입 ───────────────────────────────────────────────────────────────── */

    /** 로고 핸드오프 (FR-ENT-04) — 코어 오브가 갈 좌상단 로고 자리를 **실제로 재서** 심는다.
     *  좌표를 CSS 에 박으면 창 크기·모니터가 바뀔 때마다 어긋난다. */
    function aimHandoff() {
        var orb = $('bs-orb'), mark = root.querySelector('.bs-mark');
        if (!orb || !mark) return;
        try {
            var a = orb.getBoundingClientRect(), b = mark.getBoundingClientRect();
            if (!a.width || !b.width) return;
            orb.style.setProperty('--fly-x', ((b.left + b.width / 2) - (a.left + a.width / 2)) + 'px');
            orb.style.setProperty('--fly-y', ((b.top + b.height / 2) - (a.top + a.height / 2)) + 'px');
            orb.style.setProperty('--fly-s', (b.width / a.width).toFixed(3));
        } catch (e) { /* 못 재면 CSS 기본값(.2 축소)으로 사라진다 */ }
    }

    /* ── 메인 UI 등장 (FR-ENT-02) ──────────────────────────────────────────────
       읽는 순서대로 45ms 간격. 오버레이가 걷히는 것과 **겹쳐서** 돌아야 연속이 된다.
       (0.30s 지점에 시작 — 오버레이 주변이 거의 날아간 뒤, 배경이 아직 걷히는 중) */
    var REVEAL_ORDER = [
        '.bar',                 // 상단바 — 오브가 착지하는 곳
        '.pnl.stage',           // 캐릭터 무대 + 대화
        '.col.lcol > .pnl',     // 좌측 (시계·네트워크·오디오…)
        '.col-tm > .pnl',       // 할 일 · 기억
        '.pnl.col-wg',          // 위젯
        '.dock > .pnl'          // 파일 · 콘솔
    ];

    function revealMain() {
        try {
            REVEAL_ORDER.forEach(function (sel, gi) {
                Array.prototype.forEach.call(document.querySelectorAll(sel), function (el) {
                    if (root.contains(el)) return;      // 부팅 오버레이 자신은 제외
                    el.style.setProperty('--rv-i', gi);
                    // 합성 레이어를 품었으면 transform 없이 페이드만 — 빈 프레임 방지
                    if (el.querySelector('canvas, webview')) el.classList.add('rv-fade');
                });
            });
            document.body.classList.add('boot-reveal');

            /* ⚠ 여기서 클래스를 **치우지 않는다.** 치우면 적용되는 애니메이션 이름이
               (rvFade → popIn) 바뀌고, 브라우저는 그걸 새 애니메이션으로 보고
               fill:both 의 0% 부터 다시 돌린다 — 진입 1.1초 뒤에 화면이 통째로
               한 번 더 깜빡였다(실측: 정리 직후 무대 opacity 가 0 으로 되돌아감).

               치울 필요도 없다: --rv-i 는 지금 있는 요소에만 인라인으로 심었으므로
               나중에 만들어지는 패널(새 탭 등)에는 없고, 그러면 지연이 0 이라
               body.boot-reveal .pnl 규칙은 기존 .pnl 규칙과 결과가 같다. */
        } catch (e) { /* 등장 연출 때문에 진입이 막히면 안 된다 */ }
    }

    function enter() {
        if (entered) return;
        intro('leave');         // 인트로가 덮고 있으면 로고가 다가오며 사라진다(부모와 같이 걷힌다)
        snapFill();             // 링이 덜 찬 채로 사라지지 않게
        markPending();          // entered=true 전에 — 이후 도착분을 알림으로 넘기기 위해
        entered = true;
        if (timer) { clearInterval(timer); timer = null; }
        setStat('ENTERING…');
        aimHandoff();           // data-exit 를 걸기 **전에** 재야 한다 — 걸면 요소가 움직인다
        root.setAttribute('data-exit', '1');

        /* 세컨드 스크린에게 "나 지금 들어간다" 를 알린다 — 두 화면의 인트로가 **같이** 끝나야 한다.
           세컨드는 연결만 하므로 2.6초면 준비가 끝나는데, 그대로 두면 메인이 아직 부팅 중인 동안
           한쪽 모니터만 먼저 살아난다. bootDone(오버레이 제거 시점)이 아니라 **여기서** 보내야
           두 화면의 등장이 같은 순간에 시작한다. */
        try { document.dispatchEvent(new CustomEvent('mivis:boot-entering')); } catch (e) { /* noop */ }

        setTimeout(revealMain, 300);          // 오버레이가 걷히는 것과 겹친다
        setTimeout(function () {              // 오브가 로고에 닿는 순간(핸드오프 0.62s)
            document.body.classList.add('boot-catch');
            setTimeout(function () { document.body.classList.remove('boot-catch'); }, 700);
        }, 620);
        /* display:none 은 **핸드오프가 끝난 뒤**에 건다.
           예전엔 560ms 였는데 핸드오프가 620ms 라, 오브가 로고에 닿기 60ms 전에 잘렸다. */
        setTimeout(function () {
            root.style.display = 'none';
            window.__mivisBootDone = true;
            window.__mivisBootLog = LOG;      // 진입 후 EVENT LOG 이월용
            try { document.dispatchEvent(new CustomEvent('mivis:boot-done')); } catch (e) { /* noop */ }
        }, 660);
    }

    function showActs(hard) {
        els.acts.hidden = false;
        els.go.style.display = (hard && hard.length) ? 'none' : '';
        /* 재시도가 실제로 의미 있는 단계에만 버튼을 준다. cfg·db·mem 은 실패하면
           프로세스를 다시 띄우는 수밖에 없어서 '다시 시도' 가 거짓말이 된다. */
        var target = (hard || []).filter(function (h) { return h.retry; })[0];
        if (target) {
            els.retry.style.display = '';
            els.retry.textContent = target.n + ' 다시 시도';
            els.retry.__k = target.k;
        } else {
            els.retry.style.display = 'none';
        }
    }

    /* ── 툴팁 ───────────────────────────────────────────────────────────────── */

    function tipHTML(kind, el) {
        if (kind === 'step') {
            var s = byKey(el.dataset.k);
            if (!s) return '';
            var st = s.state || 'wait';
            var h = '<div class="h"><b>' + esc(s.n) + '</b><span class="sb ' + st + '">' +
                    STATE_KO[st] + '</span></div><p>' + esc(s.d) + '</p>';
            h += '<div class="kv"><span>진입 필요</span><b>' + (s.gate ? '예' : '아니오') + '</b>';
            if (s.ms != null) h += '<span>소요</span><b>' + fmtMs(s.ms) + '</b>';
            h += '</div>';
            if (st === 'err') {
                if (s.stack && s.stack.length) {
                    h += '<div class="det">' + s.stack.map(function (d) { return '· ' + esc(d); }).join('<br>') + '</div>';
                }
                h += '<div class="fix">' + (s.critical
                    ? '이 구성 요소가 없으면 진입할 수 없습니다. 해당 서비스를 먼저 확인하세요.'
                    : '시작 가능 · 비활성: ' + esc(s.off || '해당 기능')) + '</div>';
            } else if (st === 'off') {
                h += '<div class="fix">설정에서 꺼져 있습니다 · 비활성: ' + esc(s.off || '해당 기능') + '</div>';
            } else if (st === 'wait') {
                h += '<div class="fix" style="color:var(--tx3)">앞 단계 완료 후 시작합니다.</div>';
            } else if (st === 'run' && !s.gate) {
                h += '<div class="fix" style="color:var(--sky)">진입을 막지 않습니다. 준비되면 알림으로 알려드립니다.</div>';
            }
            return h;
        }
        if (kind === 'phase') {
            var p = PHASE_TIP[els.phase.textContent] || { t: '', d: '' };
            var out = '<div class="h"><b>' + esc(p.t) + '</b></div><p>' + esc(p.d) + '</p>';
            var offs = STEPS.filter(function (s2) { return s2.state === 'err' || s2.state === 'off'; })
                            .map(function (s2) { return s2.off; }).filter(Boolean);
            if (offs.length) out += '<div class="fix">비활성: ' + esc(offs.join(' · ')) + '</div>';
            else if (done) out += '<div class="kv"><b>비활성 기능 없음</b></div>';
            return out;
        }
        return el.dataset.tipText || '';
    }

    function showTip(el, kind) {
        var html = tipHTML(kind, el);
        if (!html) return;
        tipEl.innerHTML = html;
        tipEl.classList.add('on');
        requestAnimationFrame(function () {
            var r = el.getBoundingClientRect(), w = tipEl.offsetWidth, h = tipEl.offsetHeight;
            var x = r.right + 12, y = r.top;
            if (x + w > innerWidth - 12) x = r.left - w - 12;                 // 반대편으로 반전
            if (x < 12) { x = Math.min(Math.max(12, r.left), innerWidth - w - 12); y = r.bottom + 10; }
            if (y + h > innerHeight - 12) y = innerHeight - h - 12;
            tipEl.style.left = x + 'px';
            tipEl.style.top = Math.max(12, y) + 'px';
        });
    }
    function hideTip() { tipEl.classList.remove('on'); }

    /* ── 초기화 ─────────────────────────────────────────────────────────────── */

    document.addEventListener('DOMContentLoaded', function () {
        root = $('loading-screen');
        if (!root) return;
        ['ticks', 'segring', 'slbls', 'brks', 'steps', 'late', 'latehd', 'errbox',
         'phase', 'cstat', 'pdone', 'pall', 'elapsed', 'logb', 'lcount', 'lfilter',
         'acts', 'skip', 'retry', 'go', 'tip', 'copy', 'save', 'ver', 'logpath'
        ].forEach(function (k) { els[k] = $('bs-' + k); });
        tipEl = $('bs-tt');
        if (!els.segring || !tipEl) return;

        hudInit();
        addLog('INFO', 'sys', 'MIVIS 코어 시스템 초기화');
        window.bootStep({ key: 'ui', state: 'run' });
        render(); renderLog();

        /* 경과 시간은 **performance.now() 차분**으로 낸다. setInterval 누적으로 세면
           창이 백그라운드로 밀려 타이머가 1초로 클램프될 때 실제보다 느리게 흐른다. */
        timer = setInterval(function () {
            if (els.elapsed) els.elapsed.textContent = ((nowMs() - t0) / 1000).toFixed(1) + 's';
        }, 100);

        /* 3초 미만에 끝나면 팁을 띄우지 않는다. */
        setTimeout(function rotTip() {
            if (entered || !els.tip) return;
            var t = TIPS[tipI++ % TIPS.length];
            els.tip.classList.remove('on');
            setTimeout(function () {
                if (entered) return;
                els.tip.innerHTML = '<kbd>' + esc(t[0]) + '</kbd>' + esc(t[1]);
                els.tip.classList.add('on');
            }, 260);
            setTimeout(rotTip, 5200);
        }, 3000);

        /* 로그 필터 · 복사 · 저장 */
        els.fall = $('bs-fall'); els.fwarn = $('bs-fwarn'); els.fverb = $('bs-fverb');
        els.fall.addEventListener('click', function () {
            filt = 'all'; els.fall.setAttribute('aria-pressed', 'true');
            els.fwarn.setAttribute('aria-pressed', 'false'); renderLog();
        });
        els.fwarn.addEventListener('click', function () {
            filt = 'warn'; els.fwarn.setAttribute('aria-pressed', 'true');
            els.fall.setAttribute('aria-pressed', 'false'); renderLog();
        });
        els.fverb.addEventListener('click', function () {
            var v = root.dataset.verbose !== '1';
            root.dataset.verbose = v ? '1' : '0';
            els.fverb.setAttribute('aria-pressed', String(v)); renderLog();
        });
        els.copy.addEventListener('click', function () {
            var old = els.lcount.textContent;
            try {
                navigator.clipboard.writeText(logText()).then(function () {
                    els.lcount.textContent = '복사됨';
                    setTimeout(function () { els.lcount.textContent = old; }, 1300);
                });
            } catch (e) { /* noop */ }
        });
        els.save.addEventListener('click', saveLogFile);

        /* 액션 */
        els.skip.addEventListener('click', enter);
        els.go.addEventListener('click', enter);
        els.retry.addEventListener('click', function () {
            var k = els.retry.__k; if (!k) return;
            els.acts.hidden = true;
            done = false;
            setPhase('SYSTEM INITIALIZATION');
            window.bootStep({ key: k, state: 'run', detail: '다시 시도 중' });
            try {
                if (window.pywebview && window.pywebview.api && window.pywebview.api.boot_retry) {
                    window.pywebview.api.boot_retry(k);
                }
            } catch (e) { /* noop */ }
        });

        /* 툴팁 — 마우스와 키보드 양쪽 (FR-TIP-08) */
        root.addEventListener('mouseover', function (e) {
            var el = e.target.closest('[data-tip]'); if (el) showTip(el, el.dataset.tip);
        });
        root.addEventListener('mouseout', function (e) {
            if (e.target.closest('[data-tip]')) hideTip();
        });
        root.addEventListener('focusin', function (e) {
            var el = e.target.closest('[data-tip]'); if (el) showTip(el, el.dataset.tip);
        });
        root.addEventListener('focusout', hideTip);

        els.skip.dataset.tipText = '<div class="h"><b>건너뛰고 시작</b></div><p>준비를 기다리지 않고 진입합니다. 실패한 기능은 설정에서 다시 연결할 수 있습니다.</p>';
        els.retry.dataset.tipText = '<div class="h"><b>다시 시도</b></div><p>실패한 단계만 재실행합니다. 다른 단계는 그대로 유지됩니다.</p>';
        els.go.dataset.tipText = '<div class="h"><b>시작하기</b></div><p>메인 화면으로 전환합니다.</p>';
        els.copy.dataset.tipText = '<div class="h"><b>로그 복사</b></div><p>전체 부팅 로그를 클립보드에 복사합니다.</p>';
        els.save.dataset.tipText = '<div class="h"><b>파일로 저장</b></div><p>%APPDATA%\\MIVIS\\logs 에 .log 파일로 내보냅니다.</p>';
        els.fverb.dataset.tipText = '<div class="h"><b>verbose</b></div><p>DEBUG 레벨까지 표시합니다. 문제를 재현해 보고할 때 켜세요.</p>';

        setTimeout(function () {
            if (!entered && !done) {
                els.acts.hidden = false;
                intro('reveal', '오래 걸리고 있습니다');   // 무엇이 멎었는지 진단 화면에서 보이게
            }
        }, ESCAPE_MS);

        /* 화면 단계는 여기서 확정한다 — 스크립트·스타일·폰트가 다 붙은 시점. */
        function reportUi() {
            var n = document.querySelectorAll('script[src]').length;
            window.bootStep({ key: 'ui', state: 'ok', detail: n + ' 모듈',
                              ms: Math.round(nowMs() - t0) });
        }
        if (document.readyState === 'complete') reportUi();
        else window.addEventListener('load', reportUi);
    });

    /** 부팅 로그를 %APPDATA%/MIVIS/logs/boot-{ts}.log 로 저장 (FR-LOG-02).
     *  파일 쓰기는 Node 쪽 fs_save 를 쓴다 — 렌더러는 파일시스템에 직접 못 쓴다. */
    function saveLogFile() {
        var d = new Date(), p = function (n) { return String(n).padStart(2, '0'); };
        var name = 'boot-' + d.getFullYear() + p(d.getMonth() + 1) + p(d.getDate()) +
                   '-' + p(d.getHours()) + p(d.getMinutes()) + p(d.getSeconds()) + '.log';
        var api = (window.pywebview && window.pywebview.api) || null;
        if (!api || typeof api.fs_save !== 'function') { addLog('WARN', 'sys', '파일 저장 경로 없음'); return; }
        Promise.resolve(api.boot_log_dir ? api.boot_log_dir() : null).then(function (dir) {
            var base = dir || (els.logpath.textContent || '');
            var full = base.replace(/[\\/]+$/, '') + '\\' + name;
            return api.fs_save(full, logText()).then(function (r) {
                if (r && r.ok) {
                    addLog('OK', 'sys', '부팅 로그 저장 · ' + full);
                    els.logpath.textContent = full;
                } else {
                    addLog('ERROR', 'sys', '로그 저장 실패 · ' + ((r && r.error) || '알 수 없음'));
                }
            });
        }).catch(function (e) { addLog('ERROR', 'sys', '로그 저장 실패 · ' + e); });
    }
})();
