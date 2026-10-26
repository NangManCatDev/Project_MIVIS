/* char_create_tab.js — 캐릭터 생성/편집 마법사 탭.
 *
 * App 런처(🎭 캐릭터 생성)에서 연다. 한 탭에서 캐릭터를 끝까지 만든다:
 *   상단 모드 드롭다운: "+ 새 캐릭터"(생성) / 기존 캐릭터(편집)
 *   1 기본정보(이름·프롬프트)  ＋ 말투 예시(few-shot)  2 감정 이미지 9장  → 활성화
 *
 * 편집 모드는 각 단계를 독립 재실행한다(기본정보만, 예시만, 이미지만 다시).
 * TTS 학습 위저드는 제거됐다 — 합성을 외부 엔진 서버로 넘기면서 학습은 그쪽 프로젝트의
 * 일이 됐다. 목소리는 설정 → 음성/TTS 에서 서버가 알려 주는 모델 목록으로 고른다.
 *
 * settings_tab.js 와 같은 패턴: IIFE + 정적 pane + whenApiMethodReady 폴링.
 * 캐릭터의 목소리는 여기서 정하지 않는다 — 설정 → 음성/TTS 에서 엔진 서버의 모델 이름으로 고른다.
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


    // ─── STEP 1: 기본정보 저장 ───────────────────────────────────────────────
    function saveBasic() {
        var a = api(); if (!a) return;
        var name = currentName();
        if (!name) { setStatus('이름을 입력하세요', 'err'); return; }
        var fields = {
            displayName: $('cc-displayname').value.trim(),
            role: $('cc-role').value.trim() || 'OPERATOR',
            systemPrompt: $('cc-systemprompt').value,
            ttsSystemPrompt: $('cc-ttssystemprompt').value
        };
        if (_mode !== 'edit') {
            // 새 캐릭터의 기본값. **편집에서는 보내지 않는다** — save_preset 은 받은 키를 그대로 덮어써서,
            // 표시이름만 고쳐 저장해도 prompt 파일 연결이 ''로, 설정에서 고른 음성 모델이 캐릭터 이름으로
            // 되돌아갔다(characters/* 는 git 미추적 — 복구 불가). 화면에 있는 칸만 보낸다.
            fields.prompt = '';
            fields.ttsModel = name;
        }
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
            // 그 사이 다른 캐릭터를 골랐으면 버린다 — 드롭다운에서 ↓ 를 두 번 누르면 두 응답이 모두 붙어
            // A 와 B 의 예시가 섞였고, 그대로 '예시 저장'하면 B 에 A 의 말투가 들어갔다(감사).
            if (currentName() !== name) return;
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





















    // loss 차트 (Canvas 2D — WebGL 비활성)


    // STEP 3 적용(epoch 선택) — settings_list_tts_* 재사용


    function fillFileSel(id, files) {
        var sel = $(id); if (!sel) return;
        sel.innerHTML = '';
        var auto = document.createElement('option'); auto.value = ''; auto.textContent = '(자동: 최신)'; sel.appendChild(auto);
        files.forEach(function (f) { var o = document.createElement('option'); o.value = f; o.textContent = f; sel.appendChild(o); });
    }


    // ─── 진입점 + 바인딩 ─────────────────────────────────────────────────────
    function handleCharacterCreate() { ensureTab(); activate(); loadTab(); }
    window.handleCharacterCreate = handleCharacterCreate;

    document.addEventListener('DOMContentLoaded', function () {
        if ($('cc-mode-select')) $('cc-mode-select').addEventListener('change', onModeChange);
        if ($('cc-save-basic')) $('cc-save-basic').addEventListener('click', saveBasic);
        if ($('cc-example-add')) $('cc-example-add').addEventListener('click', function () { addExampleRow('', ''); });
        if ($('cc-examples-save')) $('cc-examples-save').addEventListener('click', saveExamples);
        if ($('cc-img-import')) $('cc-img-import').addEventListener('click', importImages);
        if ($('cc-activate')) $('cc-activate').addEventListener('click', activateChar);
    });
})();
