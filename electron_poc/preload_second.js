// 세컨드 스크린 preload — main/static/second.html 전용.
//
// 메인 창 preload(preload.js)와 달리 contextIsolation:true 로 돌고, 화이트리스트된
// 함수만 contextBridge 로 노출한다(NFR-SEC-01/02).
//
// ⚠ 세컨드 창은 Python WebSocket 에 직접 연결하지 않는다.
//   main/gui/ws_gui.py 는 연결을 하나만 보관한다(self._conn = websocket). 두 번째 창이
//   붙으면 메인 창이 Py→JS 푸시를 못 받는다. 그래서 Py 가 필요한 호출은 전부
//   Electron 메인 프로세스를 거쳐 **메인 창의 WS 를 빌려 쓴다**:
//     second(renderer) → ipc → main.js → mainWin(renderer) → WS → Python
const { contextBridge, ipcRenderer } = require('electron');

function sub(channel) {
    return function (cb) {
        if (typeof cb !== 'function') return;
        ipcRenderer.on(channel, function (_e, payload) { cb(payload); });
    };
}

contextBridge.exposeInMainWorld('mivisSecond', {
    // ── 수신 (IPC-01 지표 브로드캐스트 / IPC-02·04 캐릭터·세션) ──
    onStats: sub('second:stats'),
    onChar: sub('second:char'),
    onDeviceUpdate: sub('second:device'),
    // 메인 인트로가 끝났다 — 두 화면의 인트로를 같이 끝내기 위해 세컨드가 이걸 기다린다.
    onMainReady: sub('second:main-ready'),
    // 메인 창이 살아 있는가(Python 을 거치지 않는 순수 Electron 질의).
    mainAlive: function () { return ipcRenderer.invoke('second:main-alive'); },

    // ── 기기 어댑터 seam (§3.1~3.3) — 백엔드에 어댑터가 없으면 {ok:false} ──
    deviceList: function () {
        return ipcRenderer.invoke('second:py', 'second_device_list', []);
    },
    deviceCommand: function (id, action, payload) {
        return ipcRenderer.invoke('second:py', 'second_device_command', [String(id), String(action), payload || {}]);
    },
    // FR-DEV-05 페어링
    pairScan: function () {
        return ipcRenderer.invoke('second:py', 'second_device_pair_scan', []);
    },
    pairAdd: function (foundId) {
        return ipcRenderer.invoke('second:py', 'second_device_pair_add', [String(foundId)]);
    },

    // ── IPC-03 세컨드 → 메인 대화 컨텍스트 ──
    reportEvent: function (payload) { ipcRenderer.send('second:event', payload); },

    // ── 창 제어 (§3.7) ──
    setPivot: function (on) { ipcRenderer.send('second:pivot', !!on); },
    backToMain: function () { ipcRenderer.send('second:back-to-main'); },
    openSettings: function () { ipcRenderer.send('second:open-settings'); },
    exit: function () { ipcRenderer.send('mivis-exit'); },

    // ── IPC-05 창 상태 영속 ──
    getState: function () { return ipcRenderer.invoke('second:get-state'); },
    saveState: function (patch) { ipcRenderer.send('second:save-state', patch || {}); },

    // 임계값 등 config.json 의 ui.second 섹션
    config: function () { return ipcRenderer.invoke('second:config'); }
});
