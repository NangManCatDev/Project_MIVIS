/* settings_tab.js — 설정을 별도 OS 창 대신 메인 UI 의 HTML 탭으로 연다.
 *
 * 1단계 범위: 캐릭터(대분류) · LLM · 시스템 프롬프트. 나머지 섹션(TTS/캘린더/네이버/위치)은
 * 아직 기존 Tkinter 설정 창에서 변경한다('고급 설정 창 열기' 버튼).
 *
 * 동작:
 *  - handleSettings() → openSettingsTab(): 탭이 없으면 만들고, config 를 불러 폼을 채운 뒤 활성화.
 *  - 캐릭터 선택(B '채워주되 가두지 않음'): 프롬프트/TTS프롬프트 칸을 그 캐릭터 값으로 채운다.
 *  - 저장: settings_get_config 로 받아둔 '전체 config' 에 폼 변경분을 머지해 settings_save 로 보낸다
 *    (기존 _on_settings_save 가 완전한 config 를 기대하므로 부분 누락이 없다).
 *
 * pywebview api 는 메서드가 늦게 붙을 수 있어(풀스크린) 호출을 항상 try/catch 로 감싼다.
 */
(function () {
    'use strict';

    var SETTINGS_PANE = 'pane-settings';
    var TAB_LABEL = '설정';

    // settings_get_config 로 받아둔 최신 전체 config 스냅샷. 저장 시 이 위에 변경분을 머지.
    var _fullConfig = null;
    // 캐릭터 프리셋 목록(name → 묶음). 캐릭터 선택 시 칸 채우기에 사용.
    var _characters = [];
    var _tabCreated = false;
    // 현재 선택 캐릭터의 '디스크 기준' 편집 메타(변경 감지용). onCharacterChange 에서 채운다.
    // { name, displayName, role, systemPrompt, ttsSystemPrompt, ttsModel } — 저장 시 폼과 비교해
    // 바뀐 경우에만 preset.json 을 다시 쓴다.
    var _charBaseline = null;

    // 엔진 서버가 알려 준 목록: [{name, checkpoints[], speakers[], styles[]}]
    var _ttsModels = [];
    var _ttsCurrent = {};       // 서버가 지금 올려 둔 모델 {model, checkpoint, style}

    // TTS 모델 콤보는 config(현재 선택)와 엔진 서버의 모델 목록 둘 다 있어야 올바로 채워진다.
    // 두 비동기 호출은 순서 보장이 없으므로(풀스크린 등), 둘 다 도착했을 때만 채운다.
    // 그러지 않으면 모델 목록이 먼저 오면 첫 모델로 잘못 선택되고 저장된
    // 체크포인트·스타일 선택이 날아가, 그대로 저장 시 config 가 오염된다.
    // ⚠ **파일 범위여야 한다.** 예전엔 doLoad() 안의 지역변수였는데 loadTtsModels()(doLoad 밖 —
    //   '새로고침' 단추도 부른다)가 이 둘을 써서, 서버 목록이 도착하는 순간 ReferenceError 로 죽었다.
    //   상태 줄만 '연결됨'으로 바뀌고 모델·체크포인트·스타일 콤보는 끝내 비어 있었다(692ed95 부터).
    var _gotConfig = false, _gotTtsModels = false;
    function _maybeFillTts() {
        if (_gotConfig && _gotTtsModels) fillTtsModelOptions(_fullConfig || {});
    }

    // AI 파일 접근(읽기 화이트리스트) — 사용자가 추가한 허용 폴더 절대경로 배열.
    // 저장 시 config.agent_fs.allowed_roots 로 머지된다(기본 agent_workspace 는 백엔드가 항상 포함).
    var _agentRoots = [];

    function $(id) { return document.getElementById(id); }

    function api() {
        return (window.pywebview && window.pywebview.api) ? window.pywebview.api : null;
    }

    // pywebview 는 api 객체가 먼저 뜨고 메서드(settings_get_config 등)는 잠깐 뒤 함수로 붙는다
    // (특히 풀스크린). api 객체 유무가 아니라 '그 메서드가 함수인지'를 폴링해야 빈손 로드를 막는다.
    function whenApiMethodReady(methodName, cb, tries) {
        tries = (tries == null) ? 50 : tries;   // 50 × 100ms = 최대 5초 대기
        var a = api();
        if (a && typeof a[methodName] === 'function') { cb(a); return; }
        if (tries <= 0) {
            // 진단: api 객체에 실제로 노출된 키를 상태바에 띄워 원인을 눈으로 본다.
            var keys = a ? Object.keys(a).filter(function (k) { return typeof a[k] === 'function'; }) : null;
            var diag = !a ? 'api 객체 없음'
                : ('api 메서드: ' + (keys && keys.length ? keys.join(', ') : '(0개)'));
            setStatus('설정 API 못 불러옴 — ' + diag, 'err');
            try { console.warn('[settings_tab] api keys =', keys); } catch (e) {}
            return;
        }
        setTimeout(function () { whenApiMethodReady(methodName, cb, tries - 1); }, 100);
    }

    // 저장의 진짜 결말을 기다리는 중인가. settings_save 의 즉시 반환을 성공으로 믿지 않는다.
    var _savePending = false, _saveBackstop = 0;
    // loadAndFill 이 끝난 **뒤에** 띄울 문구. 재조회가 상태줄을 비우므로(doLoad 성공 시
    // setStatus('','')) 여기 맡기지 않으면 '저장됨 ✓' 가 즉시 지워진다.
    var _statusAfterLoad = null;
    // mergeAdvanced 가 저장 도중 발견한 경고. 저장 결과와 함께 보여준다(즉시 띄우면 덮인다).
    var _warnAfterSave = null;

    /** 백엔드가 저장을 끝내면 부른다(Py→JS 푸시 settingsSaved). */
    window.settingsSaved = function (r) {
        if (_saveBackstop) { clearTimeout(_saveBackstop); _saveBackstop = 0; }
        if (!_savePending) return;          // 우리가 시작한 저장이 아니면 무시
        _savePending = false;
        if (r && r.ok) {
            // 재조회가 끝난 뒤에 띄운다 — 먼저 띄우면 '불러오는 중…' 에 덮인다.
            _statusAfterLoad = _warnAfterSave
                ? { msg: '저장됨 ✓ — ' + _warnAfterSave, kind: 'warn' }
                : { msg: '저장됨 ✓', kind: 'ok' };
            _warnAfterSave = null;
            loadAndFill();                  // 백엔드가 캐릭터 묶음을 반영했을 수 있다
        } else {
            setStatus('저장 실패: ' + ((r && r.message) || '알 수 없음'), 'err');
            // 실패했으면 다시 채우지 않는다 — 폼에 남은 사용자 입력이 마지막 사본이다.
        }
    };

    function setStatus(msg, kind) {
        var el = $('settings-status');
        if (!el) return;
        el.textContent = msg || '';
        el.className = 'ed-status' + (kind ? ' ' + kind : '');
    }

    // ─── 탭 생성/활성화 ──────────────────────────────────────────────────────
    // 파일 탭(fs_browser.js)과 같은 방식: #shell-tabs 에 버튼을 추가하고 activatePane 으로 전환.
    function ensureTab() {
        if (_tabCreated) return;
        var tabbar = $('shell-tabs');
        if (!tabbar) return;

        var tab = document.createElement('button');
        tab.className = 'shell-tab';
        tab.setAttribute('role', 'tab');
        tab.dataset.pane = SETTINGS_PANE;
        tab.id = 'shell-tab-settings';

        var label = document.createElement('span');
        label.className = 'tab-label';
        label.textContent = TAB_LABEL;
        var close = document.createElement('span');
        close.className = 'tab-close';
        close.textContent = '×';
        close.title = '닫기';
        tab.appendChild(label);
        tab.appendChild(close);
        tabbar.appendChild(tab);

        tab.addEventListener('click', function (ev) {
            if (ev.target === close) return;
            activate();          // 다시 읽기는 __onPaneChange 훅이 한다(아래 bindPaneHook)
        });
        close.addEventListener('click', function (ev) {
            ev.stopPropagation();
            closeTab();
        });

        _tabCreated = true;
    }

    function activate() {
        if (window.activatePane) window.activatePane(SETTINGS_PANE);
    }

    function closeTab() {
        var tab = $('shell-tab-settings');
        var wasActive = tab && tab.classList.contains('active');
        if (tab && tab.parentNode) tab.parentNode.removeChild(tab);
        _tabCreated = false;
        // 활성 탭이었으면 메인 채팅으로 복귀
        if (wasActive && window.activatePane) window.activatePane('pane-shell');
    }

    // ─── config 로드 → 폼 채우기 ─────────────────────────────────────────────
    function loadAndFill() {
        setStatus('불러오는 중…', '');
        // 메서드가 함수로 붙을 때까지 기다린 뒤 실제 로드(빈손 로드 방지).
        whenApiMethodReady('settings_get_config', function () { doLoad(); });
    }

    function doLoad() {
        var a = api();
        if (!a) { setStatus('설정 API 준비 중…', 'warn'); return; }

        _formDirty = false;               // 폼을 디스크 값으로 다시 채운다
        // 다시 불러올 때마다 '둘 다 도착' 을 처음부터 센다(_maybeFillTts — 파일 범위).
        _gotConfig = false;
        _gotTtsModels = false;

        // 1) 전체 config
        a.settings_get_config().then(function (res) {
            if (!res || !res.ok) { setStatus('config 로드 실패', 'err'); return; }
            _fullConfig = res.config || {};
            fillLlm(_fullConfig);
            fillVoice(_fullConfig);
            fillCalendar(_fullConfig);
            fillKakao(_fullConfig);
            fillLocation(_fullConfig);
            fillUi(_fullConfig);
            fillAgentFs(_fullConfig);
            fillAgentWeb(_fullConfig);
            fillBriefing(_fullConfig);
            fillUserProfile(_fullConfig);
            applyKakaoGate();
            applyPromptGate();
            if (_statusAfterLoad) { setStatus(_statusAfterLoad.msg, _statusAfterLoad.kind); _statusAfterLoad = null; }
            else setStatus('', '');
            _gotConfig = true;
            _maybeFillTts();
        }).catch(function () { setStatus('config 로드 오류', 'err'); });

        // 2) 캐릭터 목록
        if (a.settings_list_characters) {
            a.settings_list_characters().then(function (res) {
                _characters = (res && res.ok && res.characters) ? res.characters : [];
                fillCharacterOptions();
            }).catch(function () { /* noop */ });
        }

        // 3) 프롬프트 목록
        if (a.settings_list_prompts) {
            a.settings_list_prompts().then(function (res) {
                var prompts = (res && res.ok && res.prompts) ? res.prompts : [];
                fillPromptOptions(prompts);
            }).catch(function () { /* noop */ });
        }

        // 4) 엔진 서버의 모델 목록. 채우기는 config 도착 후 _maybeFillTts 에서.
        loadTtsModels();
    }

    function fillLlm(cfg) {
        var llm = cfg.llm || {};
        if ($('set-provider')) $('set-provider').value = llm.provider || 'openai';
        if ($('set-model')) $('set-model').value = llm.model || '';
        if ($('set-apikey')) $('set-apikey').value = llm.api_key || '';
        if ($('set-prompt')) $('set-prompt').value = llm.system_prompt || '';
        refreshPromptPreview();
    }

    /** 다른 브리지(캐릭터 활성화·음성 모델 전환)가 config 를 바꿨을 때
     *  우리가 들고 있는 사본을 버리고 다시 받아 온다.
     *
     *  save() 는 _fullConfig 를 통째로 클론해 그 위에 폼 값을 얹는 방식이라(그래서 폼에
     *  없는 키가 보존된다), 사본이 낡으면 **그 사이 다른 경로가 쓴 값을 되돌려 버린다.**
     *  실제로 다른 화면이 쓴 값이 설정 저장 한 번에 통째로 되돌아간 적이 있다. */
    function invalidateConfig() {
        var a = api();
        if (!a || typeof a.settings_get_config !== 'function') return;
        a.settings_get_config().then(function (res) {
            if (res && res.ok && res.config) _fullConfig = res.config;
        }).catch(function () { /* 실패하면 다음 loadAndFill 이 고쳐 준다 */ });
    }

    // 다른 탭(캐릭터 생성·TTS 학습)이 config 를 바꿨을 때 부른다. 모듈 밖에서도 닿아야 한다.
    window.MivisInvalidateSettingsConfig = invalidateConfig;

    function fillUserProfile(cfg) {
        var u = cfg.user || {};
        _setVal('set-user-name', u.name || '');
        _setVal('set-user-callname', u.call_name || '');
        _setVal('set-user-job', u.job || '');
        _setVal('set-user-profile', u.profile || '');
        refreshAvatarPreview();
    }

    // 백엔드가 아바타를 바꿔 푸시하면 chat.js 가 이걸 불러 설정 미리보기도 맞춘다.
    // (푸시는 채팅 버블·프로필 카드까지 함께 갱신한다 — 아바타를 보는 곳이 셋이다.)
    window.MivisRefreshAvatarPreview = function () { refreshAvatarPreview(); };

    // ─── 사용자 아바타 ────────────────────────────────────────────────────────
    //
    // 파일 선택은 **렌더러가** 한다(<input type="file">). 백엔드에 Tk 다이얼로그를 띄우지
    // 않는 이유: 그쪽은 최대 300초 블로킹인데 브리지 요청 타임아웃은 15초라, 사용자가
    // 탐색기에서 오래 고르면 Promise 가 먼저 죽는다. 여기서 고르면 브리지는 바이트만
    // 받으므로 즉시 끝난다.
    //
    // 보내기 전에 캔버스로 256px 정사각으로 줄인다 — 실제로 28~34px 로 그려지는 그림에
    // 수 MB 사진을 보관할 이유가 없고, 백엔드에 이미지 라이브러리 의존도 생기지 않는다.
    var AV_SIZE = 256;

    function refreshAvatarPreview() {
        var box = $('user-av-prev');
        if (!box) return;
        var u = window.mivisUser || {};
        box.textContent = '';
        if (u.avatarUrl) {
            var im = document.createElement('img');
            im.alt = '';
            im.onerror = function () { box.textContent = (u.name || '나').slice(0, 1); };
            im.setAttribute('src', u.avatarUrl);
            box.appendChild(im);
        } else {
            box.textContent = ((u.name || $('set-user-name') && $('set-user-name').value) || '나').slice(0, 1);
        }
    }

    /** 고른 이미지를 정사각으로 잘라 축소한 PNG data URL 로 만든다. */
    function shrinkToSquare(file, cb) {
        var reader = new FileReader();
        reader.onerror = function () { cb(null, '이미지를 읽지 못했습니다'); };
        reader.onload = function () {
            var img = new Image();
            img.onerror = function () { cb(null, '이미지 형식을 알 수 없습니다'); };
            img.onload = function () {
                try {
                    // 가운데를 정사각으로 잘라낸다 — 원형 마스크에 들어가므로
                    // 비율을 억지로 늘리면 얼굴이 일그러진다.
                    var side = Math.min(img.width, img.height);
                    var sx = (img.width - side) / 2, sy = (img.height - side) / 2;
                    var cv = document.createElement('canvas');
                    cv.width = cv.height = AV_SIZE;
                    var g = cv.getContext('2d');
                    g.drawImage(img, sx, sy, side, side, 0, 0, AV_SIZE, AV_SIZE);
                    cb(cv.toDataURL('image/png'), null);
                } catch (e) { cb(null, '이미지를 변환하지 못했습니다'); }
            };
            img.src = reader.result;
        };
        reader.readAsDataURL(file);
    }

    function initAvatar() {
        var pick = $('set-user-avatar-pick'), clear = $('set-user-avatar-clear'),
            file = $('set-user-avatar-file');
        if (!pick || !file) return;

        pick.addEventListener('click', function () { file.value = ''; file.click(); });
        file.addEventListener('change', function () {
            var f = file.files && file.files[0];
            if (!f) return;                       // 취소는 조용히
            setStatus('이미지 변환 중…', '');
            shrinkToSquare(f, function (dataUrl, err) {
                if (!dataUrl) { setStatus(err || '이미지 처리 실패', 'err'); return; }
                var a = api();
                if (!a || typeof a.user_avatar !== 'function') {
                    setStatus('아바타 기능을 쓸 수 없습니다', 'err'); return;
                }
                a.user_avatar('set', dataUrl).then(function (r) {
                    if (!r || !r.ok) { setStatus((r && r.error) || '아바타 저장 실패', 'err'); return; }
                    setStatus('아바타를 적용했습니다', 'ok');
                    // 화면 갱신은 백엔드의 setUserProfile 푸시가 한다(버블·프로필 카드까지).
                }).catch(function (e) { setStatus('아바타 저장 오류: ' + e, 'err'); });
            });
        });

        if (clear) {
            clear.addEventListener('click', function () {
                var a = api();
                if (!a || typeof a.user_avatar !== 'function') return;
                a.user_avatar('clear').then(function () {
                    setStatus('아바타를 지웠습니다', 'ok');
                }).catch(function () { setStatus('아바타 삭제 오류', 'err'); });
            });
        }
    }

    function fillCharacterOptions() {
        var sel = $('set-character');
        if (!sel) return;
        var cur = (_fullConfig && _fullConfig.ui && _fullConfig.ui.character) || '';
        sel.innerHTML = '';
        _characters.forEach(function (c) {
            var opt = document.createElement('option');
            opt.value = c.name;
            opt.textContent = c.displayName || c.name;
            sel.appendChild(opt);
        });
        if (cur) sel.value = cur;
        // select 값 설정은 'change' 를 발화하지 않으므로, 현재 캐릭터의 편집칸(표시이름/역할/
        // 본문/TTS프롬프트)을 채우고 _charBaseline 을 시드한다. 이게 없으면 로드 직후 드롭다운을
        // 다시 안 누르고 편집·저장 시 collectCharFields 가 null 이라 preset 저장이 누락된다.
        // (1500ms 리로드 후에도 같은 경로를 타 baseline 이 디스크 기준으로 갱신된다.)
        // onCharacterChange 가 아니라 helper 만 호출 → 로드 시 TTS 체크포인트·스타일이 리셋되지 않게.
        fillCharMetaAndBaseline(_findPreset(sel.value));
    }

    function fillPromptOptions(prompts) {
        var sel = $('set-prompt');
        if (!sel) return;
        var cur = sel.value || (_fullConfig && _fullConfig.llm && _fullConfig.llm.system_prompt) || '';
        sel.innerHTML = '';
        (prompts.length ? prompts : [{ name: 'default', display_name: 'Default' }]).forEach(function (p) {
            var opt = document.createElement('option');
            opt.value = p.name;
            opt.textContent = p.display_name || p.name;
            sel.appendChild(opt);
        });
        if (cur) sel.value = cur;
        refreshPromptPreview();
    }

    function refreshPromptPreview() {
        var a = api();
        var name = $('set-prompt') ? $('set-prompt').value : '';
        var prev = $('set-prompt-preview');
        if (!prev) return;
        if (!a || !a.settings_get_prompt || !name) { prev.value = ''; return; }
        a.settings_get_prompt(name).then(function (res) {
            prev.value = (res && res.ok) ? (res.content || '') : '';
        }).catch(function () { prev.value = ''; });
    }

    // ─── 고급 섹션 폼 채우기(음성/TTS · 캘린더 · 네이버 · 위치 · UI) ────────────
    // config 점경로: tts.*, voice.*, calendar.*, kakao.*, location.*, ui.*
    // (TTS 는 voice 하위가 아니라 최상위 tts. 저장 변환 규칙은 _on_settings_save 와 일치.)

    function _setChecked(id, val) { var el = $(id); if (el) el.checked = !!val; }
    function _ttsMissingSelected() {
        var s = $('set-tts-model');
        var o = s && s.selectedOptions && s.selectedOptions[0];
        return !!(o && o.dataset.missing);
    }

    function _setVal(id, val) {
        var el = $(id);
        if (!el) return;
        // 지금 사용자가 그 칸에 쓰고 있으면 건드리지 않는다. 저장 뒤 자동 재조회가
        // 조합 중인 한글을 통째로 날려 버린 적이 있다(설정 폼엔 IME 방어가 없다).
        if (el === document.activeElement) return;
        el.value = (val == null ? '' : val);
    }

    function fillVoice(cfg) {
        var tts = cfg.tts || {};
        var voice = cfg.voice || {};
        _setChecked('set-tts-enabled', tts.enabled !== false);      // 기본 true
        _setChecked('set-voice-enabled', voice.enabled !== false);  // 기본 true
        _setVal('set-voice-lang', voice.language || 'ko-KR');
        _setVal('set-tts-api-url', tts.api_url || 'http://localhost:9880/tts');
        // voice_agent → 없으면 레거시 speak_in_japanese, 그것도 없으면 false
        var va = (tts.voice_agent != null) ? tts.voice_agent
               : (tts.speak_in_japanese != null ? tts.speak_in_japanese : false);
        _setChecked('set-tts-voice-agent', va);
        _setVal('set-tts-prompt', tts.system_prompt || '');         // 빈 값이면 백엔드가 기본 사용
        // 모델·체크포인트·스타일 콤보는 서버 목록이 도착한 뒤 fillTtsModelOptions 가 채운다.
    }

    // 엔진 서버가 알려 준 목록으로 모델·체크포인트·스타일 콤보를 채운다.
    // 로컬 폴더를 뒤지지 않는 이유: 서버가 다른 기계로 옮겨가면 로컬 경로는 의미가 없다.
    function fillTtsModelOptions(cfg) {
        var tts = (cfg || {}).tts || {};
        var mSel = $('set-tts-model');
        if (!mSel) return;
        mSel.innerHTML = '';
        if (!_ttsModels.length) {
            // 목록이 없으면 고를 수 없다는 사실을 그대로 보여 준다(빈 콤보를 남기지 않는다).
            var o = document.createElement('option');
            o.value = ''; o.textContent = '(서버 목록 없음)';
            mSel.appendChild(o);
            _fillSelect('set-tts-ckpt', [], '');
            _fillSelect('set-tts-style', [], '');
            return;
        }
        _ttsModels.forEach(function (m) {
            var o = document.createElement('option');
            o.value = m.name; o.textContent = m.name;
            mSel.appendChild(o);
        });
        var want = tts.model || (_ttsCurrent && _ttsCurrent.model) || _ttsModels[0].name;
        var known = _ttsModels.some(function (m) { return m.name === want; });
        if (!known && tts.model) {
            // 설정에 적힌 모델이 서버 목록에 없다(다른 서버·이름 바뀜). 첫 항목으로 떨어뜨리면 무관한 칸만 고쳐
            // 저장해도 tts.model 이 덮이고 서버 목소리까지 바뀌었다(감사) — 그대로 들고 있다가 그대로 저장한다.
            var keep = document.createElement('option');
            keep.value = tts.model; keep.textContent = '(목록에 없음) ' + tts.model;
            keep.dataset.missing = '1';
            mSel.insertBefore(keep, mSel.firstChild);
            mSel.value = tts.model;
        } else {
            mSel.value = known ? want : _ttsModels[0].name;
        }
        fillTtsSubOptions(tts);
    }

    /** 선택된 모델의 체크포인트·스타일 콤보를 다시 만든다. */
    function fillTtsSubOptions(tts) {
        tts = tts || {};
        var name = $('set-tts-model') ? $('set-tts-model').value : '';
        var m = null;
        for (var i = 0; i < _ttsModels.length; i++) {
            if (_ttsModels[i].name === name) { m = _ttsModels[i]; break; }
        }
        var cks = (m && m.checkpoints) || [];
        var sts = (m && m.styles) || [];
        var wantCk = tts.checkpoint || (_ttsCurrent && _ttsCurrent.checkpoint) || cks[cks.length - 1] || '';
        var wantSt = tts.style || (_ttsCurrent && _ttsCurrent.style) || sts[0] || '';
        _fillSelect('set-tts-ckpt', cks, wantCk);
        _fillSelect('set-tts-style', sts, wantSt);
    }

    function _fillSelect(id, list, want) {
        var sel = $(id);
        if (!sel) return;
        sel.innerHTML = '';
        (list || []).forEach(function (v) {
            var o = document.createElement('option');
            o.value = v; o.textContent = v;
            sel.appendChild(o);
        });
        if (!list || !list.length) {
            var o2 = document.createElement('option');
            o2.value = ''; o2.textContent = '—';
            sel.appendChild(o2);
            return;
        }
        sel.value = (list.indexOf(want) >= 0) ? want : list[0];
    }

    /** 엔진 서버에 모델 목록을 묻는다. 실패하면 사유를 화면에 그대로 쓴다(P-2). */
    function loadTtsModels() {
        var a = api();
        var stateEl = $('tts-srv-state'), msgEl = $('tts-srv-msg');
        if (!a || !a.tts_models) {
            _gotTtsModels = true; _maybeFillTts();
            if (stateEl) { stateEl.textContent = '준비 중'; stateEl.className = 'ed-status'; }
            return;
        }
        if (stateEl) { stateEl.textContent = '조회 중…'; stateEl.className = 'ed-status'; }
        a.tts_models().then(function (res) {
            if (res && res.ok) {
                _ttsModels = res.models || [];
                _ttsCurrent = res.current || {};
                if (stateEl) {
                    stateEl.textContent = '연결됨 · 모델 ' + _ttsModels.length + '개';
                    stateEl.className = 'ed-status ok';
                }
                if (msgEl) msgEl.textContent = _ttsCurrent.model
                    ? ('현재: ' + _ttsCurrent.model + ' / ' + (_ttsCurrent.checkpoint || '—')) : '';
            } else {
                _ttsModels = []; _ttsCurrent = {};
                if (stateEl) { stateEl.textContent = '연결 안 됨'; stateEl.className = 'ed-status warn'; }
                if (msgEl) msgEl.textContent = (res && res.reason) || '엔진 서버에 연결하지 못했습니다';
            }
            _gotTtsModels = true; _maybeFillTts();
        }).catch(function (e) {
            _ttsModels = []; _ttsCurrent = {};
            if (stateEl) { stateEl.textContent = '연결 안 됨'; stateEl.className = 'ed-status warn'; }
            if (msgEl) msgEl.textContent = String(e);
            _gotTtsModels = true; _maybeFillTts();
        });
    }



    function fillCalendar(cfg) {
        var c = cfg.calendar || {};
        _setChecked('set-cal-enabled', !!c.enabled);
        _setVal('set-cal-credentials', c.credentials_file || 'credentials.json');
        _setVal('set-cal-token', c.token_file || 'token.json');
        _setVal('set-cal-interval', (c.update_interval_minutes != null) ? c.update_interval_minutes : 5);
    }

    // 길찾기(카카오) — REST 키 하나로 장소 검색·자동차·도보·대중교통이 전부 돈다.
    // (네이버·ODsay 는 2026-08-07 제거.)
    function fillKakao(cfg) {
        var k = cfg.kakao || {};
        _setChecked('set-kakao-enabled', !!k.enabled);
        _setVal('set-kakao-key', k.rest_api_key || '');
        _setChecked('set-kakao-walk', k.include_access_walk !== false);   // 기본 true
    }

    /** 캐릭터 인라인 본문이 있으면 '프롬프트(파일)' 콤보는 **아무 효과가 없다**.
     *  백엔드가 system_prompt_text 를 먼저 보고 있으면 파일 로드를 건너뛴다.
     *  그런데 화면에서는 고를 수 있게 열려 있어서 "골랐는데 왜 안 바뀌지" 가 된다.
     *  종속을 눈에 보이게 한다(길찾기 게이트와 같은 방식). */
    function applyPromptGate() {
        var body = $('set-char-systemprompt');
        var sel = $('set-prompt');
        if (!sel) return;
        var inline = !!(body && (body.value || '').trim());
        sel.disabled = inline;
        var row = sel.closest ? sel.closest('.settings-field') : null;
        if (row) row.classList.toggle('gsv-disabled', inline);
        var hint = $('hint-prompt-gate');
        if (hint) hint.hidden = !inline;
    }

    /** 길찾기(카카오)가 마스터 게이트다 — 꺼져 있으면 위치 서비스도 백엔드에서
     *  아예 초기화되지 않는다(_initialize_transport 가 조기 return).
     *  화면에서는 독립 스위치처럼 보여서 "켰는데 왜 안 되지" 가 되므로 종속을 보이게 한다. */
    function applyKakaoGate() {
        var on = _checked('set-kakao-enabled');

        ['set-kakao-key', 'set-kakao-walk',
         'set-loc-enabled', 'set-loc-gps', 'set-loc-default',
         'set-loc-home', 'set-loc-work'].forEach(function (id) {
            var el = $(id);
            if (!el) return;
            el.disabled = !on;
            var row = el.closest ? el.closest('.settings-field') : null;
            if (row) row.classList.toggle('gsv-disabled', !on);
        });

        var h = $('hint-loc-gate');
        if (h) h.hidden = on;
    }

    function fillLocation(cfg) {
        var l = cfg.location || {};
        _setChecked('set-loc-enabled', l.enabled !== false);  // 기본 true
        _setChecked('set-loc-gps', l.use_gps !== false);      // 기본 true
        _setVal('set-loc-default', l.default_location || '');
        _setVal('set-loc-home', l.home_location || '');
        _setVal('set-loc-work', l.work_location || '');
        // lat/lng 는 폼에 없음 — 저장 시 클론으로 보존.
    }

    function fillUi(cfg) {
        var u = cfg.ui || {};
        var main = (u.main_display != null) ? u.main_display : 0;
        var vis = (u.second_display != null) ? u.second_display : 1;
        fillDisplayOptions(main, vis);
    }

    /** 디스플레이 콤보를 **실제 모니터 목록**으로 채운다.
     *
     *  예전에는 저장값으로 개수를 지어냈다(Math.max(main+1, vis+1, 2)) — OS 에 묻지 않으니
     *  모니터가 3대여도 2개만 뜨고, 3번째를 고르려면 config.json 을 손으로 고쳐야 하는
     *  자기참조 구조였다. 모니터가 1대여도 2개가 뜨고 고르면 조용히 주모니터로 폴백했다.
     *  이름도 '디스플레이 1/2' 뿐이라 어느 화면인지 알 수 없었다.
     *
     *  브리지가 없거나 실패하면 옛 방식으로 물러난다 — 콤보가 비는 것보다는 낫다.
     */
    function fillDisplayOptions(main, vis) {
        var a = api();
        var put = function (list) {
            ['set-ui-main-display', 'set-ui-vis-display'].forEach(function (id) {
                var sel = $(id);
                if (!sel) return;
                sel.innerHTML = '';
                list.forEach(function (d) {
                    var opt = document.createElement('option');
                    opt.value = String(d.index);
                    opt.textContent = d.text;
                    sel.appendChild(opt);
                });
            });
            // ⚠ _setVal 은 포커스된 칸을 건드리지 않는다(사용자 입력 보호). 그런데 여기서는
            //   방금 option 을 전부 새로 만들었으므로 값을 되돌리지 않으면 select 가 첫 항목
            //   (=0번 모니터)으로 떨어진다 — 가드를 우회해 직접 복원한다.
            var _m = $('set-ui-main-display'), _v = $('set-ui-vis-display');
            if (_m) _m.value = String(main);
            if (_v) _v.value = String(vis);
        };

        var fallback = function () {
            var n = Math.max(main + 1, vis + 1, 2), out = [];
            for (var i = 0; i < n; i++) out.push({ index: i, text: '디스플레이 ' + (i + 1) });
            put(out);
        };

        if (!a || typeof a.list_displays !== 'function') { fallback(); return; }
        a.list_displays().then(function (r) {
            var ds = (r && r.ok && r.displays) ? r.displays : [];
            if (!ds.length) { fallback(); return; }
            put(ds.map(function (d) {
                // 이름·해상도·위치를 다 보여 준다 — 이게 없으면 어느 화면인지 못 고른다.
                var name = d.label || ('디스플레이 ' + (d.index + 1));
                return {
                    index: d.index,
                    text: (d.index + 1) + '. ' + name + '  ' + d.width + '×' + d.height +
                          '  @(' + d.x + ',' + d.y + ')' + (d.primary ? '  · 주 모니터' : '')
                };
            }));
            // 저장값이 지금 없는 모니터를 가리키면(모니터를 뺐다) 사용자에게 알린다.
            var has = function (i) { return ds.some(function (d) { return d.index === i; }); };
            if (!has(main) || !has(vis)) {
                setStatus('저장된 디스플레이 번호가 지금 연결된 모니터(' + ds.length + '대)에 없습니다', 'warn');
            }
        }).catch(fallback);
    }

    // ─── 상태 점검(service_check.py) — 펼치면 한 번, '다시 점검'으로 또 ────────────────
    var _checkRunning = false, _checkLoaded = false;
    var CHECK_MARK = { ok: '✅', warn: '⚠️', err: '❌', off: '⏸' };

    function runServiceCheck() {
        var api = window.pywebview && window.pywebview.api;
        var box = $('set-check-list'), at = $('set-check-at'), btn = $('set-check-run');
        if (!box || _checkRunning) return;
        if (!api || typeof api.service_check !== 'function') {
            box.textContent = '이 환경에서는 점검할 수 없습니다(백엔드 미연결)';
            return;
        }
        _checkRunning = true;
        if (btn) btn.disabled = true;
        if (at) at.textContent = '점검 중… (최대 30초)';
        Promise.resolve(api.service_check()).then(function (r) {
            _checkLoaded = true;
            renderServiceCheck(r || {});
        }).catch(function (e) {
            if (at) at.textContent = '점검 실패: ' + e;
        }).then(function () {
            _checkRunning = false;
            if (btn) btn.disabled = false;
        });
    }

    function renderServiceCheck(r) {
        var box = $('set-check-list'), at = $('set-check-at');
        if (!box) return;
        box.innerHTML = '';
        if (!r.ok && r.error) {
            box.textContent = '점검하지 못했습니다: ' + r.error;
            return;
        }
        (r.items || []).forEach(function (it) {
            var row = document.createElement('div');
            row.className = 'check-row check-' + it.state;
            var head = document.createElement('div');
            head.className = 'check-head';
            var name = document.createElement('b');
            name.textContent = (CHECK_MARK[it.state] || '•') + ' ' + it.label;
            var detail = document.createElement('span');
            detail.className = 'check-detail';
            detail.textContent = it.detail || '';
            head.appendChild(name);
            head.appendChild(detail);
            row.appendChild(head);
            if (it.fix) {
                var fix = document.createElement('div');
                fix.className = 'check-fix';
                fix.textContent = '→ ' + it.fix;
                row.appendChild(fix);
            }
            if (it.action === 'google_connect') {
                var b = document.createElement('button');
                b.type = 'button';
                b.className = 'toolbar-btn check-act';
                b.textContent = 'Google 연결';
                b.addEventListener('click', function () {
                    var api = window.pywebview && window.pywebview.api;
                    if (!api || typeof api.google_connect !== 'function') return;
                    b.disabled = true;
                    b.textContent = '브라우저에서 로그인하세요…';
                    Promise.resolve(api.google_connect()).then(function (res) {
                        if (res && res.ok === false) { b.disabled = false; b.textContent = '실패: ' + (res.reason || ''); }
                    });
                });
                row.appendChild(b);
            }
            box.appendChild(row);
        });
        if (at) at.textContent = (r.problems ? '문제 ' + r.problems + '곳' : '모두 정상') + ' · ' + (r.at || '');
    }

    // 구글 연결이 끝나면(panels.js mivisGoogleAuthDone) 점검이 열려 있던 경우 다시 본다.
    window.addEventListener('mivis-google-auth-done', function () { if (_checkLoaded) runServiceCheck(); });

    // ─── 아침 브리핑(briefing.py) — ⚠ fill 과 collect 는 짝이다 ─────────────────────
    function fillBriefing(cfg) {
        var b = cfg.briefing || {};
        _setChecked('set-brief-enabled', b.enabled !== false);
        if ($('set-brief-time')) $('set-brief-time').value = b.time || '08:00';
        var d = $('set-brief-days');
        if (d) {
            var v = b.days || '매일';
            // '월,수,금' 처럼 대화로 정한 값은 선택지에 없다 — 지우지 않게 그 값으로 한 칸 더 만든다.
            if (!Array.prototype.some.call(d.options, function (o) { return o.value === v; })) {
                var o = document.createElement('option');
                o.value = v; o.textContent = v;
                d.appendChild(o);
            }
            d.value = v;
        }
    }

    function briefingNow() {
        var api = window.pywebview && window.pywebview.api, st = $('set-brief-status'), btn = $('set-brief-now');
        if (!api || typeof api.briefing_now !== 'function') { if (st) st.textContent = '백엔드 미연결'; return; }
        if (btn) btn.disabled = true;
        if (st) st.textContent = '모으는 중… (대화창으로 말합니다)';
        Promise.resolve(api.briefing_now()).then(function (r) {
            if (st) st.textContent = (r && r.ok) ? '대화창을 보세요' : '실패: ' + ((r && r.error) || '');
        }).catch(function (e) { if (st) st.textContent = '실패: ' + e; })
          .then(function () { if (btn) btn.disabled = false; });
    }

    // ─── AI 웹 작업(로그인 유지) — agent_tools 원칙 3-d ─────────────────────────
    // ⚠ fill 과 collect 는 짝이다. 기본이 켜짐이라 값이 없으면(옛 config) 켜진 것으로 보인다.
    function fillAgentWeb(cfg) {
        _setChecked('set-agentweb-keep', (cfg.agent_web || {}).keep_login !== false);
    }

    // AI 브라우저의 로그인·쿠키를 지운다. 사용자의 MIVIS 브라우저는 그대로다(main.js agent_login_clear).
    function clearAgentLogin() {
        var api = window.pywebview && window.pywebview.api;
        if (!api || typeof api.agent_login_clear !== 'function') {
            setStatus('이 환경(pywebview)에서는 AI 브라우저 로그인을 지울 수 없습니다', 'warn');
            return;
        }
        var btn = $('set-agentweb-clear');
        if (btn) btn.disabled = true;
        Promise.resolve(api.agent_login_clear()).then(function (r) {
            if (r && r.ok) setStatus('AI 브라우저의 로그인을 모두 지웠습니다', 'ok');
            else setStatus('지우지 못했습니다: ' + ((r && r.error) || ''), 'err');
        }).catch(function (e) { setStatus('지우지 못했습니다: ' + e, 'err'); })
          .then(function () { if (btn) btn.disabled = false; });
    }

    // ─── AI 파일 접근(읽기 화이트리스트) ──────────────────────────────────────
    function fillAgentFs(cfg) {
        var af = cfg.agent_fs || {};
        var roots = af.allowed_roots;
        _agentRoots = Array.isArray(roots) ? roots.slice() : [];
        renderAgentRoots();
    }

    function renderAgentRoots() {
        var box = $('set-agentfs-list');
        if (!box) return;
        box.innerHTML = '';
        if (!_agentRoots.length) {
            var empty = document.createElement('p');
            empty.className = 'settings-hint';
            empty.textContent = '추가된 폴더가 없습니다. (기본 작업 폴더만 읽습니다)';
            box.appendChild(empty);
            return;
        }
        _agentRoots.forEach(function (path, idx) {
            var row = document.createElement('div');
            row.className = 'agentfs-row';

            var pathEl = document.createElement('span');
            pathEl.className = 'agentfs-path';
            pathEl.textContent = path;
            pathEl.title = path;

            var del = document.createElement('button');
            del.type = 'button';
            del.className = 'toolbar-btn agentfs-del';
            del.textContent = '삭제';
            del.addEventListener('click', function () { removeAgentRoot(idx); });

            row.appendChild(pathEl);
            row.appendChild(del);
            box.appendChild(row);
        });
    }

    function removeAgentRoot(idx) {
        _agentRoots.splice(idx, 1);
        renderAgentRoots();
    }

    // Electron 다이얼로그는 역슬래시, Tk 는 슬래시로 경로를 준다. 저장 형식이 갈리면 같은
    // 폴더가 두 줄로 쌓이고 중복 검사도 못 한다 — 슬래시로 통일한다(Py 의 Path 는 둘 다 읽는다).
    function normRoot(p) {
        var s = String(p || '').trim().replace(/\\/g, '/');
        if (s.length > 3) s = s.replace(/\/+$/, '');   // 'C:/' 같은 드라이브 루트는 보존
        return s;
    }
    function sameRoot(a, b) { return normRoot(a).toLowerCase() === normRoot(b).toLowerCase(); }

    /** 폴더 선택창을 띄운다. Electron 이면 Node 다이얼로그(pick_path)를 쓴다.
     *
     *  Py 의 pick_folder 는 Tk 다이얼로그인데 그 부모(Tk root)가 withdraw 된 숨은 창이다.
     *  Windows 는 포그라운드를 쥔 프로세스(Electron)의 전체화면 창 위로 남의 프로세스 창을
     *  올려 주지 않는다 — 그래서 다이얼로그가 키오스크 창 **뒤에서** 열려 "눌러도 아무 반응이
     *  없다"로 보였다. pick_path 는 mainWin 을 부모로 주는 모달이라 항상 위에 뜬다
     *  (main.js 의 api:pick_path — 건강 데이터 가져오기가 이미 같은 이유로 이걸 쓴다).
     *  pywebview 백엔드에는 pick_path 가 없으므로 그때만 pick_folder 로 폴백한다.
     */
    function pickFolder() {
        var a = api();
        if (a && typeof a.pick_path === 'function') {
            return Promise.resolve(a.pick_path({ mode: 'dir', title: 'AI 가 읽을 폴더 선택' }));
        }
        if (a && typeof a.pick_folder === 'function') {
            return Promise.resolve(a.pick_folder('AI 가 읽을 폴더 선택'));
        }
        return Promise.reject(new Error('폴더 선택 API 준비 중'));
    }

    function addAgentRoot() {
        pickFolder().then(function (res) {
            if (!res || !res.ok) {
                if (res && res.error) setStatus('폴더 선택 실패: ' + res.error, 'err');
                return;   // 취소(path 빈문자열)면 조용히 무시
            }
            var path = normRoot(res.path);
            if (!path) return;                                   // 취소
            var dup = _agentRoots.some(function (r) { return sameRoot(r, path); });
            if (dup) {                                           // 중복 방지
                setStatus('이미 추가된 폴더입니다', 'warn');
                return;
            }
            _agentRoots.push(path);
            renderAgentRoots();
            setStatus('폴더 추가됨 — 저장을 눌러 적용하세요', 'ok');
        }).catch(function (e) { setStatus('폴더 선택 오류: ' + e, 'err'); });
    }

    // ─── 캐릭터 선택: 묶음 칸 채우기 (B '채워주되 가두지 않음') ────────────────
    function _findPreset(name) {
        for (var i = 0; i < _characters.length; i++) {
            if (_characters[i].name === name) return _characters[i];
        }
        return null;
    }

    // 현재 선택 캐릭터의 편집칸(표시이름/역할/본문/TTS프롬프트)을 채우고 _charBaseline 시드.
    // TTS 모델 콤보/파일 리셋은 건드리지 않는다 → 로드 시 호출해도 저장된 체크포인트·스타일 선택이 안전.
    function fillCharMetaAndBaseline(preset) {
        if (!preset) return;
        // _setVal — 지금 쓰고 있는 칸은 건드리지 않는다. 직접 .value 로 덮던 동안, 저장하고 계속 치면 몇 초 뒤
        // 저장 완료 재조회가 그 뒤에 친 글자와 조합 중인 한글을 지웠다(감사). baseline 은 디스크 값 그대로.
        _setVal('set-char-displayname', preset.displayName || '');
        _setVal('set-char-role', preset.role || '');
        _setVal('set-char-systemprompt', preset.systemPrompt || '');
        // 프롬프트(파일) 이름 콤보 + 읽기전용 미리보기 — 본문 없을 때의 폴백 경로.
        if (!preset.systemPrompt && preset.prompt && $('set-prompt')) {
            $('set-prompt').value = preset.prompt;
            refreshPromptPreview();
        } else if (preset.systemPrompt && $('set-prompt-preview')) {
            $('set-prompt-preview').value = '';   // 본문 캐릭터면 읽기전용 미리보기는 비움
        }
        // 칸과 baseline 은 **항상 같은 값**이어야 한다. 한쪽만 두면 changed 가 오검출되어
        //   이전 캐릭터의 TTS 프롬프트가 지금 캐릭터의 preset.json 에 써진다(실측).
        //   그래서 비었어도 그대로 반영한다.
        //   ⚠ 그러면 config.tts.system_prompt 가 ''로 덮일 수 있는데, 그건 여기가 아니라
        //     collect 에서 막는다(빈 칸이면 config 값을 건드리지 않는다).
        _setVal('set-tts-prompt', preset.ttsSystemPrompt || '');
        applyPromptGate();
        // 저장 시 '바뀐 것만 preset.json 에 쓰기' 위해 디스크 기준값을 기록.
        _charBaseline = {
            name: preset.name,
            displayName: preset.displayName || '',
            role: preset.role || '',
            systemPrompt: preset.systemPrompt || '',
            ttsSystemPrompt: preset.ttsSystemPrompt || '',
            // 위 changed 비교가 이 값을 쓴다. 인라인 본문이 있으면 프롬프트 파일은 안 쓰이므로
            // collectCharFields 도 그때 ''를 담는다(같은 규칙이어야 비교가 맞다).
            prompt: preset.systemPrompt ? '' : (preset.prompt || ''),
            ttsModel: preset.ttsModel || '',
        };
    }

    function onCharacterChange() {
        var sel = $('set-character');
        if (!sel) return;
        var preset = _findPreset(sel.value);
        if (!preset) return;
        // 편집칸 채우기 + baseline 시드(로드/선택 공통).
        fillCharMetaAndBaseline(preset);
        // 사용자가 '직접 캐릭터를 바꿨을 때'만: TTS 모델을 그 캐릭터 것으로 맞추고
        // 체크포인트·스타일을 그 모델 것으로 다시 채운다(모델이 바뀌었으니).
        var mSel = $('set-tts-model');
        if (preset.ttsModel && mSel) {
            var has = false;
            for (var j = 0; j < mSel.options.length; j++) {
                if (mSel.options[j].value === preset.ttsModel) { has = true; break; }
            }
            if (has) {
                mSel.value = preset.ttsModel;
                fillTtsSubOptions({});        // 체크포인트·스타일을 그 모델 것으로
            }
        }
    }

    // ─── 고급 섹션 → next config 머지(모든 변환은 Tkinter _on_save 와 동일) ────
    function _num(v, dflt) { var n = parseInt(v, 10); return isNaN(n) ? dflt : n; }

    /** 숫자 필드를 범위로 가둔다 — 화면의 min= 은 이 페이지에 <form> 이 하나도 없어
     *  강제되지 않는다(브라우저 검증은 폼 제출 때만 돈다). */
    function _numClamp(v, dflt, lo, hi) {
        var x = _num(v, dflt);
        if (lo != null && x < lo) x = lo;
        if (hi != null && x > hi) x = hi;
        return x;
    }
    function _checked(id) { var el = $(id); return el ? !!el.checked : undefined; }
    function _value(id) { var el = $(id); return el ? el.value : undefined; }

    function mergeAdvanced(next) {
        // voice + tts
        next.voice = next.voice || {};
        if ($('set-voice-enabled')) next.voice.enabled = _checked('set-voice-enabled');
        if ($('set-voice-lang')) next.voice.language = _value('set-voice-lang');

        next.tts = next.tts || {};
        if ($('set-tts-enabled')) next.tts.enabled = _checked('set-tts-enabled');
        if ($('set-tts-api-url')) {
            var _u = (_value('set-tts-api-url') || '').trim();
            if (_u) next.tts.api_url = _u;          // 빈 칸으로 주소를 지우지 않는다
        }
        // 이 엔진은 일본어 전용이라 voice_agent 가 꺼져 있으면 소리가 안 난다.
        next.tts.voice_agent = _checked('set-tts-voice-agent');
        // 빈 칸으로 기존 값을 지우지 않는다 — 캐릭터에 ttsSystemPrompt 가 없으면 칸이 비는데,
        // 그걸 그대로 쓰면 사용자가 config 에 넣어 둔 음성 프롬프트가 소멸한다.
        var _tp = $('set-tts-prompt') ? (_value('set-tts-prompt') || '').trim() : null;
        if (_tp) next.tts.system_prompt = _tp;
        // 모델 선택은 config 에 기록만 한다. 실제 전환은 tts_set_model 이 서버에 시킨다
        // (아래 저장 완료 후). 목록을 못 받았으면 기존 값을 건드리지 않는다.
        if (_ttsModels.length) {
            var _m = _value('set-tts-model'), _c = _value('set-tts-ckpt'), _st = _value('set-tts-style');
            if (_m) next.tts.model = _m;
            if (_c) next.tts.checkpoint = _c;
            if (_st) next.tts.style = _st;
        }

        // calendar
        next.calendar = next.calendar || {};
        if ($('set-cal-enabled')) {
            next.calendar.enabled = _checked('set-cal-enabled');
            // 백엔드가 '인증 파일이 있으면 자동 활성화' 를 하는데, 사용자가 직접 끈 것을
            // 되켜면 안 된다. 화면에서 저장했다는 사실 자체를 남겨 그 판단 근거로 쓴다.
            next.calendar.enabled_by_user = true;
        }
        if ($('set-cal-credentials')) next.calendar.credentials_file = _value('set-cal-credentials') || 'credentials.json';
        if ($('set-cal-token')) next.calendar.token_file = _value('set-cal-token') || 'token.json';
        // 0·음수를 넣으면 CalendarService 의 sleep 루프가 타이트해져 CPU 를 태우고
        // Google API 를 쉬지 않고 호출한다. 화면의 min="1" 은 강제되지 않으므로 여기서 가둔다.
        if ($('set-cal-interval')) {
            next.calendar.update_interval_minutes = _numClamp(_value('set-cal-interval'), 5, 1, 1440);
        }

        // 길찾기(카카오) — 이 키 하나로 장소 검색·자동차·도보·대중교통이 전부 된다.
        // (네이버·ODsay 섹션은 2026-08-07 제거. 옛 config 에 남아 있어도 클론이 그대로
        //  들고 가지만 백엔드가 읽지 않는다.)
        next.kakao = next.kakao || {};
        if ($('set-kakao-enabled')) next.kakao.enabled = _checked('set-kakao-enabled');
        if ($('set-kakao-key')) next.kakao.rest_api_key = _value('set-kakao-key');
        if ($('set-kakao-walk')) next.kakao.include_access_walk = _checked('set-kakao-walk');
        if (next.kakao.timeout_sec == null) next.kakao.timeout_sec = 10;
        if (next.kakao.retry == null) next.kakao.retry = 3;

        // location (lat/lng 는 클론에 그대로 보존)
        next.location = next.location || {};
        if ($('set-loc-enabled')) next.location.enabled = _checked('set-loc-enabled');
        if ($('set-loc-gps')) next.location.use_gps = _checked('set-loc-gps');
        if ($('set-loc-default')) next.location.default_location = _value('set-loc-default');
        if ($('set-loc-home')) next.location.home_location = _value('set-loc-home');
        if ($('set-loc-work')) next.location.work_location = _value('set-loc-work');

        // ui (gui_backend/display_mode/character* 는 클론 보존)
        next.ui = next.ui || {};
        // ⚠ 콤보에 선택지가 없으면(모니터를 뽑아 저장값이 목록에 없음) _value 가 '' 를 준다.
        //   그걸 _num 의 기본값으로 떨어뜨리면 **사용자가 고른 적 없는 0/1 로 조용히 덮인다.**
        //   빈 값이면 클론에 있던 값을 그대로 둔다.
        var _md = $('set-ui-main-display') ? _value('set-ui-main-display') : null;
        if (_md !== null && _md !== '') next.ui.main_display = _num(_md, 0);
        if ($('set-ui-vis-display')) {
            // run.py 는 ui.second_display 를 정본으로 읽는다.
            var _raw = _value('set-ui-vis-display');
            if (_raw !== '' && _raw != null) {
                next.ui.second_display = _num(_raw, 1);
            }
        }

        // agent_fs (AI 읽기 화이트리스트) — UI 에서 편집한 폴더 목록을 그대로 반영.
        next.agent_fs = next.agent_fs || {};
        next.agent_fs.allowed_roots = _agentRoots.slice();

        // briefing — fillBriefing 과 짝. 시각이 비면 그대로 둔다(빈 값을 저장하지 않는다).
        if ($('set-brief-enabled')) {
            next.briefing = next.briefing || {};
            next.briefing.enabled = _checked('set-brief-enabled');
            var _bt = $('set-brief-time') ? String($('set-brief-time').value || '').trim() : '';
            if (_bt) next.briefing.time = _bt;
            if ($('set-brief-days')) next.briefing.days = _value('set-brief-days') || '매일';
        }

        // agent_web — 체크 상자가 있을 때만(fillAgentWeb 과 짝).
        if ($('set-agentweb-keep')) {
            next.agent_web = next.agent_web || {};
            next.agent_web.keep_login = _checked('set-agentweb-keep');
        }

        // 사용자 정보 — 양끝 공백만 털고 줄바꿈은 살린다(사용자가 쓴 서식이 곧 내용이다).
        // ⚠ 이 블록과 fillUserProfile 은 **짝** 이다. 채우기 없이 이것만 있으면 설정 탭을
        //   열고 아무거나 저장하는 순간 빈 textarea 값이 프로필을 덮어써 사라진다.
        //   아바타는 여기 없다 — config 가 아니라 파일 존재로 판정한다. config 에 넣으면
        //   '아바타 선택(백엔드가 config 수정) → 사용자가 저장(낡은 클론이 되돌림)' 경합이 생긴다.
        next.user = next.user || {};
        if ($('set-user-name')) next.user.name = (_value('set-user-name') || '').trim();
        if ($('set-user-callname')) next.user.call_name = (_value('set-user-callname') || '').trim();
        if ($('set-user-job')) next.user.job = (_value('set-user-job') || '').trim();
        if ($('set-user-profile')) next.user.profile = (_value('set-user-profile') || '').trim();
    }


    // ─── 현재 캐릭터의 편집 메타 수집 + 변경 여부 판정 ─────────────────────────
    // 반환: { name, fields, changed } | null. preset.json 저장 + 즉시 적용에 쓴다.
    function collectCharFields() {
        var name = ($('set-character') && $('set-character').value) || '';
        // baseline 이 현재 캐릭터 것이 아니면(아직 선택 이벤트 전 등) 편집으로 보지 않는다.
        if (!name || !_charBaseline || _charBaseline.name !== name) return null;

        var body = _value('set-char-systemprompt') || '';   // 본문은 trim 금지(서식 보존)
        var fields = {
            displayName: (_value('set-char-displayname') || '').trim(),
            role: (_value('set-char-role') || '').trim(),
            systemPrompt: body,
            ttsSystemPrompt: (_value('set-tts-prompt') || '').trim(),
        };
        // 본문이 있으면 prompt(이름)는 비워 본문 우선; 없으면 선택된 이름을 유지.
        fields.prompt = body ? '' : (_value('set-prompt') || '');
        // 캐릭터의 음성 모델 = 엔진 서버의 모델 이름. '(목록에 없음)' 자리표시는 고른 것이 아니다.
        if (_value('set-tts-model') && !_ttsMissingSelected()) fields.ttsModel = _value('set-tts-model');

        var b = _charBaseline;
        var changed =
            fields.displayName !== b.displayName ||
            fields.role !== b.role ||
            fields.systemPrompt !== b.systemPrompt ||
            fields.ttsSystemPrompt !== b.ttsSystemPrompt ||
            // prompt(프롬프트 파일 콤보)가 빠져 있었다 — 콤보만 바꾸면 changed=false 라
            // preset.json 이 안 써지고, 나중에 캐릭터를 재적용할 때 옛 값이 되살아났다.
            fields.prompt !== b.prompt ||
            (fields.ttsModel != null && fields.ttsModel !== b.ttsModel);
        return { name: name, fields: fields, changed: changed };
    }

    // ─── 저장: 전체 config 에 변경분 머지 → settings_save ────────────────────
    function save() {
        var a = api();
        if (!a || !a.settings_save) { setStatus('저장 API 준비 중…', 'warn'); return; }
        if (!_fullConfig) { setStatus('먼저 설정을 불러오세요', 'warn'); return; }

        // 받아둔 전체 config 를 복제해 변경분만 덮어쓴다(다른 섹션 보존).
        var next = JSON.parse(JSON.stringify(_fullConfig));
        next.llm = next.llm || {};
        if ($('set-provider')) next.llm.provider = $('set-provider').value;
        if ($('set-model')) next.llm.model = $('set-model').value.trim();
        if ($('set-apikey')) next.llm.api_key = $('set-apikey').value;
        if ($('set-prompt')) next.llm.system_prompt = $('set-prompt').value;

        // 현재 캐릭터의 편집 메타 수집(변경 여부 포함). preset.json 저장 + 즉시 적용에 쓴다.
        var charEdit = collectCharFields();   // {name, fields, changed} | null

        // 캐릭터(대분류) — ui.character 갱신. 백엔드가 character_applied 와 비교해 묶음을 채운다.
        var charSel = $('set-character');
        if (charSel && charSel.value) {
            next.ui = next.ui || {};
            var prevChar = next.ui.character;
            next.ui.character = charSel.value;
            // 캐릭터를 실제로 바꿨으면 백엔드가 프리셋 값으로 채우도록 character_applied 를 비운다.
            // (안 바꿨으면 그대로 둬서 사용자 오버라이드 유지. 같은 캐릭터의 프리셋 편집은
            //  아래 Option A 로 직접 반영하므로 여기서 비우지 않는다 — TTS 수동 선택 보존.)
            if (prevChar !== charSel.value) next.ui.character_applied = '';
        }

        // ── 고급 섹션 머지(음성/TTS · 캘린더 · 네이버 · 위치 · UI) ──────────────
        // next 는 전체 클론이라, 손대지 않는 키(tts.api_url, location.*_lat/_lng,
        // calendar.default_range_days, kakao 상수, ui.gui_backend/display_mode 등)는
        // 자동 보존된다(Tkinter 의 '나머지 전부 보존' 로직 대체). 모든 변환은 _on_save 와 동일.
        mergeAdvanced(next);

        // ── Option A: 현재 캐릭터 프리셋을 편집했으면 본문을 config 에 직접 반영 ──────
        // character_applied 를 비워 재적용시키면 TTS 체크포인트·스타일 수동 선택까지 리셋되므로,
        // 대신 편집한 시스템 프롬프트 본문을 곧장 llm.system_prompt_text 로 써서 이번 저장의
        // _initialize_llm 에 바로 먹게 한다(=즉시 적용). preset.json 영속은 아래에서 따로 한다.
        if (charEdit && charEdit.changed) {
            next.llm = next.llm || {};
            if (charEdit.fields.systemPrompt) {
                next.llm.system_prompt_text = charEdit.fields.systemPrompt;
            } else {
                // 본문을 비웠으면 인라인 오버라이드는 항상 제거하고 이름 폴백으로 복귀.
                // (이름까지 비어 있으면 백엔드가 기본 프롬프트로 폴백 — stale 본문 잔존 방지.)
                delete next.llm.system_prompt_text;
                if (charEdit.fields.prompt) next.llm.system_prompt = charEdit.fields.prompt;
            }
            // tts.system_prompt 는 mergeAdvanced 가 이미 set-tts-prompt 에서 반영함.
        }

        // 낙관적으로 로컬 스냅샷을 먼저 갱신 — 저장은 백엔드에서 비동기로 진행되므로(아래),
        // 곧바로 재조회하면 옛 config 를 읽는 경쟁이 생긴다. 스냅샷을 next 로 두면 재조회 없이도
        // 다음 저장이 올바른 베이스에서 머지된다.
        _fullConfig = next;

        setStatus('저장 중…', '');

        function doConfigSave() {
            return a.settings_save(next).then(function (res) {
                if (!res || !res.ok) {
                    setStatus('저장 실패: ' + ((res && res.error) || '알 수 없음'), 'err');
                    return;
                }
                // 백엔드 저장(_on_settings_save)은 TTS/LLM 재초기화를 포함해 수 초 걸릴 수 있고
                // 백그라운드 스레드에서 돈다. 캐릭터 묶음 반영 결과를 폼에 되비추기 위해
                // 잠깐 뒤 한 번 재조회한다(경쟁 회피용 지연).
                // ⚠ 여기서 '저장됨 ✓' 라고 단정하지 않는다 — settings_save 의 ok 는
                //   '스레드를 띄웠다' 는 뜻이지 '디스크에 썼다' 가 아니다. 진짜 결말은
                //   백엔드가 settingsSaved 푸시로 알려 준다(_push_settings_result).
                setStatus('저장 중…', '');
                _savePending = true;
                // 모델 전환은 **서버에 따로 시켜야** 반영된다 — config 에 적는 것만으로는
                // 이미 떠 있는 서버가 알 길이 없다. 모델 로드에 시간이 걸리므로 저장과
                // 나란히 보내고, 실패하면 사유를 상태줄에 남긴다(조용히 옛 목소리로 두지 않는다).
                (function () {
                    var a2 = api();
                    if (!a2 || !a2.tts_set_model || !_ttsModels.length) return;
                    var m = _value('set-tts-model'), c = _value('set-tts-ckpt'), st = _value('set-tts-style');
                    if (!m || _ttsMissingSelected()) return;    // 목록에 없는 모델로 서버를 흔들지 않는다
                    var same = _ttsCurrent && _ttsCurrent.model === m
                            && _ttsCurrent.checkpoint === c && (_ttsCurrent.style || '') === (st || '');
                    if (same) return;                      // 바뀐 게 없으면 서버를 흔들지 않는다
                    a2.tts_set_model(m, c, st, '').then(function (r) {
                        if (r && r.ok) { _ttsCurrent = r.current || {}; return; }
                        _warnAfterSave = '음성 모델 전환 실패: ' + ((r && r.reason) || '알 수 없음');
                    }).catch(function (e) {
                        _warnAfterSave = '음성 모델 전환 실패: ' + e;
                    });
                })();
                // 푸시가 안 오는 경우(구 백엔드·푸시 유실)를 대비한 백스톱.
                if (_saveBackstop) clearTimeout(_saveBackstop);
                _saveBackstop = setTimeout(function () {
                    if (!_savePending) return;
                    _savePending = false;
                    // 성공 경로와 같은 방식 — loadAndFill 이 상태줄을 비우므로 나중에 띄운다.
                    _statusAfterLoad = { msg: '저장 요청은 보냈지만 결과를 못 받았습니다', kind: 'warn' };
                    loadAndFill();
                }, 20000);
            });
        }

        // 캐릭터 프리셋을 편집했으면 preset.json 을 먼저 디스크에 쓰고, 그 다음 config 저장.
        // (preset 저장이 실패해도 config 저장은 진행 — 부분 성공 허용, 상태로 경고.)
        if (charEdit && charEdit.changed && a.settings_save_character) {
            a.settings_save_character(charEdit.name, charEdit.fields).then(function (r) {
                if (!r || !r.ok) {
                    setStatus('캐릭터 프리셋 저장 실패' + ((r && r.error) ? ': ' + r.error : '')
                              + ' — 설정만 저장합니다', 'warn');
                } else {
                    // 디스크 기준값 갱신 → 같은 저장을 또 눌러도 중복 쓰기 안 함.
                    _charBaseline = {
                        name: charEdit.name,
                        displayName: charEdit.fields.displayName,
                        role: charEdit.fields.role,
                        systemPrompt: charEdit.fields.systemPrompt,
                        ttsSystemPrompt: charEdit.fields.ttsSystemPrompt,
                        ttsModel: (charEdit.fields.ttsModel != null) ? charEdit.fields.ttsModel : _charBaseline.ttsModel,
                    };
                }
                return doConfigSave();
            }).catch(function () {
                setStatus('캐릭터 프리셋 저장 오류 — 설정만 저장합니다', 'warn');
                return doConfigSave();
            });
        } else {
            doConfigSave().catch(function () { setStatus('저장 오류', 'err'); });
        }
    }

    /** 방금 펼친 본문을 스크롤 포트 안으로 들인다.
     *
     *  설정 스크롤 영역은 화면보다 짧다(실측 872px 포트에 1343px 내용). 아래쪽 섹션을
     *  펼치면 본문이 접힌 선 아래에서 열려 화면에는 아무 변화가 없다 — 캐럿 회전 말고는
     *  피드백이 없어서 "안 펼쳐졌다"로 읽힌다. 실측: '고급 설정'은 본문 1171px 중 0px 만
     *  보였고 'AI 파일 접근'은 173px 중 71px 이었다.
     *
     *  본문이 포트보다 크면 아무리 스크롤해도 다 못 담으므로, 그때는 헤더를 맨 위로 붙여
     *  본문을 최대한 보여 준다(끝을 맞추면 헤더가 화면 밖으로 밀려난다).
     */
    function revealAcc(head, body) {
        var port = head.closest && head.closest('.settings-scroll');
        if (!port) return;
        var pr = port.getBoundingClientRect();
        var br = body.getBoundingClientRect();
        if (br.top >= pr.top && br.bottom <= pr.bottom) return;   // 이미 다 보인다
        var hr = head.getBoundingClientRect();
        if (hr.height + br.height > pr.height) {
            port.scrollTop += (hr.top - pr.top) - 6;              // 헤더를 위로
        } else {
            port.scrollTop += (br.bottom - pr.bottom) + 10;       // 끝만 살짝 들인다
        }
    }

    // ─── 외부 진입점 ─────────────────────────────────────────────────────────
    function openSettingsTab() {
        ensureTab();
        activate();          // → __onPaneChange 훅이 다시 읽는다
    }

    // 설정 화면에 들어올 때마다(탭 머리·빅픽처 타일·메뉴 어느 길이든) 다시 읽는다 — 탭을 떠나 있는 동안 다른
    // 화면이 config 를 바꿨을 수 있고(캐릭터 활성화·음성 모델 전환), 낡은 사본이 다음 저장에 실려 그 변경을
    // 되돌렸다. 예전엔 탭 머리 클릭에만 붙어 있었다(감사). 저장 안 한 편집이 있으면 폼은 두고 기준만 새로 받는다
    // — 탭 머리를 다시 누르면 방금 고친 것이 말없이 사라지던 것.
    var _formDirty = false;
    function bindPaneHook() {
        var prev = window.__onPaneChange;
        window.__onPaneChange = function (pid) {
            if (prev) { try { prev(pid); } catch (e) { /* noop */ } }
            if (pid !== SETTINGS_PANE) return;
            if (_formDirty) invalidateConfig(); else loadAndFill();
        };
        var pane = $(SETTINGS_PANE);
        if (pane) {
            // 설정 칸(set-*)만 센다 — 같은 화면의 기기 패널 슬라이더·Claude 코드 칸·아바타 파일 선택까지 세면 표시가
            // 굳어, 다른 탭에서 캐릭터를 바꾸고 돌아와도 폼이 옛 캐릭터를 든 채 저장 한 번에 되돌렸다(최종 검수).
            var mark = function (e) {
                var t = e && e.target;
                if (t && t.id && t.id.indexOf('set-') === 0 && t.type !== 'file') _formDirty = true;
            };
            pane.addEventListener('input', mark, true);
            pane.addEventListener('change', mark, true);
        }
    }
    window.openSettingsTab = openSettingsTab;

    // ─── 이벤트 바인딩(패널은 정적이라 DOM 로드 후 한 번) ─────────────────────
    document.addEventListener('DOMContentLoaded', function () {
        bindPaneHook();
        if ($('settings-save-btn')) $('settings-save-btn').addEventListener('click', save);
        if ($('set-character')) $('set-character').addEventListener('change', onCharacterChange);
        if ($('set-prompt')) $('set-prompt').addEventListener('change', refreshPromptPreview);
        if ($('set-agentfs-add')) $('set-agentfs-add').addEventListener('click', addAgentRoot);
        if ($('set-agentweb-clear')) $('set-agentweb-clear').addEventListener('click', clearAgentLogin);
        if ($('set-check-run')) $('set-check-run').addEventListener('click', runServiceCheck);
        if ($('set-brief-now')) $('set-brief-now').addEventListener('click', briefingNow);
        // 길찾기를 켜고 끄면 종속 필드(키·위치)를 즉시 흐리게/되살린다.
        if ($('set-kakao-enabled')) $('set-kakao-enabled').addEventListener('change', applyKakaoGate);
        // 본문을 지우거나 채우면 프롬프트 콤보의 유효/무효가 즉시 바뀐다.
        if ($('set-char-systemprompt')) $('set-char-systemprompt').addEventListener('input', applyPromptGate);
        initAvatar();

        // 아코디언 헤더: 클릭 시 펼침/접힘(aria-expanded + body[hidden] 토글).
        var heads = document.querySelectorAll('.settings-acc-head');
        for (var i = 0; i < heads.length; i++) {
            heads[i].addEventListener('click', function () {
                var open = this.getAttribute('aria-expanded') === 'true';
                this.setAttribute('aria-expanded', open ? 'false' : 'true');
                var body = $(this.dataset.acc);
                if (body) body.hidden = open;
                // 상태 점검은 처음 펼칠 때 한 번 돌린다(바깥을 두드리므로 탭을 열 때마다 하지 않는다).
                if (!open && this.dataset.acc === 'acc-check' && !_checkLoaded) runServiceCheck();
                // 펼칠 때만 화면에 들인다. 접을 때 스크롤을 건드리면 보던 자리가 튄다.
                if (!open && body) revealAcc(this, body);
            });
        }

        // 모델 변경 → 그 모델의 체크포인트·스타일로 콤보 재구성
        if ($('set-tts-model')) {
            $('set-tts-model').addEventListener('change', function () { fillTtsSubOptions({}); });
        }
        // 서버 목록 다시 받기
        if ($('tts-srv-refresh')) $('tts-srv-refresh').addEventListener('click', loadTtsModels);

        initPhoneCard();
    });

    // ═══════════════════════════════════════════════════════════════════════
    // 폰 연결 카드 — 폰 없이 '지금 폰이 닿을 수 있는가'를 본다
    //
    // 게이트웨이의 /v1/preflight 는 훌륭하지만 **게이트웨이가 서빙한다** — 이미 닿을 수
    // 있을 때만 도는 진단이라, 정작 사람을 막는 것들(loopback 바인딩·방화벽·주소 오기)은
    // 못 짚는다. 그 판정은 PC 에서만 할 수 있고, 그래서 여기 있다.
    // ═══════════════════════════════════════════════════════════════════════
    function initPhoneCard() {
        var head = document.querySelector('.settings-acc-head[data-acc="acc-phone"]');
        if (!head) return;
        // 펼칠 때 한 번 조회한다. 설정 탭을 열 때마다 방화벽 조회(PowerShell, 약 1초)를
        // 돌리면 탭을 여는 것 자체가 느려진다.
        head.addEventListener('click', function () {
            if (this.getAttribute('aria-expanded') === 'true') loadPhone();
        });
        if ($('mob-recheck')) $('mob-recheck').addEventListener('click', loadPhone);
        if ($('mob-copy')) $('mob-copy').addEventListener('click', function () {
            var el = $('mob-url');
            if (!el || !el.value) return;
            el.select();
            try { document.execCommand('copy'); } catch (e) { /* noop */ }
            var b = this;
            b.textContent = '복사됨';
            setTimeout(function () { b.textContent = '복사'; }, 1200);
        });
        if ($('mob-qr-show')) $('mob-qr-show').addEventListener('click', showPairQr);
    }

    /** 한 줄짜리 점검 결과. tone: ok | warn | bad */
    function checkRow(tone, label, detail) {
        var d = document.createElement('div');
        d.className = 'mob-check ' + tone;
        // 색만으로 말하지 않는다(P-3) — 기호가 상태를 같이 적는다.
        var mark = document.createElement('span');
        mark.className = 'mob-mark';
        mark.textContent = tone === 'ok' ? '✓' : (tone === 'warn' ? '!' : '✕');
        var body = document.createElement('div');
        var t = document.createElement('div');
        t.className = 'mob-check-t';
        t.textContent = label;
        body.appendChild(t);
        if (detail) {
            var sub = document.createElement('div');
            sub.className = 'mob-check-d';
            sub.textContent = detail;
            body.appendChild(sub);
        }
        d.appendChild(mark);
        d.appendChild(body);
        return d;
    }

    function loadPhone() {
        var box = $('mob-checks');
        if (!box) return;
        box.innerHTML = '';
        box.appendChild(checkRow('warn', '확인 중…', ''));
        whenApiMethodReady('mobile_status', function (a) {
            if (!a) {
                box.innerHTML = '';
                box.appendChild(checkRow('bad', '브리지 없음', 'mobile_status 를 부를 수 없습니다.'));
                return;
            }
            a.mobile_status().then(renderPhone).catch(function (e) {
                box.innerHTML = '';
                box.appendChild(checkRow('bad', '조회 실패', String((e && e.message) || e)));
            });
        });
    }

    function renderPhone(st) {
        var box = $('mob-checks');
        st = st || {};
        box.innerHTML = '';

        if (!st.enabled) {
            box.appendChild(checkRow('bad', '전화 채널이 꺼져 있습니다',
                'config.json 의 mobile.enabled 를 true 로 두어야 입구가 열립니다.'));
        } else if (st.reason) {
            box.appendChild(checkRow('bad', '게이트웨이가 뜨지 않았습니다', st.reason));
        } else if (!st.running) {
            box.appendChild(checkRow('bad', '게이트웨이가 돌고 있지 않습니다', 'MIVIS 를 다시 켜면 뜹니다.'));
        } else {
            box.appendChild(checkRow('ok', '게이트웨이 가동 중', st.bind + ':' + st.port + ' 에서 듣는 중'));
        }

        // ① 바인딩 — 실제로 막았던 첫 번째 원인
        if (st.loopback_only) {
            box.appendChild(checkRow('bad', '이 PC 안에서만 열려 있습니다',
                'bind 가 ' + (st.bind || '127.0.0.1') + ' 라 폰에서는 어떤 주소를 넣어도 닿지 않습니다. '
                + 'config.json 의 mobile.bind 를 "tailscale" 로 두면 알아서 찾습니다.'));
        } else {
            box.appendChild(checkRow('ok', '바깥에서 닿는 주소로 열려 있습니다', st.bind));
        }

        // ② tailnet
        if (st.tailnet_ip) {
            box.appendChild(checkRow('ok', 'Tailscale 연결됨', '이 PC: ' + st.tailnet_ip));
        } else {
            var why = {
                'missing': 'Tailscale 이 설치돼 있지 않거나 경로를 못 찾았습니다.',
                'stopped': 'Tailscale 이 꺼져 있거나 로그인 전입니다.',
                'timeout': 'tailscale status 가 응답하지 않습니다.',
                'no-ip': '이 노드에 tailnet IPv4 가 없습니다.'
            }[st.tailnet_reason] || ('사유: ' + (st.tailnet_reason || '알 수 없음'));
            box.appendChild(checkRow('bad', 'Tailscale 주소를 못 구했습니다', why));
        }

        // ③ 방화벽 — 두 번째 원인. 모르면 모른다고 적는다(확인 못 한 것을 '괜찮음'으로
        //    적으면 진짜 원인을 가린다).
        var fw = st.firewall || {};
        var tone = fw.state === 'allowed' ? 'ok' : (fw.state === 'blocked' ? 'bad' : 'warn');
        var label = fw.state === 'allowed' ? 'Windows 방화벽 통과'
            : (fw.state === 'blocked' ? 'Windows 방화벽이 막고 있습니다'
                : '방화벽 상태를 확인하지 못했습니다');
        box.appendChild(checkRow(tone, label, fw.detail || ''));

        if ($('mob-url')) $('mob-url').value = st.phone_url || '';

        var bad = box.querySelectorAll('.mob-check.bad').length;
        var badge = $('mob-badge');
        if (badge) {
            badge.textContent = bad ? (bad + '건 막힘') : '연결 준비됨';
            badge.className = 'settings-adv' + (bad ? ' err' : '');
        }
        var hint = $('mob-hint');
        if (hint) {
            hint.textContent = bad
                ? '위 ✕ 를 먼저 풀어야 폰이 닿습니다. 폰 화면의 "PC 에 닿지 않음" 은 이 넷을 구분하지 못합니다.'
                : '폰 앱 설정 → 주소·토큰 변경에 아래 주소를 넣거나, QR 로 한 번에 넣으세요.';
        }
    }

    // QR 은 **토큰을 담은 그림**이다. 기본으로 띄우지 않고 누를 때만 만든다 —
    // 설정 탭을 열어 둔 채 화면을 공유하는 일이 있다.
    function showPairQr() {
        var wrap = $('mob-qr');
        if (!wrap) return;
        wrap.innerHTML = '';
        var busy = document.createElement('p');
        busy.className = 'settings-hint';
        busy.textContent = '만드는 중…';
        wrap.appendChild(busy);

        whenApiMethodReady('mobile_pair_qr', function (a) {
            if (!a) { qrError(wrap, '브리지 없음'); return; }
            a.mobile_pair_qr().then(function (r) {
                if (!r || !r.ok) { qrError(wrap, (r && r.error) || 'QR 을 만들지 못했습니다.'); return; }
                wrap.innerHTML = '';
                var img = document.createElement('img');
                img.className = 'mob-qr-img';
                img.alt = '페어링 QR';
                img.src = r.data_url;
                wrap.appendChild(img);
                wrap.appendChild(qrToggle('QR 숨기기', function () { resetQr(wrap); }));
            }).catch(function (e) { qrError(wrap, String((e && e.message) || e)); });
        });
    }

    function qrToggle(label, fn) {
        var b = document.createElement('button');
        b.type = 'button';
        b.className = 'toolbar-btn';
        b.textContent = label;
        b.addEventListener('click', fn);
        return b;
    }

    function resetQr(wrap) {
        wrap.innerHTML = '';
        var again = qrToggle('QR 보이기', showPairQr);
        again.id = 'mob-qr-show';
        wrap.appendChild(again);
    }

    function qrError(wrap, msg) {
        wrap.innerHTML = '';
        var p = document.createElement('p');
        p.className = 'settings-hint err';
        p.textContent = msg;
        wrap.appendChild(p);
        wrap.appendChild(qrToggle('다시 시도', showPairQr));
    }
})();
