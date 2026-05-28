// [PoC phase 5] window.pywebview.api 브리지를 둘로 라우팅:
//   · 채팅/음성/제어(on_*)  → Python WebSocket (스트리밍 등)
//   · 파일/콘솔/앱(반환값)   → Electron IPC → Node(main.js)
// Py→JS 푸시는 WS 메시지 {fn,args} → window[fn](...args). (contextIsolation:false)
const { ipcRenderer } = require('electron');

const WS_PORT = 8137;
const WS_METHODS = ['on_ready', 'on_send_message', 'on_voice_toggle', 'on_reset',
  'on_open_bdi_debug', 'on_open_settings', 'on_exit', 'on_toggle_view'];
const IPC_METHODS = ['get_map_client_id', 'fs_list', 'fs_read', 'fs_save',
  'term_init', 'term_run', 'term_complete', 'open_app', 'open_url_external', 'sys_stats'];

// ── Python WebSocket ──
var ws = null, wsReady = false, sendQueue = [];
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
        if (!d || !d.fn) return;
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

// ── api 구성 ──
var api = {};
WS_METHODS.forEach(function (m) {
  api[m] = function () { wsSend(m, Array.prototype.slice.call(arguments)); return Promise.resolve(); };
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
