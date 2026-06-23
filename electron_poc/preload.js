// [PoC phase 5] window.pywebview.api 브리지를 둘로 라우팅:
//   · 채팅/음성/제어(on_*)  → Python WebSocket (스트리밍 등)
//   · 파일/콘솔/앱(반환값)   → Electron IPC → Node(main.js)
// Py→JS 푸시는 WS 메시지 {fn,args} → window[fn](...args). (contextIsolation:false)
const { ipcRenderer } = require('electron');

const WS_PORT = 8137;
const WS_METHODS = ['on_ready', 'on_send_message', 'on_voice_toggle', 'on_reset',
  'on_open_bdi_debug', 'on_open_settings', 'on_exit', 'on_toggle_view',
  'set_active_conversation', 'archive_conversation'];   // 멀티세션 fire-and-forget
// 반환값이 필요한 Py 호출(JS→Py 요청-응답). fire-and-forget 인 WS_METHODS 와 달리
// reqId 를 붙여 보내고 Py 의 {__resp,reqId,result} 응답으로 Promise 를 resolve 한다.
// (settings_* 는 config/캐릭터/프롬프트를 Py 에서 읽어와야 하므로 Node IPC 로는 처리 불가.)
const WS_RETURN_METHODS = ['settings_get_config', 'settings_save', 'settings_save_character',
  'settings_list_characters', 'settings_list_prompts', 'settings_get_prompt',
  'settings_list_tts_models', 'settings_list_tts_files',
  'pick_folder',   // 설정창 'AI 파일 접근' — OS 폴더 선택창(경로 문자열만 반환)
  'tts_train_validate_dataset', 'tts_train_check_env', 'tts_train_defaults',
  'tts_train_start', 'tts_train_stop', 'tts_train_status', 'tts_train_apply',
  'tts_install_status', 'tts_set_pack',
  'char_create_validate', 'char_import_images', 'char_import_ref_audio',
  'char_create_save', 'char_activate',
  'char_load_examples', 'char_save_examples',
  'bdi_get_state', 'bdi_get_last_trace', 'bdi_save_beliefs',
  'create_conversation', 'list_conversations',
  'reopen_conversation', 'delete_conversation', 'rename_conversation'];
const IPC_METHODS = ['get_map_client_id', 'fs_list', 'fs_read', 'fs_save',
  'term_init', 'term_run', 'term_complete', 'open_app', 'open_url_external', 'sys_stats'];

// ── Python WebSocket ──
var ws = null, wsReady = false, sendQueue = [];
// JS→Py 요청-응답: reqId → {resolve, reject, timer}. Py 가 {__resp,reqId,result} 로 답한다.
var jsReqSeq = 0, jsPending = {};
var JS_REQ_TIMEOUT = 15000;
function connectWS() {
  try {
    ws = new WebSocket('ws://127.0.0.1:' + WS_PORT + '/ws');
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
        if (d.fn === 'jarvisExit') { ipcRenderer.send('jarvis-exit'); return; }
        if (d.fn === 'jarvisHide') { ipcRenderer.send('jarvis-hide'); return; }
        if (d.fn === 'jarvisShow') { ipcRenderer.send('jarvis-show'); return; }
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
        // 그 외는 렌더러 함수 호출 (addJarvisMessage 등)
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
    }, JS_REQ_TIMEOUT);
    jsPending[reqId] = { resolve: resolve, reject: reject, timer: timer };
    var m = JSON.stringify({ method: method, args: args, reqId: reqId });
    if (wsReady && ws) ws.send(m); else sendQueue.push(m);
  });
}

// ── api 구성 ──
var api = {};
WS_METHODS.forEach(function (m) {
  api[m] = function () { wsSend(m, Array.prototype.slice.call(arguments)); return Promise.resolve(); };
});
WS_RETURN_METHODS.forEach(function (m) {
  api[m] = function () { return wsRequest(m, Array.prototype.slice.call(arguments)); };
});
IPC_METHODS.forEach(function (m) {
  api[m] = function () { return ipcRenderer.invoke('api:' + m, ...arguments); };
});
window.pywebview = { api: api };

window.addEventListener('DOMContentLoaded', function () {
  connectWS();
  // 로딩 오버레이 닫기 (실제 앱에선 백엔드 코디네이터가 처리)
  setTimeout(function () { try { if (window.hideLoadingScreen) window.hideLoadingScreen(); } catch (e) {} }, 1800);
});
