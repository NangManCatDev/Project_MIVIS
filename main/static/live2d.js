/**
 * MIVIS 메인 UI — Live2D 무대 (FR-STG-01 ~ 06)
 *
 * 세컨드 UI(visualize_screen)가 live2d-py 로 네이티브 렌더하던 것을, 메인 UI 에서는
 * 웹 런타임으로 그린다. 스택:
 *
 *   live2dcubismcore.min.js   Live2D 사 독점 배포 — 저장소에 없음(재배포 불가)
 *   pixi.min.js               MIT
 *   cubism4.min.js            pixi-live2d-display, MIT
 *   live2d.js                 이 파일
 *
 * ⚠ Core 가 없으면 **아무것도 하지 않고 조용히 물러난다.** 기존 캐릭터 이미지
 *   (#vn-char, characters/<이름>/<감정>.png)가 그대로 남는다. Live2D 는 덤이지
 *   메인 UI 의 전제 조건이 아니다.
 *
 * Core 를 넣는 법:
 *   live2d.com → "Cubism SDK for Web" 다운로드 → Core/live2dcubismcore.min.js 를
 *   main/static/vendor/live2d/ 에 복사. (독점 라이선스라 .gitignore 돼 있다)
 *
 * 모델:
 *   main/static/live2d/<이름>/<이름>.model3.json
 *   backup/visualize_screen_assets/models/live2d/ 에서 복사해 쓴다(.gitignore 됨).
 */
'use strict';

(function () {
    var MODEL_DIR = 'live2d';
    var DEFAULT_MODEL = 'huohuo';

    var state = {
        ready: false,          // 모델까지 올라왔나
        reason: null,          // 못 올라온 이유(한 줄)
        app: null,             // PIXI.Application
        model: null,           // Live2DModel
        canvas: null,
        box: null,
        mouth: 0,              // 0~1 립싱크 목표값
        mouthNow: 0,
        speaking: false,
        raf: 0,
        fps: 0,
        ticking: true,         // PIXI ticker 가 도는 중인가 (창이 가려지면 멈춘다)
        lastStage: null
    };

    function log(msg) { try { console.log('[live2d] ' + msg); } catch (e) {} }

    // 프레임률 — 설계서의 두 조항이 이 모델에선 동시에 성립하지 않는다.
    //   NFR-PRF-01 "Live2D 렌더 60fps 유지"  vs  NFR-MOT-04 "유휴 시 CPU 3% 초과 금지"
    // huohuo 는 moc3 5MB 에 디포머·물리가 많아 60fps 유지 시 유휴 CPU 가 ~5% 였다(실측).
    // 그래서 **뭔가 일어날 때만 60**, 가만히 있을 땐 30 으로 떨어뜨린다. 눈깜빡임·호흡은
    // 느린 동작이라 30 에서도 자연스럽고, 대화 중에는 60 이 유지된다.
    var FPS_IDLE = 30, FPS_ACTIVE = 60;

    function setFps(fps) {
        if (state.fps === fps) return;
        state.fps = fps;
        tickers().forEach(function (t) { try { t.maxFPS = fps; } catch (e) {} });
    }

    /** 이 화면을 돌리는 ticker 전부.
     *  Application 전용 · 라이브러리가 모델 갱신에 쓰는 shared · PIXI 내부용 system.
     *  system 은 기본이 **무제한**이라 120Hz 모니터에서 120fps 로 돈다(실측). 빠뜨리면
     *  shared 만 60 으로 묶어 놓고 실제로는 계속 120 으로 도는 상태가 된다. */
    function tickers() {
        var out = [];
        var add = function (t) { if (t && out.indexOf(t) === -1) out.push(t); };
        try { if (state.app) add(state.app.ticker); } catch (e) {}
        try {
            var T = window.PIXI && window.PIXI.Ticker;
            if (T) { add(T.shared); add(T.system); }
        } catch (e) {}
        return out;
    }

    /** 현재 활성 pane 의 무대 요소. chat_tab.js 가 #vn-stage 를 복제하므로 클래스도 본다. */
    function activeStage() {
        var pane = document.querySelector('.pane.active') || document;
        return pane.querySelector('#vn-stage, .vn-stage')
            || document.getElementById('vn-stage');
    }
    function stageImg(stage) {
        return stage ? stage.querySelector('#vn-char, .vn-char') : null;
    }

    // ── 모델 설정 보강 ──────────────────────────────────────────────────────
    // 많은 배포 모델(huohuo 포함)이 model3.json 에 Expressions/Motions 를 아예 안 적고
    // EyeBlink·LipSync 그룹의 Ids 도 비워 둔다. 그대로 로드하면 눈도 안 깜빡이고
    // (FR-STG-05 필수) 표정도 못 고른다. 모델 파일을 수정하는 대신 **메모리에서** 채운다 —
    // 사용자가 모델을 다시 복사해 와도 동일하게 동작한다.
    //
    // PROFILES: 모델별로 실제 존재하는 exp3/motion3 파일 목록과 감정 매핑.
    //   프로필이 없는 모델도 Groups 보강(눈깜빡임·립싱크)은 그대로 적용된다.
    var PROFILES = {
        huohuo: {
            displayName: 'HUOHUO',
            role: 'OPERATOR',
            expressions: ['angry', 'baozhen', 'cry', 'qizi1', 'qizi2', 'white eyes'],
            motions: ['Scene1', 'haoqi', 'keshui', 'linghun', 'qizi', 'yaotou', 'zhentou'],
            // 앱 감정(characters/<이름>/<감정>.png) → 이 모델의 표정 이름.
            // 파일 이름과 실제 얼굴이 꽤 다르다 — 6종을 실제로 렌더해 보고 정한 매핑이다:
            //   angry      눈 크게 뜨고 볼 홍조 + 뒤에 어두운 기운  → 당황
            //   baozhen    눈 감고 입 살짝 벌림, 편안함             → 차분
            //   cry        눈 감고 눈썹 처짐                        → 슬픔
            //   qizi1      반쯤 감은 눈, 무표정                     → 시큰둥
            //   qizi2      눈 크고 또렷, 밝음                       → 기쁨
            //   white eyes 동공 없는 흰 눈(전형적 충격 표현)         → 놀람
            // 마음에 안 들면 이 객체만 고치면 된다. 무대 좌측 표정 스트립에서 바로 눌러 볼 수 있다.
            emotions: {
                flustered: 'angry',
                calm: 'baozhen',
                sad: 'cry',
                unamused: 'qizi1',
                happy: 'qizi2',
                surprised: 'white eyes'
            }
        }
    };

    function loadSettings(url, name) {
        return fetch(url).then(function (r) {
            if (!r.ok) throw new Error('model3.json 응답 ' + r.status);
            return r.json();
        }).then(function (json) {
            var fr = json.FileReferences = json.FileReferences || {};
            var prof = PROFILES[name];

            // 1) 눈깜빡임·립싱크 그룹 — 비어 있으면 표준 파라미터로 채운다(모델 무관)
            var groups = json.Groups = json.Groups || [];
            var find = function (n) {
                for (var i = 0; i < groups.length; i++) if (groups[i].Name === n) return groups[i];
                var g = { Target: 'Parameter', Name: n, Ids: [] };
                groups.push(g);
                return g;
            };
            var blink = find('EyeBlink');
            if (!blink.Ids || !blink.Ids.length) blink.Ids = ['ParamEyeLOpen', 'ParamEyeROpen'];
            var lip = find('LipSync');
            if (!lip.Ids || !lip.Ids.length) lip.Ids = ['ParamMouthOpenY'];

            // 2) 표정·모션 — 프로필이 있는 모델만
            if (prof) {
                if (!fr.Expressions && prof.expressions) {
                    fr.Expressions = prof.expressions.map(function (e) {
                        return { Name: e, File: e + '.exp3.json' };
                    });
                }
                if (!fr.Motions && prof.motions) {
                    // 전부 Idle 그룹에 넣는다 → 라이브러리의 idleMotion 이 무작위 재생
                    fr.Motions = { Idle: prof.motions.map(function (m) {
                        return { File: m + '.motion3.json' };
                    }) };
                }
                state.emotionMap = prof.emotions || {};
                state.profile = prof;
            }

            json.url = url;          // 상대 경로(moc3·텍스처) 해석 기준
            return json;
        });
    }

    // ── 런타임 동적 로드 ────────────────────────────────────────────────────
    // pixi / cubism4 는 Core 가 확인된 뒤에만 불러온다. Core 없이 cubism4 를 로드하면
    // "Could not find Cubism 4 runtime" uncaught 예외가 나고 580KB 를 헛로드한다.
    function loadScript(src) {
        return new Promise(function (resolve, reject) {
            var s = document.createElement('script');
            s.src = src;
            s.onload = function () { resolve(); };
            s.onerror = function () { reject(new Error('load fail: ' + src)); };
            document.head.appendChild(s);
        });
    }

    /** 로딩 화면(boot_screen.js)에 이 단계 상태를 알린다. 없으면 조용히 넘어간다. */
    function boot2screen(st, detail) {
        try {
            if (window.bootStep) window.bootStep({ key: 'l2d', state: st, detail: detail });
        } catch (e) { /* noop */ }
    }

    function giveUp(why) {
        state.reason = why;
        log(why + ' → 캐릭터 이미지로 표시합니다(정상 동작)');
        document.body.setAttribute('data-live2d', 'off');
        // 실패가 아니라 '꺼짐'이다 — Core/모델이 없는 건 정상 구성이고, 캐릭터 이미지가
        // 그대로 남는다. 로딩 화면에서 로즈(실패)로 보이면 안 된다(설계서 §3.3).
        boot2screen('off', '캐릭터 이미지 사용');
    }

    /** 무대에 "왜 Live2D 가 안 켜졌는지"를 보여준다.
     *  모델을 이미 넣어 둔 사용자에게만 띄운다 — Live2D 를 쓸 생각이 없는 사람에게
     *  상시 표시되는 칩은 그냥 소음이다. (설계서 NFR-CMN-05: 사유 + 다음 행동) */
    function showSetupHint(hint, title) {
        var top = document.querySelector('.stage-top');
        if (!top || document.getElementById('l2d-hint')) return;
        var chip = document.createElement('span');
        chip.id = 'l2d-hint';
        chip.className = 'chip l2d-hint';
        chip.textContent = hint;
        chip.title = title || '';
        var tg = top.querySelector('.tg');
        top.insertBefore(chip, tg || null);
    }

    /** 모델은 있는데 Core 만 없는가? — 그때만 안내를 띄운다. */
    function hintIfModelReady() {
        var name = DEFAULT_MODEL;
        var url = MODEL_DIR + '/' + name + '/' + name + '.model3.json';
        fetch(url).then(function (r) {
            if (!r.ok) return;                    // 모델도 없음 = Live2D 미설정 → 조용히
            showSetupHint('Live2D 꺼짐 · Core 파일 필요',
                'main/static/vendor/live2d/live2dcubismcore.min.js 가 없습니다.\n'
                + 'live2d.com 의 Cubism SDK for Web 에서 Core/live2dcubismcore.min.js 를 넣으면\n'
                + '시작할 때 ' + name + ' 모델이 표시됩니다.');
        }).catch(function () { /* 모델 확인 불가 — 조용히 */ });
    }

    // ── 부팅 ────────────────────────────────────────────────────────────────
    function start() {
        // 진입 게이트 밖 단계다 — 로딩 화면은 이걸 기다리지 않는다(설계서 §3.2).
        boot2screen('run');
        if (!window.Live2DCubismCore) {
            giveUp('Cubism Core 없음 — main/static/vendor/live2d/live2dcubismcore.min.js 를 넣으면 활성화됩니다');
            hintIfModelReady();           // 모델까지 넣어 둔 사용자에게만 사유를 보여준다
            return;                       // 이미지 폴백 유지. 아무것도 건드리지 않는다.
        }
        loadScript('vendor/live2d/pixi.min.js')
            .then(function () { return loadScript('vendor/live2d/cubism4.min.js'); })
            .then(function () {
                if (!window.PIXI || !window.PIXI.live2d || !window.PIXI.live2d.Live2DModel) {
                    giveUp('pixi-live2d-display 초기화 실패');
                    return;
                }
                boot();
            })
            .catch(function (e) { giveUp('Live2D 런타임 로드 실패: ' + e.message); });
    }

    function boot() {
        var stage = activeStage();
        if (!stage) { state.reason = '무대 요소 없음'; boot2screen('off', '무대 요소 없음'); return; }

        // 래퍼가 위치를 잡고(=#vn-char 와 같은 자리), 캔버스는 그 안을 채운다.
        // PIXI 는 autoDensity 로 canvas 의 style.width/height 를 직접 쓰기 때문에
        // 캔버스에 직접 % 배치를 걸면 덮어써진다.
        var box = document.createElement('div');
        box.id = 'vn-live2d-box';
        box.setAttribute('aria-hidden', 'true');
        var canvas = document.createElement('canvas');
        canvas.id = 'vn-live2d';
        box.appendChild(canvas);
        stage.appendChild(box);
        state.box = box;
        state.canvas = canvas;
        state.lastStage = stage;

        try {
            state.app = new window.PIXI.Application({
                view: canvas,
                backgroundAlpha: 0,
                antialias: true,
                autoDensity: true,
                resolution: window.devicePixelRatio || 1,
                resizeTo: box
            });
            // 120Hz 모니터에서 그대로 두면 유휴에도 120fps 로 돈다. 상주 화면이라 60 으로 묶는다
            // (NFR-PRF-01 유휴 CPU / NFR-MOT-04).
            // ⚠ PIXI v6 의 Application 은 기본적으로 **자기 전용 ticker** 를 만든다. 그리고
            //   pixi-live2d-display 는 모델 모션을 Ticker.shared 로 돌린다 — 둘 다 잡아야 한다.
            setFps(FPS_IDLE);

            // 모델은 포인터로 만지지 않는다(박스가 pointer-events:none, 시선은 document
            // mousemove). InteractionManager 는 매 프레임 히트테스트만 돌리므로 떼어낸다.
            try {
                var im = state.app.renderer.plugins && state.app.renderer.plugins.interaction;
                if (im) { im.destroy(); delete state.app.renderer.plugins.interaction; }
            } catch (e2) { /* 버전에 따라 없을 수 있다 */ }
        } catch (e) {
            state.reason = 'PIXI 초기화 실패: ' + e;
            log(state.reason);
            box.remove();
            document.body.setAttribute('data-live2d', 'off');
            boot2screen('err', 'PIXI 초기화 실패');
            return;
        }

        var name = box.getAttribute('data-model') || DEFAULT_MODEL;
        var url = MODEL_DIR + '/' + name + '/' + name + '.model3.json';

        loadSettings(url, name).then(function (settings) {
            return window.PIXI.live2d.Live2DModel.from(settings);
        }).then(function (model) {
            state.model = model;
            state.app.stage.addChild(model);
            layout();
            document.body.setAttribute('data-live2d', 'on');
            state.ready = true;
            log('모델 로드 완료: ' + name);
            var drawables = 0;
            try { drawables = model.internalModel.coreModel.getDrawableCount() || 0; } catch (e3) { /* 버전차 */ }
            boot2screen('ok', name + (drawables ? ' · ' + drawables + ' drawables' : ''));

            // FR-STG-02 마우스 시선 추적 — 무대 위에서만
            document.addEventListener('mousemove', onMouseMove, { passive: true });
            window.addEventListener('resize', layout);
            observeShell();
            claimCharChip();
            loop();
        }).catch(function (e) {
            state.reason = '모델 로드 실패(' + url + '): ' + e;
            log(state.reason);
            try { box.remove(); } catch (e2) {}
            document.body.setAttribute('data-live2d', 'off');
            boot2screen('err', '모델 로드 실패');
        });
    }

    /** 모델을 무대에 맞춘다(캐릭터 이미지와 같은 자리).
     *  높이에 딱 맞추면 머리 위 장식(huohuo 의 유령 등)이 잘린다 — FIT 만큼 여백을 둔다.
     *  가로도 함께 보고 더 빡빡한 쪽을 기준으로 잡아 좌우가 넘치는 것도 막는다. */
    var FIT = 0.96;
    function layout() {
        if (!state.model || !state.box) return;
        var w = state.box.clientWidth || 1;
        var h = state.box.clientHeight || 1;
        var m = state.model;
        try {
            var mw = m.internalModel.width || w;
            var mh = m.internalModel.height || h;
            var scale = Math.min(h / mh, w / mw) * FIT;
            m.scale.set(scale);
            // 정적 이미지가 object-position:bottom right 였다 — 발이 바닥에 닿게 맞춘다
            m.anchor.set(0.5, 1);
            m.position.set(w / 2, h);
        } catch (e) { /* 모델마다 내부 구조가 달라 실패해도 치명적이지 않다 */ }
    }

    // ── 무대 캐릭터 칩 ──────────────────────────────────────────────────────
    // Live2D 가 올라오면 화면의 캐릭터는 그 모델이다(정적 이미지는 가려진다). 그런데
    // #stage-char 는 shell.js 가 vn.charName(= characters/<이름> 프리셋)으로 채우므로
    // 그대로 두면 그림은 huohuo 인데 칩은 YUUKA 라고 나온다. 모델 프로필 이름으로 덮는다.
    // shell.js 도 setCharacter 를 감싸므로, 그 위에 한 번 더 감싸 마지막에 우리가 이긴다.
    function claimCharChip() {
        var prof = state.profile;
        if (!prof || !prof.displayName) return;
        var apply = function () {
            var chip = document.getElementById('stage-char');
            if (chip) chip.textContent = prof.displayName + ' · ' + (prof.role || 'OPERATOR');
            claimTools();
        };
        apply();
        var prev = window.setCharacter;
        if (typeof prev === 'function') {
            window.setCharacter = function () {
                var r = prev.apply(this, arguments);
                apply();                       // 캐릭터 프리셋이 바뀌어도 화면 주인은 모델이다
                return r;
            };
        }
    }

    /** FR-STG-07 표정 프리셋 스트립 — Live2D 가 화면을 담당하면 **모델이 실제로 가진 표정**을
     *  띄운다. shell.js 는 characters/<이름> 프리셋의 감정(정적 이미지용)으로 채우는데,
     *  그건 모델에 없는 이름이라 눌러도 아무 일이 안 일어난다.
     *  덤으로 매핑을 채울 때 콘솔을 안 열고 여기서 바로 눌러 볼 수 있다. */
    function claimTools() {
        var wrap = document.getElementById('stage-tools');
        var prof = state.profile;
        if (!wrap || !prof || !prof.expressions || !prof.expressions.length) return;

        wrap.textContent = '';
        var cap = document.createElement('span');
        cap.className = 'cap';
        cap.textContent = '표정';
        wrap.appendChild(cap);

        var mk = function (name, label, title) {
            var b = document.createElement('button');
            b.type = 'button';
            b.className = 'tl';
            b.textContent = label;
            b.title = title;
            b.setAttribute('aria-label', '표정: ' + title);
            b.setAttribute('aria-pressed', 'false');
            b.addEventListener('click', function () {
                applyExpression(name);
                Array.prototype.forEach.call(wrap.querySelectorAll('.tl'), function (x) {
                    x.setAttribute('aria-pressed', 'false');
                });
                b.setAttribute('aria-pressed', 'true');
            });
            wrap.appendChild(b);
            return b;
        };

        mk(null, '기본', '기본 표정으로 되돌리기').setAttribute('aria-pressed', 'true');

        // 라벨은 앱 감정 이름(한글)을 쓴다. 모델 표정 이름을 영문 앞 2글자로 자르면
        // 'qizi1' 과 'qizi2' 가 둘 다 'qi' 가 되어 서로 구분되지 않는다(실측).
        // emotionMap 은 감정→표정이므로 뒤집어 표정→감정으로 읽는다.
        var back = {};
        Object.keys(state.emotionMap || {}).forEach(function (emo) {
            back[state.emotionMap[emo]] = emo;
        });
        var KO = {
            neutral: '기본', calm: '차분', talk: '대화', happy: '기쁨', smug: '득의',
            surprised: '놀람', flustered: '당황', unamused: '시큰둥', sad: '슬픔'
        };
        var used = {};
        prof.expressions.forEach(function (e) {
            var emo = back[e];
            var label = (emo && KO[emo]) || e.replace(/[^a-zA-Z0-9가-힣]/g, '').slice(0, 2);
            // 그래도 겹치면 번호를 붙여 구분한다
            used[label] = (used[label] || 0) + 1;
            if (used[label] > 1) label = label.slice(0, 1) + used[label];
            mk(e, label, emo ? (KO[emo] + ' (' + e + ')') : e);
        });
    }

    /** 모델 표정 직접 적용(매핑 거치지 않음). name 이 없으면 기본 표정으로. */
    function applyExpression(name) {
        if (!state.model) return;
        try { state.model.expression(name || undefined); } catch (e) { /* 없는 표정 */ }
    }

    // ── 셸 상태 관찰 (chat.js / shell.js 를 건드리지 않는다) ──────────────────
    // shell.js 가 body[data-state] 로 IDLE/LISTENING/THINKING/SPEAKING 을 이미 파생해 두고,
    // 캐릭터 감정은 #vn-char 의 src(…/<감정>.png)에 그대로 드러난다. 그 둘만 보면
    // 기존 코드를 수정하지 않고 FR-STG-04/06 을 붙일 수 있다.
    function observeShell() {
        var applyState = function () {
            var s = document.body.getAttribute('data-state') || 'idle';
            state.speaking = (s === 'speaking');
            if (!state.speaking) state.mouth = 0;
            // 대기 중이 아니면(듣는 중·생각 중·응답 중) 부드럽게, 가만히 있으면 아껴 쓴다
            setFps(s === 'idle' ? FPS_IDLE : FPS_ACTIVE);
        };
        new MutationObserver(applyState).observe(document.body, {
            attributes: true, attributeFilter: ['data-state']
        });
        applyState();

        watchEmotion(activeStage());
    }

    // 감정은 '지금 캔버스가 붙은 무대'의 이미지에서 읽는다. 예전엔 시작 때 활성 무대의 이미지에만
    // 감시를 붙여, reattach 로 캔버스가 다른 대화 pane 으로 옮겨 가도 첫 무대의 감정만 따라갔다(감사).
    function applyEmotion() {
        var img = stageImg(state.lastStage || activeStage());
        if (!img) return;
        var m = /([^/]+)\.png(?:\?.*)?$/.exec(img.getAttribute('src') || '');
        if (m) window.MivisLive2D.setExpression(m[1]);
    }

    function watchEmotion(stage) {
        if (state.emoObs) { try { state.emoObs.disconnect(); } catch (e) {} state.emoObs = null; }
        var img = stageImg(stage);
        if (!img) return;
        state.emoObs = new MutationObserver(applyEmotion);
        state.emoObs.observe(img, { attributes: true, attributeFilter: ['src'] });
        applyEmotion();
    }

    function onMouseMove(ev) {
        if (!state.model || !state.box) return;
        var r = state.box.getBoundingClientRect();
        if (!r.width) return;
        try { state.model.focus(ev.clientX - r.left, ev.clientY - r.top); } catch (e) {}
    }

    // ── 렌더 루프 부속: 립싱크 + 활성 pane 추적 ──────────────────────────────
    // NFR-PRF: 창이 가려지면 멈춘다. PIXI 자체 ticker 는 계속 돌지만 여기서 파라미터만
    // 얹으므로 비용이 작다.
    var attachTick = 0, mouthTick = 0;
    function loop() {
        state.raf = requestAnimationFrame(loop);
        // NFR-PRF-02: 창이 가려지면 모델 렌더까지 멈춘다(파라미터 갱신만 쉬는 게 아니라)
        if (document.hidden) {
            if (state.ticking) {
                tickers().forEach(function (t) { try { t.stop(); } catch (e) {} });
                state.ticking = false;
            }
            return;
        }
        if (!state.ticking) {
            tickers().forEach(function (t) { try { t.start(); } catch (e) {} });
            state.ticking = true;
        }

        // ── 립싱크 (FR-STG-04) ──
        // TTS 는 Python 이 재생하므로 렌더러가 PCM 을 **캡처**할 수는 없다. 대신 Python 이
        // 재생 중 RMS 를 계산해 밀어 준다(voice.py → mivisAudioLevel). 레벨이 들어오는 동안은
        // 그게 진실이므로 body.speaking 게이트보다 우선한다 —
        // body.speaking 은 chat.js 타자기가 좌우해서 **정작 음성이 나가는 구간엔 이미 false** 다.
        // 레벨 소스가 끊기면(300ms) 스스로 입을 닫는다. 안 그러면 마지막 값에서 얼어붙는다.
        var target;
        if (state.mouthDriven) {
            target = (Date.now() - (state.mouthAt || 0) < 300) ? state.mouth : 0;
        } else {
            // 레벨 소스가 없는 경로(외부 서버 위임 등)에서는 기존 근사치를 쓴다.
            if (state.speaking && ++mouthTick % 6 === 0) {
                state.mouth = 0.15 + Math.random() * 0.65;
            }
            target = state.speaking ? state.mouth : 0;
        }
        state.mouthNow += (target - state.mouthNow) * 0.35;
        if (state.model) {
            try {
                state.model.internalModel.coreModel
                    .setParameterValueById('ParamMouthOpenY', state.mouthNow);
            } catch (e) { /* 파라미터 없는 모델 */ }
        }

        // 활성 pane 이 바뀌면 캔버스를 옮긴다(복제 pane 은 캔버스를 공유할 수 없다)
        if (++attachTick % 30 === 0) reattach();
    }

    function reattach() {
        var stage = activeStage();
        if (!stage || !state.box || stage === state.lastStage) return;
        stage.appendChild(state.box);      // 래퍼째로 옮긴다(캔버스만 옮기면 배치가 깨진다)
        state.lastStage = stage;
        watchEmotion(stage);               // 새 무대의 감정 이미지로 감시를 옮긴다
        layout();
    }

    // ── 외부 API ────────────────────────────────────────────────────────────
    window.MivisLive2D = {
        /** Live2D 가 실제로 그려지고 있는가. false 면 캐릭터 이미지가 화면을 담당한다. */
        active: function () { return !!state.ready; },
        /** 못 켜진 이유(진단용). */
        reason: function () { return state.reason; },

        /** FR-STG-06 상태 — 발화 중에만 입을 움직인다. */
        setState: function (s) {
            state.speaking = (s === 'speaking');
            if (!state.speaking) state.mouth = 0;
        },

        /** FR-STG-04 립싱크. 0~1. Python 이 재생 중 RMS 를 밀어 준다(voice.py).
         *  한 번이라도 들어오면 내부 난수 근사는 영구히 멈추고, 소스가 끊기면 입이 닫힌다. */
        setMouth: function (v) {
            state.mouthDriven = true;
            state.mouthAt = Date.now();        // 신선도 — 소스가 죽어도 얼어붙지 않게
            state.mouth = Math.max(0, Math.min(1, Number(v) || 0));
        },

        /** 표정. 앱 감정 이름(happy/sad/…)을 모델 표정 이름으로 매핑해서 적용한다.
         *  매핑이 없으면 이름 그대로 시도하고, 그것도 없으면 조용히 무시(기본 표정 유지). */
        setExpression: function (name) {
            if (!state.model || !name) return;
            var map = state.emotionMap;
            if (map && Object.keys(map).length) {
                // 매핑에 없는 감정(neutral·talk·smug 등)은 **기본 표정으로 되돌린다**.
                // 그대로 두면 직전 표정이 계속 남아 대화 내내 울고 있는 얼굴이 된다.
                applyExpression(map[name] || null);
                return;
            }
            applyExpression(name);             // 프로필 없는 모델 — 이름 그대로 시도
        },

        /** 이 모델이 실제로 가진 표정 이름들(매핑을 채울 때 콘솔에서 확인용). */
        expressions: function () {
            var p = state.profile || PROFILES[DEFAULT_MODEL];
            return p ? p.expressions.slice() : [];
        },

        /** 활성 pane 이 바뀌었을 때 호출(자동 감지도 하지만 즉시 반영용). */
        reattach: reattach
    };

    document.addEventListener('DOMContentLoaded', function () {
        // 셸이 무대를 다 만든 뒤에 붙는다.
        setTimeout(start, 300);
    });
})();
