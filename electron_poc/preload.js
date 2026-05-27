// [PoC step-2] window.pywebview.api 를 IPC 로 그대로 제공 → 기존 프론트(chat/fs/terminal/
// apps)가 호출부 수정 없이 동작. (contextIsolation:false 라 page window 에 직접 주입)
const { ipcRenderer } = require('electron');

const METHODS = [
  'on_ready', 'get_map_client_id', 'on_send_message', 'on_voice_toggle', 'on_reset',
  'on_open_bdi_debug', 'on_open_settings', 'on_exit', 'on_toggle_view',
  'fs_list', 'fs_read', 'fs_save', 'term_init', 'term_run', 'open_app', 'open_url_external',
];

const api = {};
METHODS.forEach((m) => { api[m] = (...args) => ipcRenderer.invoke('api:' + m, ...args); });
window.pywebview = { api: api };

// 로딩 오버레이는 실제 앱에선 백엔드 코디네이터가 닫는다. PoC 에선 잠시 후 직접 닫음.
window.addEventListener('DOMContentLoaded', () => {
  setTimeout(() => { try { if (window.hideLoadingScreen) window.hideLoadingScreen(); } catch (e) {} }, 1800);
});
