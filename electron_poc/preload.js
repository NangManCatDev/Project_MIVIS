// [PoC phase 5] window.pywebview.api 브리지를 둘로 라우팅:
//   · 채팅/음성/제어(on_*)  → Python WebSocket (스트리밍 등)
//   · 파일/콘솔/앱(반환값)   → Electron IPC → Node(main.js)
// Py→JS 푸시는 WS 메시지 {fn,args} → window[fn](...args). (contextIsolation:false)
const { ipcRenderer } = require('electron');

const WS_PORT = 8137;
const WS_METHODS = ['on_ready', 'on_send_message', 'on_voice_toggle', 'on_reset',
  'on_open_bdi_debug', 'on_open_settings', 'on_exit', 'on_toggle_view',
  'set_active_conversation', 'archive_conversation',   // 멀티세션 fire-and-forget
  'on_second_event',    // IPC-03 세컨드 스크린 기기 이벤트 → 메인 대화 컨텍스트
  'usage_note',         // FR-PNL-08/09 사용 기록 관측(던지고 잊음)
  'boot_retry'];        // 로딩 화면 '다시 시도' — 해당 단계만 재실행
// 반환값이 필요한 Py 호출(JS→Py 요청-응답). fire-and-forget 인 WS_METHODS 와 달리
// reqId 를 붙여 보내고 Py 의 {__resp,reqId,result} 응답으로 Promise 를 resolve 한다.
// (settings_* 는 config/캐릭터/프롬프트를 Py 에서 읽어와야 하므로 Node IPC 로는 처리 불가.)
const WS_RETURN_METHODS = ['settings_get_config', 'settings_save', 'settings_save_character',
  'settings_list_characters', 'settings_list_prompts', 'settings_get_prompt',
  'pick_folder',   // 설정창 'AI 파일 접근' — OS 폴더 선택창(경로 문자열만 반환)
  'tts_models', 'tts_set_model',
  'char_create_validate', 'char_import_images', 'char_import_ref_audio',
  'char_create_save', 'char_activate',
  'char_load_examples', 'char_save_examples',
  'bdi_get_state', 'bdi_get_last_trace', 'bdi_save_beliefs',
  // Health 앱 — Python 쪽에 def 만 써 두면 Electron 경로에선 안 보인다.
  'health_day', 'health_add', 'health_update', 'health_delete',
  'health_range', 'health_estimate', 'health_set_goals',
  'health_import_start', 'health_import_status', 'health_import_cancel',
  'health_watch',
  'mobile_status', 'mobile_pair_qr',   // 설정 탭 '폰 연결' — 자가진단 + 페어링 QR
  'service_check',                     // 설정 탭 '상태 점검' — 바깥 서비스가 지금 되는가
  'briefing_now',                      // 설정 탭 '아침 브리핑 — 지금 들어 보기'
  'schedule_list',                     // 빅픽처 홈 '예약된 일' 선반(읽기만)
  'claude_auth',                       // 설정 → LLM → Claude 계정(상태·로그인·코드·취소·로그아웃)
  // PDF 학습 도구 — 파일 탐색기에서 PDF 를 열면 뷰어 옆 칼럼에 붙는 Q&A·퀴즈·번역·OCR.
  // ocr 은 즉시 반환하고 진행/결말은 pdfStudyOcr 푸시로 온다.
  'pdf_study_open', 'pdf_study_page', 'pdf_study_ask',
  'pdf_study_quiz', 'pdf_study_translate', 'pdf_study_ocr',
  'bdi_cancel_run',   // 진행 중 백그라운드 작업 중단(§13.2)
  'user_avatar',
  'create_conversation', 'list_conversations',
  'reopen_conversation', 'delete_conversation', 'rename_conversation',
  'call_audio', 'call_hangup',   // 통화 탭 — 원본 음성 되짚기 / PC 에서 끊기
  'approval_reply',   // 작업 모드 — 쓰기 도구 승인 카드의 승인/거부
  'peek_conversation',   // 기록 오버레이 전문 미리보기(읽기 전용)
  // 세컨드 스크린 장치 어댑터 seam — Py 에 어댑터가 없으면 {ok:false} 를 돌려주고
  // 세컨드 렌더러가 데모 기기로 폴백한다.
  'second_device_list', 'second_device_command',
  'second_device_pair_scan', 'second_device_pair_add',   // FR-DEV-05 페어링
  'usage_list', 'usage_clear',
  'calendar_today', 'memory_graph', 'weather',
  'route_geometry',   // 말풍선 안 경로 지도 — [[ROUTE:id]] 가 좌표를 이걸로 받아 간다
  'set_home_location', 'remember_route',   // 경로 카드 액션
  'google_status', 'google_connect', 'google_signout',
  'tasks_list', 'tasks_set_done', 'tasks_add'];                          // FR-PNL-08/09 사용 기록
const IPC_METHODS = ['list_displays', 'fs_list', 'fs_read', 'fs_save',
  // 파일 관리(fs_ops.js) — 사람이 파일 탭·파일 패널에서 누르는 것. 지우기는 휴지통으로만.
  'fs_rename', 'fs_mkdir', 'fs_new_file', 'fs_copy', 'fs_move', 'fs_trash', 'fs_places',
  // 기기 조작(device_control.js) — 배터리·밝기·음량·Wi-Fi·블루투스·전원. 전원은 confirm:true 만.
  'device_status', 'device_command',
  'term_init', 'term_run', 'term_complete', 'open_app', 'open_url_external', 'sys_stats',
  'vscode_web',       // 빠른 도구 VS Code — code serve-web 을 띄우고 탭에서 열 주소를 돌려준다
  'agent_login_clear', // AI 브라우저(persist:mivis-agent) 로그인·쿠키 지우기
  'os_notify',        // FR-NTF-06 창 비활성 시 OS 알림
  'boot_log_dir',    // 부팅 로그 저장 폴더(%APPDATA%/MIVIS/logs) — 만들고 경로를 돌려준다
  'pick_path'];      // 건강 데이터 가져오기 — OS 파일/폴더 선택창(경로 문자열만 반환)

// ── Python WebSocket ──
var ws = null, wsReady = false, sendQueue = [];
// JS→Py 요청-응답: reqId → {resolve, reject, timer}. Py 가 {__resp,reqId,result} 로 답한다.
var jsReqSeq = 0, jsPending = {};
var JS_REQ_TIMEOUT = 15000;
// 사람이 다이얼로그를 붙잡고 있는 호출은 15초로 못 끊는다 — pick_folder 는 백엔드에서
// 최대 5분을 기다린다(webview_gui). 짧게 끊으면 Promise 만 먼저 죽고 사용자가 고른 경로는
// 버려진다. 메서드별 예외를 둔다.
var JS_REQ_TIMEOUT_LONG = 300000;
// 메서드별 타임아웃(ms). 없으면 JS_REQ_TIMEOUT.
//   pick_folder      — 사람이 다이얼로그를 붙잡고 있는다
//   pdf_study_ask/quiz — 첫 호출에서 벡터스토어(임베딩)까지 만들 수 있어 가장 길다
//   pdf_study_translate — 페이지 문장 전체를 한 번에 번역한다
var METHOD_TIMEOUT = {
  pick_folder: JS_REQ_TIMEOUT_LONG,
  pdf_study_ask: 180000,
  pdf_study_quiz: 180000,
  pdf_study_translate: 120000,
  service_check: 60000,          // 항목마다 바깥을 두드린다(Claude 세션 열기 포함) — 최대 ~25초
  briefing_now: 120000,          // 날씨·일정·할 일을 모으고 말투를 입힌다(AI 1회)
  claude_auth: 150000,           // 코드를 넣고 토큰 교환까지 최대 90초 + 상태 확인(claude_auth.py)
  // 백엔드가 음성 서버의 모델 로드를 최대 120초 기다린다(app._tts_set_model). 15초로 끊으면 실제로는
  // 바뀌었는데 화면엔 '전환 실패'가 뜨고, 다음 저장 때 같은 전환을 또 요청했다(감사).
  tts_set_model: 130000,
  char_activate: 130000,         // 캐릭터 적용이 위 모델 전환을 같이 기다린다
  health_estimate: 90000,        // AI 로 음식·운동을 추정한다(LLM 1회)
};
function connectWS() {
  try {
    // 토큰은 메인 프로세스가 이 실행에서 만들어 env 로 물려준다(main.js WS_TOKEN).
    var _tok = '';
    try { _tok = (process.env.MIVIS_WS_TOKEN || '').trim(); } catch (e) { _tok = ''; }
    ws = new WebSocket('ws://127.0.0.1:' + WS_PORT + '/ws' +
                       (_tok ? ('?token=' + encodeURIComponent(_tok)) : ''));
    ws.onopen = function () {
      wsReady = true;
      sendQueue.forEach(function (m) { ws.send(m); });
      sendQueue = [];
    };
    ws.onmessage = function (ev) {
      try {
        var d = JSON.parse(ev.data);
        if (!d) return;
        // Py→JS: JS 가 보낸 요청(settings_* 등)에 대한 응답 → 해당 Promise resolve
        if (d.method === '__resp' && d.reqId != null) {
          var slot = jsPending[d.reqId];
          if (slot) {
            delete jsPending[d.reqId];
            if (slot.timer) clearTimeout(slot.timer);
            if (d.error) slot.reject(new Error(String(d.error)));
            else slot.resolve(d.result === undefined ? null : d.result);
          }
          return;
        }
        if (!d.fn) return;
        // 창 제어 신호는 메인 프로세스로
        if (d.fn === 'mivisExit') { ipcRenderer.send('mivis-exit'); return; }
        if (d.fn === 'mivisHide') { ipcRenderer.send('mivis-hide'); return; }
        if (d.fn === 'mivisShow') { ipcRenderer.send('mivis-show'); return; }
        if (d.fn === 'secondShow') { ipcRenderer.send('second:show'); return; }
        // 세컨드 스크린으로 캐릭터 상태를 중계 (IPC-02). 원래 dispatch 는 그대로 이어진다.
        relaySecond(d.fn, d.args || []);
        // 요청-응답: Py 가 반환값을 기다림(reqId). window[fn] 결과(Promise 가능)를 돌려준다.
        if (d.reqId != null) {
          var reply = function (result, error) {
            try {
              ws.send(JSON.stringify({ method: '__resp', reqId: d.reqId,
                result: (result === undefined ? null : result), error: error || null }));
            } catch (e) { /* noop */ }
          };
          if (typeof window[d.fn] !== 'function') { reply(null, 'no such fn: ' + d.fn); return; }
          try {
            Promise.resolve(window[d.fn].apply(window, d.args || []))
              .then(function (r) { reply(r); }, function (e) { reply(null, String(e)); });
          } catch (e) { reply(null, String(e)); }
          return;
        }
        // 그 외는 렌더러 함수 호출 (addMivisMessage 등)
        if (typeof window[d.fn] === 'function') window[d.fn].apply(window, d.args || []);
      } catch (e) { /* noop */ }
    };
    ws.onclose = function () { wsReady = false; setTimeout(connectWS, 1000); };  // 백엔드 기동 대기 재시도
    ws.onerror = function () { try { ws.close(); } catch (e) {} };
  } catch (e) {
    setTimeout(connectWS, 1000);
  }
}
function wsSend(method, args) {
  var m = JSON.stringify({ method: method, args: args });
  if (wsReady && ws) ws.send(m); else sendQueue.push(m);
}

// 반환값이 필요한 Py 호출. reqId 로 응답을 매칭하고 Promise 로 돌려준다.
function wsRequest(method, args) {
  return new Promise(function (resolve, reject) {
    var reqId = ++jsReqSeq;
    var timer = setTimeout(function () {
      if (jsPending[reqId]) {
        delete jsPending[reqId];
        reject(new Error(method + ' 응답 시간 초과'));
      }
    }, METHOD_TIMEOUT[method] || JS_REQ_TIMEOUT);
    jsPending[reqId] = { resolve: resolve, reject: reject, timer: timer };
    var m = JSON.stringify({ method: method, args: args, reqId: reqId });
    if (wsReady && ws) ws.send(m); else sendQueue.push(m);
  });
}

// ════════════════════════════════════════════════════════════════════════════
// 세컨드 스크린 중계 (MIVIS_세컨드스크린_요구사항설계서.md §5)
//
// ws_gui.py 는 WS 연결을 하나만 보관한다(self._conn). 세컨드 창이 자기 WS 를 열면
// 메인 창이 Py→JS 푸시를 잃는다. 그래서 세컨드가 필요한 Py 통신은 전부 이 창을 경유한다.
//   Py → 세컨드 : 여기서 ipcRenderer.send('second:char', …) → main.js → 세컨드 창
//   세컨드 → Py : main.js 가 'second:py-request' 를 보내고 여기서 WS 로 대신 호출
// ════════════════════════════════════════════════════════════════════════════

var sendAt = 0;          // 마지막 사용자 전송 시각 — 응답 지연 측정용 (IPC-04)
var latencyMs = null;

function toSecond(msg) {
  try { ipcRenderer.send('second:char', msg); } catch (e) { /* noop */ }
}

function relaySecond(fn, args) {
  switch (fn) {
    case 'setThinking':
      toSecond({ type: 'state', state: args[0] ? 'thinking' : 'idle' });
      break;
    case 'setListening':
      toSecond({ type: 'state', state: args[0] ? 'listening' : 'idle' });
      break;
    case 'startMivisStreaming':
      toSecond({ type: 'state', state: 'thinking' });
      break;
    case 'appendToStreaming':
      if (sendAt) { latencyMs = Date.now() - sendAt; sendAt = 0; }
      break;
    case 'finishStreaming':
      toSecond({ type: 'state', state: 'idle' });
      break;
    case 'addMivisMessage':
    case 'addMivisMessageInstant': {
      if (sendAt) { latencyMs = Date.now() - sendAt; sendAt = 0; }
      // 답변에 실려 오는 [emotion:xxx] 로 세컨드 슬롯 표정도 같이 바꾼다(자막에선 제거).
      var raw = String(args[0] == null ? '' : args[0]);
      var emo = null;
      var clean = raw.replace(/\[emotion:\s*([a-zA-Z]+)\s*\]/g, function (m, e) { emo = e.toLowerCase(); return ''; });
      toSecond({ type: 'say', text: clean.trim().slice(0, 200), emotion: emo });
      break;
    }
    case 'setCharacter':
      if (args[0]) {
        toSecond({
          type: 'meta',
          name: args[0].displayName || args[0].name,
          imageBase: args[0].charDir || args[0].imageBase
            || (args[0].name ? 'characters/' + args[0].name : null),
          emotions: args[0].emotions || null,
          emotion: args[0]['default'] || null,
        });
      }
      break;
    // app.py _push_visualize() 가 보내는 이벤트 — 구 visualize_screen 큐를 대체한다.
    case 'secondEvent': {
      var kind = args[0], data = args[1] || {};
      if (kind === 'llm_streaming') {
        toSecond({ type: 'state', state: data.phase === 'start' ? 'thinking' : 'idle' });
      } else if (kind === 'tts_playback') {
        if (data.phase === 'start') {
          toSecond({ type: 'say', text: String(data.text || '').slice(0, 200), state: 'speaking' });
        } else {
          toSecond({ type: 'state', state: 'idle' });
        }
      } else if (kind === 'device') {
        toSecond({ type: 'device', device: data });
      } else if (kind === 'frame') {
        // 카메라 미리보기 프레임 — {deviceId, jpeg(base64)} 또는 {deviceId, dataUrl}
        toSecond({ type: 'frame', frame: data });
      } else if (kind === 'log') {
        toSecond({ type: 'log', level: data.level, message: data.message,
                   deviceId: data.deviceId, deviceName: data.deviceName });
      }
      break;
    }
  }
}

// 세컨드 → Py 요청 대행 (main.js 가 중계)
ipcRenderer.on('second:py-request', function (e, req) {
  if (!req || req.id == null) return;
  var done = function (result, error) {
    try { ipcRenderer.send('second:py-response', { id: req.id, result: result, error: error || null }); }
    catch (e2) { /* noop */ }
  };
  if (WS_RETURN_METHODS.indexOf(req.method) === -1) { done(null, 'not allowed: ' + req.method); return; }
  wsRequest(req.method, req.args || []).then(function (r) { done(r); },
                                            function (err) { done(null, String(err)); });
});

// IPC-03 세컨드에서 발생한 기기 이벤트 → Python(대화 컨텍스트)
ipcRenderer.on('second:device-event', function (e, payload) {
  wsSend('on_second_event', [payload || {}]);
});

// 창 활성 여부 — OS 알림 게이트(FR-NTF-06)가 쓴다. document.hasFocus() 는 <webview> 안에
// 포커스가 있을 때 false 를 돌려주므로 창 자체의 상태를 메인에서 받아 둔다.
window.__mivisWinFocused = true;
ipcRenderer.on('win:focus', function (e, focused) {
  window.__mivisWinFocused = !!focused;
});

// 창 이탈이 차단된 링크 → AI 브라우저 탭에서 연다.
// main.js 의 will-navigate 가드는 '막기'까지만 한다. 막기만 하면 사용자에게는
// **링크를 눌렀는데 아무 일도 안 일어나는** 것으로 보이므로, 갈 곳을 여기서 준다.
// (대화 버블은 chat_links.js 가 먼저 잡으므로 여기까지 오는 것은 그 밖의 경로다.)
ipcRenderer.on('mivis-open-external', function (e, url) {
  // 프로세스 경계를 넘어온 문자열이다. 상류(main.js)의 거부 목록에 기대지 않고
  // 여기서도 http(s) 만 통과시킨다 — 로더로 가는 마지막 관문이다.
  if (!/^https?:\/\//i.test(String(url || ''))) return;
  try {
    if (typeof window.openAgentWebPage === 'function') {
      window.openAgentWebPage(url, { user: true });   // 에이전트 작업창을 뺏지 않는다
    }
  } catch (e2) { /* noop */ }
});

// 설정 열기 요청(세컨드 상단바) → 메인 UI 의 설정 탭.
// handleSettings() 가 탭 생성까지 하는 정식 진입점이다(index.html 헤더 버튼과 동일 경로).
ipcRenderer.on('second:open-settings', function () {
  try {
    if (typeof window.handleSettings === 'function') window.handleSettings();
    else if (typeof window.activatePane === 'function') window.activatePane('pane-settings');
  } catch (e2) { /* noop */ }
});

// IPC-04 활성 세션 수 · 응답 지연 · 연동 하트비트(FR-TOP-06)
setInterval(function () {
  var sessions = null;
  try { sessions = document.querySelectorAll('#shell-tabs .shell-tab').length || null; } catch (e) { /* noop */ }
  toSecond({ type: 'meta', sessions: sessions, latencyMs: latencyMs });
}, 3000);

// ── api 구성 ──
var api = {};
WS_METHODS.forEach(function (m) {
  api[m] = function () {
    // 응답 지연 측정 시작점 (IPC-04) — 첫 스트리밍 청크가 오면 relaySecond 가 끊는다.
    if (m === 'on_send_message') sendAt = Date.now();
    wsSend(m, Array.prototype.slice.call(arguments));
    return Promise.resolve();
  };
});
WS_RETURN_METHODS.forEach(function (m) {
  api[m] = function () { return wsRequest(m, Array.prototype.slice.call(arguments)); };
});
IPC_METHODS.forEach(function (m) {
  api[m] = function () { return ipcRenderer.invoke('api:' + m, ...arguments); };
});
window.pywebview = { api: api };

// 부팅 단계 — Electron 메인이 자기가 관측한 것(모니터 구성)을 보낸다.
// 백엔드가 보내는 단계는 WS 로 {fn:'bootStep'} 이 와서 위 onmessage 가 window.bootStep 을
// 부르므로 여기서 다룰 필요가 없다. (MIVIS_로딩화면_요구사항설계서_v2.md §4)
ipcRenderer.on('boot:step', function (e, step) {
  try { if (window.bootStep) window.bootStep(step); } catch (e2) { /* noop */ }
});
ipcRenderer.on('boot:log', function (e, rec) {
  try { if (window.bootLog) window.bootLog(rec); } catch (e2) { /* noop */ }
});

// 메인 인트로가 끝나는 순간 세컨드에게 알린다 — 두 화면의 인트로가 같이 끝나야 한다.
// (세컨드는 연결만 하므로 2.6초면 준비되는데, 메인은 7~18초다.)
document.addEventListener('mivis:boot-entering', function () {
  try { ipcRenderer.send('second:main-ready'); } catch (e) { /* noop */ }
});

window.addEventListener('DOMContentLoaded', function () {
  connectWS();
  // ⚠ 여기에 로딩 화면을 닫는 타이머를 두지 말 것.
  //   예전엔 1800ms 고정으로 닫았는데, 실측상 서비스 초기화는 그로부터 약 8.6초 뒤에
  //   끝난다 — 준비되지 않은 화면을 8.6초 동안 보여 주고 있었다.
  //   이제 boot_screen.js 가 window.bootDone() 을 받아야만 닫는다.
});
