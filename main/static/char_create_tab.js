/* char_create_tab.js — 캐릭터 생성/편집 마법사 탭.
 *
 * App 런처(🎭 캐릭터 생성)에서 연다. 한 탭에서 캐릭터를 끝까지 만든다:
 *   상단 모드 드롭다운: "+ 새 캐릭터"(생성) / 기존 캐릭터(편집)
 *   1 기본정보(이름·프롬프트)  2 감정 이미지 9장  3 TTS 음성 학습  4 감정별 참조오디오  → 활성화
 *
 * 편집 모드는 각 단계를 독립 재실행 → 기존 캐릭터의 TTS만 재학습/교체도 여기서(3단계만 다시).
 * 독립 'TTS 학습' 탭을 흡수했으므로, TTS 위저드(검증/학습/적용+loss차트)는 이 파일이 소유한다.
 *
 * settings_tab.js / (구)tts_train_tab.js 패턴: IIFE + 정적 pane + whenApiMethodReady 폴링.
 * TTS char(실험명)는 캐릭터 이름과 동일(export 접두사·TTS_Models 폴더가 이를 가정).
 */
(function () {
    'use strict';

    var PANE = 'pane-char-create';
    var TAB_LABEL = '캐릭터 생성/편집';
    var _tabCreated = false;
    var _mode = 'create';       // 'create' | 'edit'
    var _charName = '';         // 현재 작업 중 캐릭터 이름
    var _characters = [];       // settings_list_characters 결과
    var _emotionsFound = [];    // Step2 이미지 임포트로 확인된 표정(생성 시 preset emotions)
    var _running = false;       // TTS 학습 진행 중
    var _lossPts = [];
    var LOG_CAP = 500;
    var EMOTIONS = ['neutral', 'calm', 'talk', 'happy', 'smug', 'surprised', 'flustered', 'unamused', 'sad'];

    function $(id) { return document.getElementById(id); }
    function api() { return (window.pywebview && window.pywebview.api) ? window.pywebview.api : null; }

    function whenApiMethodReady(methodName, cb, tries) {
        tries = (tries == null) ? 50 : tries;
        var a = api();
        if (a && typeof a[methodName] === 'function') { cb(a); return; }
        if (tries <= 0) { setStatus('캐릭터 API 못 불러옴', 'err'); return; }
        setTimeout(function () { whenApiMethodReady(methodName, cb, tries - 1); }, 100);
    }

    function setStatus(msg, kind) {
        var el = $('charcreate-status');
        if (!el) return;
        el.textContent = msg || '';
        el.className = 'ed-status' + (kind ? ' ' + kind : '');
    }
    function esc(s) { return String(s).replace(/[&<>]/g, function (c) { return ({ '&': '&amp;', '<': '&lt;', '>': '&gt;' })[c]; }); }

    // ─── 탭 생성/활성화 ──────────────────────────────────────────────────────
    function ensureTab() {
        if (_tabCreated) return;
        var tabbar = $('shell-tabs');
        if (!tabbar) return;
        var tab = document.createElement('button');
        tab.className = 'shell-tab';
        tab.setAttribute('role', 'tab');
        tab.dataset.pane = PANE;
        tab.id = 'shell-tab-char-create';
        var label = document.createElement('span');
        label.className = 'tab-label';
        label.textContent = TAB_LABEL;
        var close = document.createElement('span');
        close.className = 'tab-close';
        close.textContent = '×';
        close.title = '닫기';
        tab.appendChild(label); tab.appendChild(close);
        tabbar.appendChild(tab);
        tab.addEventListener('click', function (ev) { if (ev.target === close) return; activate(); });
        close.addEventListener('click', function (ev) { ev.stopPropagation(); closeTab(); });
        _tabCreated = true;
    }
    function activate() { if (window.activatePane) window.activatePane(PANE); }
    function closeTab() {
        var tab = $('shell-tab-char-create');
        var wasActive = tab && tab.classList.contains('active');
        if (tab && tab.parentNode) tab.parentNode.removeChild(tab);
        _tabCreated = false;
        if (wasActive && window.activatePane) window.activatePane('pane-shell');
    }

    // ─── 로드: 캐릭터 목록 + TTS 기본값/환경 ──────────────────────────────────
    function loadTab() {
        whenApiMethodReady('settings_list_characters', function (a) {
            refreshCharList(function () { applyMode(); });
            // TTS 기본값/환경(구 tts_train_tab.js 로직)
            if (a.tts_train_defaults) a.tts_train_defaults().then(function (r) { if (r && r.ok) fillTtsDefaults(r.defaults || {}); }).catch(function () {});
            if (a.tts_train_check_env) a.tts_train_check_env().then(function (r) { applyEnvGate(r || {}); }).catch(function () {});
        });
    }

    function refreshCharList(done) {
        var a = api(); if (!a || !a.settings_list_characters) { if (done) done(); return; }
        a.settings_list_characters().then(function (res) {
            _characters = (res && res.ok && res.characters) ? res.characters : [];
            var sel = $('cc-mode-select');
            if (sel) {
                var cur = sel.value;
                sel.innerHTML = '';
                var opt0 = document.createElement('option');
                opt0.value = ''; opt0.textContent = '+ 새 캐릭터';
                sel.appendChild(opt0);
                _characters.forEach(function (c) {
                    var o = document.createElement('option');
                    o.value = c.name; o.textContent = c.displayName || c.name;
                    sel.appendChild(o);
                });
                if (cur) sel.value = cur;
            }
            if (done) done();
        }).catch(function () { if (done) done(); });
    }

    function findChar(name) {
        for (var i = 0; i < _characters.length; i++) if (_characters[i].name === name) return _characters[i];
        return null;
    }

    // ─── 모드 전환(생성/편집) ────────────────────────────────────────────────
    function onModeChange() {
        applyMode();
    }
    function applyMode() {
        var sel = $('cc-mode-select');
        var val = sel ? sel.value : '';
        if (!val) {
            _mode = 'create'; _charName = '';
            _setVal('cc-name', ''); _setReadonly('cc-name', false);
            _setVal('cc-displayname', ''); _setVal('cc-role', 'OPERATOR');
            _setVal('cc-systemprompt', ''); _setVal('cc-ttssystemprompt', '');
            _emotionsFound = [];
            renderImageBadges({ found: [], missing: EMOTIONS });
        } else {
            _mode = 'edit'; _charName = val;
            var c = findChar(val) || {};
            _setVal('cc-name', val); _setReadonly('cc-name', true);
            _setVal('cc-displayname', c.displayName || '');
            _setVal('cc-role', c.role || 'OPERATOR');
            _setVal('cc-systemprompt', c.systemPrompt || '');
            _setVal('cc-ttssystemprompt', c.ttsSystemPrompt || '');
            _emotionsFound = [];
            renderImageBadges({ found: [], missing: EMOTIONS });
        }
        syncTtsChar();
        refreshApplyLists();
        loadExamples();   // 편집이면 기존 few-shot 채움, 생성이면 비움
        setStatus(_mode === 'create' ? '새 캐릭터 생성 모드' : ('편집: ' + val), '');
    }
    function _setVal(id, v) { var el = $(id); if (el) el.value = (v == null ? '' : v); }
    function _setChk(id, v) { var el = $(id); if (el) el.checked = !!v; }
    function _setReadonly(id, ro) { var el = $(id); if (el) { el.readOnly = ro; el.classList.toggle('cc-locked', ro); } }

    function currentName() {
        var el = $('cc-name');
        return (el ? el.value : '').trim() || _charName;
    }
    // TTS char(실험명) = 캐릭터 이름. 숨김 input 에 동기화.
    function syncTtsChar() {
        var t = $('tts-char');
        if (t) t.value = currentName();
    }

    // ─── STEP 1: 기본정보 저장 ───────────────────────────────────────────────
    function saveBasic() {
        var a = api(); if (!a) return;
        var name = currentName();
        if (!name) { setStatus('이름을 입력하세요', 'err'); return; }
        var fields = {
            displayName: $('cc-displayname').value.trim(),
            role: $('cc-role').value.trim() || 'OPERATOR',
            systemPrompt: $('cc-systemprompt').value,
            ttsSystemPrompt: $('cc-ttssystemprompt').value,
            prompt: '',
            ttsModel: name
        };
        if (_mode === 'edit') {
            if (!a.settings_save_character) { setStatus('편집 API 없음', 'err'); return; }
            a.settings_save_character(name, fields).then(function (r) {
                setStatus(r && r.ok ? '저장됨' : ((r && r.error) || '저장 실패'), r && r.ok ? 'ok' : 'err');
            }).catch(function () { setStatus('저장 오류', 'err'); });
        } else {
            // 생성: validate → create
            a.char_create_validate(name).then(function (v) {
                if (!v || !v.ok) { setStatus((v && v.error) || '이름 오류', 'err'); return; }
                if (v.exists) { setStatus('이미 존재 — 편집 모드로 여세요', 'err'); return; }
                a.char_create_save(name, fields, _emotionsFound, null).then(function (r) {
                    if (r && r.ok) {
                        setStatus('캐릭터 생성됨 — 이제 이미지/음성을 추가하세요', 'ok');
                        _charName = name; _setReadonly('cc-name', true);
                        refreshCharList();
                    } else setStatus((r && r.error) || '생성 실패', 'err');
                }).catch(function () { setStatus('생성 오류', 'err'); });
            }).catch(function () { setStatus('검증 오류', 'err'); });
        }
    }

    // ─── STEP 2: 감정 이미지 임포트 ──────────────────────────────────────────
    function importImages() {
        var a = api(); if (!a || !a.char_import_images) return;
        var name = currentName();
        if (!name) { setStatus('먼저 이름을 입력/저장하세요', 'err'); return; }
        var src = $('cc-img-src').value.trim();
        if (!src) { setStatus('이미지 폴더 경로를 입력하세요', 'err'); return; }
        setStatus('이미지 가져오는 중…', '');
        a.char_import_images(name, src).then(function (res) {
            if (!res || !res.ok) { setStatus((res && res.error) || '이미지 가져오기 실패', 'err'); return; }
            _emotionsFound = res.found || [];
            renderImageBadges(res);
            setStatus('이미지 ' + _emotionsFound.length + '/9 가져옴', _emotionsFound.length ? 'ok' : 'warn');
            // 이미지가 생겨 scan 이 인식 → 목록 갱신(생성 모드면 드롭다운에 등장)
            refreshCharList();
        }).catch(function () { setStatus('이미지 가져오기 오류', 'err'); });
    }
    function renderImageBadges(res) {
        var box = $('cc-img-result'); if (!box) return;
        var found = res.found || [], name = currentName();
        var html = '';
        EMOTIONS.forEach(function (e) {
            var ok = found.indexOf(e) >= 0;
            html += '<span class="cc-emotion-badge ' + (ok ? 'ok' : 'miss') + '">' + (ok ? '✓ ' : '✗ ') + e + '</span>';
        });
        // 미리보기(neutral 우선)
        if (found.length && name) {
            var prev = found.indexOf('neutral') >= 0 ? 'neutral' : found[0];
            html += '<div class="cc-img-preview"><img src="characters/' + encodeURIComponent(name) + '/' + prev + '.png?t=' + (new Date().getTime()) + '" alt="preview"></div>';
        }
        box.innerHTML = html;
        box.hidden = false;
    }

    // ─── STEP 4: 참조오디오 임포트 ───────────────────────────────────────────
    function importRefAudio() {
        var a = api(); if (!a || !a.char_import_ref_audio) return;
        var name = currentName();
        if (!name) { setStatus('먼저 이름을 입력/저장하세요', 'err'); return; }
        var src = $('cc-ref-src').value.trim();
        if (!src) { setStatus('ref_audio 부모 폴더 경로를 입력하세요', 'err'); return; }
        setStatus('참조오디오 가져오는 중…', '');
        a.char_import_ref_audio(name, src).then(function (res) {
            if (!res || !res.ok) { setStatus((res && res.error) || '참조오디오 실패', 'err'); return; }
            var copied = res.copied || {};
            var box = $('cc-ref-result');
            if (box) {
                var keys = Object.keys(copied);
                box.innerHTML = keys.length
                    ? keys.map(function (k) { return '<span class="cc-emotion-badge ok">' + k + ': ' + copied[k] + '</span>'; }).join('')
                    : '<span class="cc-emotion-badge miss">복사된 파일 없음(감정 하위폴더 확인)</span>';
                box.hidden = false;
            }
            setStatus('참조오디오 가져옴', 'ok');
        }).catch(function () { setStatus('참조오디오 오류', 'err'); });
    }

    // ─── 말투 예시(few-shot) ─────────────────────────────────────────────────
    function addExampleRow(user, asst) {
        var list = $('cc-examples-list'); if (!list) return;
        var row = document.createElement('div');
        row.className = 'cc-example-row';
        var u = document.createElement('textarea');
        u.className = 'settings-input cc-ex-user'; u.rows = 2;
        u.placeholder = '사용자 발화'; u.value = user || '';
        var a = document.createElement('textarea');
        a.className = 'settings-input cc-ex-asst'; a.rows = 2;
        a.placeholder = '캐릭터 응답 (끝에 [emotion:xxx] 태그 권장)'; a.value = asst || '';
        var del = document.createElement('button');
        del.className = 'toolbar-btn cc-ex-del'; del.textContent = '✕'; del.title = '이 예시 삭제';
        del.addEventListener('click', function () { if (row.parentNode) row.parentNode.removeChild(row); });
        row.appendChild(u); row.appendChild(a); row.appendChild(del);
        list.appendChild(row);
    }
    function clearExampleRows() {
        var list = $('cc-examples-list'); if (list) list.innerHTML = '';
    }
    function collectExamples() {
        var out = [];
        var rows = document.querySelectorAll('#cc-examples-list .cc-example-row');
        for (var i = 0; i < rows.length; i++) {
            var u = rows[i].querySelector('.cc-ex-user');
            var a = rows[i].querySelector('.cc-ex-asst');
            out.push({ user: u ? u.value : '', assistant: a ? a.value : '' });
        }
        return out;
    }
    function loadExamples() {
        var a = api(); if (!a || !a.char_load_examples) { clearExampleRows(); return; }
        var name = currentName();
        clearExampleRows();
        if (!name) return;
        a.char_load_examples(name).then(function (res) {
            var ex = (res && res.examples) || [];
            ex.forEach(function (p) { addExampleRow(p.user, p.assistant); });
        }).catch(function () {});
    }
    function saveExamples() {
        var a = api(); if (!a || !a.char_save_examples) return;
        var name = currentName();
        if (!name) { setStatus('먼저 캐릭터 이름이 필요합니다', 'err'); return; }
        setStatus('예시 저장 중…', '');
        a.char_save_examples(name, collectExamples()).then(function (res) {
            if (res && res.ok) {
                if (res.skipped) setStatus('빈 예시 — 기존 내용 보존됨', 'warn');
                else setStatus('말투 예시 ' + (res.count || 0) + '쌍 저장됨', 'ok');
            } else setStatus((res && res.error) || '예시 저장 실패', 'err');
        }).catch(function () { setStatus('예시 저장 오류', 'err'); });
    }

    // ─── 활성화 ──────────────────────────────────────────────────────────────
    function activateChar() {
        var a = api(); if (!a || !a.char_activate) return;
        var name = currentName();
        if (!name) { setStatus('이름이 없습니다', 'err'); return; }
        if (_running) { setStatus('학습 중에는 적용할 수 없습니다', 'warn'); return; }
        if (!_emotionsFound.length && _mode === 'create') {
            setStatus('감정 이미지가 없어 화면이 비어 보일 수 있습니다(2단계 먼저)', 'warn');
        }
        setStatus('활성화 중…', '');
        a.char_activate(name).then(function (r) {
            // 백엔드가 ui.character / llm.system_prompt_text / tts.* 를 config 에 썼다.
            // 설정 탭이 든 사본을 갱신하지 않으면 다음 '저장' 이 이 활성화를 되돌린다.
            if (window.MivisInvalidateSettingsConfig) window.MivisInvalidateSettingsConfig();
            setStatus(r && r.ok ? ('활성화됨: ' + name) : ((r && r.error) || '활성화 실패'), r && r.ok ? 'ok' : 'err');
        }).catch(function () { setStatus('활성화 오류', 'err'); });
    }

    // ═══════════════════════════════════════════════════════════════════════
    //  STEP 3: TTS 학습 (구 tts_train_tab.js 로직 흡수) — char = 캐릭터 이름
    // ═══════════════════════════════════════════════════════════════════════
    function fillTtsDefaults(d) {
        _setVal('adv-s1-epochs', d.s1_epochs); _setVal('adv-s1-batch', d.s1_batch); _setVal('adv-s1-save', d.s1_save_every);
        _setVal('adv-s2-epochs', d.s2_epochs); _setVal('adv-s2-batch', d.s2_batch); _setVal('adv-s2-save', d.s2_save_every);
        _setVal('adv-lr', d.text_low_lr_rate); _setVal('adv-gpu', d.gpu); _setVal('adv-lora', d.lora_rank);
        _setChk('adv-half', d.is_half); _setChk('adv-dpo', d.if_dpo); _setChk('adv-gradckpt', d.grad_ckpt);
        _setChk('adv-freevram', d.free_vram_during_train);
    }
    function applyEnvGate(env) {
        var banner = $('ttstrain-env-banner');
        var badge = $('tts-cuda-badge');
        var ok = !!env.cuda_ok && (!env.missing || env.missing.length === 0);
        if (badge) { badge.textContent = env.cuda_ok ? 'CUDA ✓' : 'CUDA ✗ (GPU torch 필요)'; badge.className = 'tts-badge ' + (env.cuda_ok ? 'ok' : 'err'); }
        if (banner) {
            if (ok) { banner.hidden = true; banner.textContent = ''; }
            else {
                var msgs = [];
                if (!env.cuda_ok) msgs.push('CUDA 사용 불가 — GPU(+cu) torch 빌드 필요. 학습 불가.');
                if (env.missing && env.missing.length) msgs.push('사전학습 모델 누락: ' + env.missing.map(function (p) { return p.split(/[\\/]/).pop(); }).join(', '));
                banner.textContent = '⚠ ' + msgs.join('  /  '); banner.hidden = false;
            }
        }
        if ($('tts-start-btn')) $('tts-start-btn').disabled = !ok || _running;
    }
    function validateDataset() {
        var a = api(); if (!a || !a.tts_train_validate_dataset) return;
        syncTtsChar();
        setStatus('검증 중…', '');
        a.tts_train_validate_dataset(currentName(), $('tts-wav-dir').value.trim(), $('tts-list-path').value.trim())
            .then(function (res) { renderValidate(res || {}); }).catch(function () { setStatus('검증 오류', 'err'); });
    }
    function renderValidate(res) {
        var box = $('tts-validate-result'); if (!box) return;
        var html = '';
        if (res.ok) html += '<div class="tts-ok">✓ 검증 통과 (' + (res.n_items || 0) + '개 항목)</div>';
        (res.errors || []).forEach(function (e) { html += '<div class="tts-err">✗ ' + esc(e) + '</div>'; });
        (res.warnings || []).forEach(function (w) { html += '<div class="tts-warn">⚠ ' + esc(w) + '</div>'; });
        box.innerHTML = html; box.hidden = false;
        setStatus(res.ok ? '검증 통과' : '검증 실패', res.ok ? 'ok' : 'err');
    }
    function collectPayload() {
        return {
            char: currentName(),
            wav_dir: $('tts-wav-dir').value.trim(),
            list_path: $('tts-list-path').value.trim(),
            do_preprocess: !$('tts-skip-preprocess').checked,
            train_s1: $('tts-train-s1').checked,
            train_s2: $('tts-train-s2').checked,
            advanced: {
                s1_epochs: numv('adv-s1-epochs'), s1_batch: numv('adv-s1-batch'), s1_save_every: numv('adv-s1-save'),
                s2_epochs: numv('adv-s2-epochs'), s2_batch: numv('adv-s2-batch'), s2_save_every: numv('adv-s2-save'),
                text_low_lr_rate: fnumv('adv-lr'), gpu: numv('adv-gpu'), lora_rank: numv('adv-lora'),
                is_half: $('adv-half').checked, if_dpo: $('adv-dpo').checked, grad_ckpt: $('adv-gradckpt').checked,
                free_vram_during_train: $('adv-freevram').checked
            }
        };
    }
    function numv(id) { var el = $(id); return el ? parseInt(el.value, 10) : undefined; }
    function fnumv(id) { var el = $(id); return el ? parseFloat(el.value) : undefined; }

    function startTrain() {
        var a = api(); if (!a || !a.tts_train_start) return;
        if (!currentName()) { setStatus('먼저 캐릭터 이름이 필요합니다', 'err'); return; }
        _lossPts = []; drawLoss();
        if ($('tts-train-log')) $('tts-train-log').textContent = '';
        setStatus('학습 시작…', '');
        a.tts_train_start(collectPayload()).then(function (res) {
            if (res && res.ok) { setRunning(true); setStatus('학습 진행 중', ''); }
            else setStatus((res && res.error) || '시작 실패', 'err');
        }).catch(function () { setStatus('시작 오류', 'err'); });
    }
    function stopTrain() {
        var a = api(); if (!a || !a.tts_train_stop) return;
        a.tts_train_stop().then(function () { setStatus('중지 요청됨', 'warn'); }).catch(function () {});
    }
    function setRunning(on) {
        _running = on;
        if ($('tts-start-btn')) $('tts-start-btn').disabled = on;
        if ($('tts-stop-btn')) $('tts-stop-btn').disabled = !on;
        if ($('cc-activate')) $('cc-activate').disabled = on;
    }

    // 진행 push 핸들러(백엔드 → 렌더러). 로드 시 1회 등록.
    var STAGE_LABEL = { preprocess: '전처리 중…', train_s1: 'GPT(s1) 학습 중…', train_s2: 'SoVITS(s2) 학습 중…', done: '완료', stopped: '중지됨', error: '오류', idle: '대기 중' };
    window.ttsTrainStage = function (stage) {
        if ($('tts-stage-label')) $('tts-stage-label').textContent = STAGE_LABEL[stage] || stage;
        if (stage === 'train_s1' || stage === 'train_s2') { _lossPts = []; drawLoss(); setBar(0); }
        if (stage === 'done' || stage === 'stopped' || stage === 'error') setRunning(false);
    };
    window.ttsTrainProgress = function (ev) {
        if (!ev) return;
        if (ev.pct != null) setBar(ev.pct);
        if (ev.loss != null) { _lossPts.push({ x: (ev.x != null ? ev.x : _lossPts.length), y: ev.loss }); drawLoss(); }
    };
    window.ttsTrainLog = function (line) {
        var el = $('tts-train-log'); if (!el) return;
        var lines = (el.textContent ? el.textContent.split('\n') : []);
        lines.push(line);
        if (lines.length > LOG_CAP) lines = lines.slice(lines.length - LOG_CAP);
        el.textContent = lines.join('\n'); el.scrollTop = el.scrollHeight;
    };
    window.ttsTrainDone = function (res) {
        setRunning(false);
        if (res && res.ok) { setStatus('학습 완료', 'ok'); setBar(100); refreshApplyLists(); }
        else setStatus('학습 종료(' + ((res && res.stage) || '') + ')', 'warn');
    };
    window.ttsTrainError = function (res) { setRunning(false); setStatus('학습 오류: ' + ((res && res.error) || ''), 'err'); };

    function setBar(pct) { var f = $('tts-progress-fill'); if (f) f.style.width = Math.max(0, Math.min(100, pct)) + '%'; }

    // loss 차트 (Canvas 2D — WebGL 비활성)
    function drawLoss() {
        var c = $('tts-loss-chart'); if (!c) return;
        var ctx = c.getContext('2d'); if (!ctx) return;
        var dpr = window.devicePixelRatio || 1;
        var cssW = c.clientWidth || c.width, cssH = c.clientHeight || c.height;
        if (c.width !== Math.round(cssW * dpr)) { c.width = Math.round(cssW * dpr); c.height = Math.round(cssH * dpr); }
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        ctx.clearRect(0, 0, cssW, cssH);
        var css = getComputedStyle(document.documentElement);
        var fg = (css.getPropertyValue('--s-ok') || '#39C5BB').trim() || '#39C5BB';
        var grid = 'rgba(255,255,255,0.12)';
        var pad = { l: 40, r: 8, t: 8, b: 18 };
        var w = cssW - pad.l - pad.r, h = cssH - pad.t - pad.b;
        ctx.strokeStyle = grid; ctx.lineWidth = 1;
        ctx.beginPath(); ctx.moveTo(pad.l, pad.t); ctx.lineTo(pad.l, pad.t + h); ctx.lineTo(pad.l + w, pad.t + h); ctx.stroke();
        if (_lossPts.length < 2) { ctx.fillStyle = grid; ctx.font = '11px monospace'; ctx.fillText('loss 대기…', pad.l + 8, pad.t + 14); return; }
        var xs = _lossPts.map(function (p) { return p.x; }), ys = _lossPts.map(function (p) { return p.y; });
        var xmin = Math.min.apply(null, xs), xmax = Math.max.apply(null, xs);
        var ymin = Math.min.apply(null, ys), ymax = Math.max.apply(null, ys);
        if (xmax === xmin) xmax = xmin + 1;
        if (ymax === ymin) ymax = ymin + 1;
        function X(x) { return pad.l + (x - xmin) / (xmax - xmin) * w; }
        function Y(y) { return pad.t + (1 - (y - ymin) / (ymax - ymin)) * h; }
        ctx.fillStyle = grid; ctx.font = '10px monospace';
        ctx.fillText(ymax.toFixed(3), 2, pad.t + 9); ctx.fillText(ymin.toFixed(3), 2, pad.t + h);
        ctx.strokeStyle = fg; ctx.lineWidth = 1.5;
        ctx.beginPath();
        _lossPts.forEach(function (p, i) { var x = X(p.x), y = Y(p.y); if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y); });
        ctx.stroke();
    }

    // STEP 3 적용(epoch 선택) — settings_list_tts_* 재사용
    function refreshApplyLists() {
        var a = api(); if (!a || !a.settings_list_tts_models) return;
        a.settings_list_tts_models().then(function (res) {
            var models = (res && res.ok && res.models) ? res.models : [];
            var sel = $('tts-apply-model'); if (!sel) return;
            sel.innerHTML = '';
            models.forEach(function (m) { var o = document.createElement('option'); o.value = m.path; o.textContent = m.name; sel.appendChild(o); });
            refreshApplyFiles();
        }).catch(function () {});
    }
    function refreshApplyFiles() {
        var a = api(); if (!a || !a.settings_list_tts_files) return;
        var sel = $('tts-apply-model');
        var key = (sel && sel.value) || currentName();
        if (!key) return;
        a.settings_list_tts_files(key).then(function (res) {
            fillFileSel('tts-apply-gpt', (res && res.gpt) || []);
            fillFileSel('tts-apply-sovits', (res && res.sovits) || []);
        }).catch(function () {});
    }
    function fillFileSel(id, files) {
        var sel = $(id); if (!sel) return;
        sel.innerHTML = '';
        var auto = document.createElement('option'); auto.value = ''; auto.textContent = '(자동: 최신)'; sel.appendChild(auto);
        files.forEach(function (f) { var o = document.createElement('option'); o.value = f; o.textContent = f; sel.appendChild(o); });
    }
    function applyTts() {
        var a = api(); if (!a || !a.tts_train_apply) return;
        var sel = $('tts-apply-model');
        var modelPath = (sel && sel.value) || ('TTS_Models/' + currentName());
        var char = modelPath.split(/[\\/]/).pop();
        setStatus('TTS 적용 중…', '');
        if (window.MivisInvalidateSettingsConfig) window.MivisInvalidateSettingsConfig();
        a.tts_train_apply(char, modelPath, $('tts-apply-gpt').value, $('tts-apply-sovits').value)
            .then(function (res) { setStatus(res && res.ok ? (res.message || 'TTS 적용 완료') : ((res && res.error) || 'TTS 적용 실패'), res && res.ok ? 'ok' : 'err'); })
            .catch(function () { setStatus('TTS 적용 오류', 'err'); });
    }

    // ─── 진입점 + 바인딩 ─────────────────────────────────────────────────────
    function handleCharacterCreate() { ensureTab(); activate(); loadTab(); }
    window.handleCharacterCreate = handleCharacterCreate;

    document.addEventListener('DOMContentLoaded', function () {
        if ($('cc-mode-select')) $('cc-mode-select').addEventListener('change', onModeChange);
        if ($('cc-name')) $('cc-name').addEventListener('input', syncTtsChar);
        if ($('cc-save-basic')) $('cc-save-basic').addEventListener('click', saveBasic);
        if ($('cc-example-add')) $('cc-example-add').addEventListener('click', function () { addExampleRow('', ''); });
        if ($('cc-examples-save')) $('cc-examples-save').addEventListener('click', saveExamples);
        if ($('cc-img-import')) $('cc-img-import').addEventListener('click', importImages);
        if ($('cc-ref-import')) $('cc-ref-import').addEventListener('click', importRefAudio);
        if ($('cc-activate')) $('cc-activate').addEventListener('click', activateChar);
        // TTS 위저드(흡수)
        if ($('tts-validate-btn')) $('tts-validate-btn').addEventListener('click', validateDataset);
        if ($('tts-start-btn')) $('tts-start-btn').addEventListener('click', startTrain);
        if ($('tts-stop-btn')) $('tts-stop-btn').addEventListener('click', stopTrain);
        if ($('tts-refresh-btn')) $('tts-refresh-btn').addEventListener('click', refreshApplyLists);
        if ($('tts-apply-btn')) $('tts-apply-btn').addEventListener('click', applyTts);
        if ($('tts-apply-model')) $('tts-apply-model').addEventListener('change', refreshApplyFiles);
    });
})();
