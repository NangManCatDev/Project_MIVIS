/**
 * JARVIS Chat UI - Frontend Logic
 * - KakaoTalk style bubble messages
 * - HTML/Markdown rendering
 * - Streaming support
 * - Naver Maps / Leaflet map embed
 */

'use strict';

// ─── 상태 ───────────────────────────────────────────────────────────────────
const state = {
    isListening: false,
    isThinking: false,
    streamingId: null,
    streamingBuffer: '',
    streamingBubble: null,
    naverMapsReady: false,
    naverClientId: '',
    mapCounter: 0,
    pendingMaps: {},   // mapId → {lat, lng, zoom, title}
};

// MAP 마커 패턴: [[MAP:lat,lng,zoom,title]]
const MAP_PATTERN = /\[\[MAP:([-\d.]+),([-\d.]+),(\d+),([^\]]*)\]\]/g;

// ─── 초기화 ─────────────────────────────────────────────────────────────────
document.addEventListener('DOMContentLoaded', function () {
    // pywebview가 준비될 때까지 대기
    waitForPywebview(function () {
        // 준비 신호를 가장 먼저 보낸다 — 지도 client_id 조회/로딩 실패가
        // on_ready 를 가로막아 로딩 화면이 무한히 남는 것을 방지.
        try {
            window.pywebview.api.on_ready();
        } catch (e) { /* noop */ }

        // 네이버 지도 client_id 조회 및 로딩 (실패해도 on_ready 에는 영향 없음)
        try {
            window.pywebview.api.get_map_client_id().then(function (clientId) {
                state.naverClientId = clientId || '';
                if (state.naverClientId) {
                    loadNaverMaps(state.naverClientId);
                }
            }).catch(function () { /* noop */ });
        } catch (e) { /* noop */ }
    });
});

function waitForPywebview(callback) {
    if (window.pywebview && window.pywebview.api) {
        callback();
    } else {
        setTimeout(function () { waitForPywebview(callback); }, 50);
    }
}

// ─── Naver Maps 로딩 ────────────────────────────────────────────────────────
function loadNaverMaps(clientId) {
    var script = document.createElement('script');
    script.type = 'text/javascript';
    script.src = 'https://openapi.map.naver.com/openapi/v3/maps.js?ncpClientId=' + clientId + '&submodules=geocoder';
    script.onload = function () {
        state.naverMapsReady = true;
        // 대기 중인 지도 초기화
        Object.keys(state.pendingMaps).forEach(function (mapId) {
            initNaverMap(mapId, state.pendingMaps[mapId]);
        });
        state.pendingMaps = {};
    };
    script.onerror = function () {
        // Naver Maps 로드 실패 시 Leaflet으로 전환
        state.naverClientId = '';
        Object.keys(state.pendingMaps).forEach(function (mapId) {
            initLeafletMap(mapId, state.pendingMaps[mapId]);
        });
        state.pendingMaps = {};
    };
    document.head.appendChild(script);
}

// ─── LaTeX 수식 렌더 (KaTeX) ────────────────────────────────────────────────
// 마크다운 전에 수식 구간(\[..\], $$..$$, \(..\), $..$)을 KaTeX HTML 로 렌더해 두고
// 자리표시자로 치환한다. marked 가 \( \[ 의 백슬래시를 먹어 구분자가 깨지는 것도 함께 회피.
// (자리표시자는 영숫자라 marked/DOMPurify 가 건드리지 않음 → 정화 후 원래 HTML 로 복원.)
function _renderMath(tex, displayMode) {
    if (typeof katex === 'undefined') return null;
    try {
        return katex.renderToString(tex.trim(), {
            displayMode: displayMode, throwOnError: false, output: 'html'
        });
    } catch (e) { return null; }
}

function protectMath(text, store) {
    if (typeof katex === 'undefined' || !text) return text;
    function put(html) {
        var key = 'ZZKTX' + store.length + 'ZZ';
        store.push({ key: key, html: html });
        return key;
    }
    function repl(re, display) {
        text = text.replace(re, function (m, tex) {
            var h = _renderMath(tex, display);
            return h ? put(h) : m;          // 렌더 실패 시 원문 유지
        });
    }
    repl(/\\\[([\s\S]+?)\\\]/g, true);      // \[ ... \]  (블록)
    repl(/\$\$([\s\S]+?)\$\$/g, true);       // $$ ... $$  (블록)
    repl(/\\\(([\s\S]+?)\\\)/g, false);      // \( ... \)  (인라인)
    // $ ... $ (인라인) — 통화/오탐 방지: 공백으로 시작·끝 금지, 줄바꿈 불가
    repl(/\$(?!\s)([^\$\n]+?)(?<!\s)\$/g, false);
    return text;
}

// ─── 메시지 포맷 ────────────────────────────────────────────────────────────
function formatMessage(text) {
    if (!text) return '';

    // 수식 보호(마크다운 전) — KaTeX 렌더 결과를 자리표시자로 치환
    var mathStore = [];
    text = protectMath(text, mathStore);

    // [[MAP:...]] 패턴을 지도 placeholder로 교체
    var mapPlaceholders = {};
    var processed = text.replace(MAP_PATTERN, function (match, lat, lng, zoom, title) {
        var mapId = 'map_' + (++state.mapCounter);
        mapPlaceholders[mapId] = {
            lat: parseFloat(lat),
            lng: parseFloat(lng),
            zoom: parseInt(zoom, 10),
            title: title.trim()
        };
        return '<MAP_PLACEHOLDER id="' + mapId + '">';
    });

    // Markdown → HTML
    var html;
    try {
        html = marked.parse(processed);
    } catch (e) {
        html = processed.replace(/\n/g, '<br>');
    }

    // XSS 방지 (MAP_PLACEHOLDER 태그 보존)
    var safe = DOMPurify.sanitize(html, {
        ADD_TAGS: ['MAP_PLACEHOLDER'],
        ADD_ATTR: ['id']
    });

    // MAP_PLACEHOLDER를 실제 지도 div로 변환
    Object.keys(mapPlaceholders).forEach(function (mapId) {
        var info = mapPlaceholders[mapId];
        var mapHtml =
            '<div class="map-title">📍 ' + escapeHtml(info.title) + '</div>' +
            '<div class="map-embed" id="' + mapId + '" ' +
            'data-lat="' + info.lat + '" ' +
            'data-lng="' + info.lng + '" ' +
            'data-zoom="' + info.zoom + '" ' +
            'data-title="' + escapeHtml(info.title) + '">' +
            '<div class="map-loading">지도를 불러오는 중...</div>' +
            '</div>';
        safe = safe.replace('<MAP_PLACEHOLDER id="' + mapId + '">', mapHtml);
    });

    // 수식 자리표시자를 KaTeX HTML 로 복원 (정화 후 — KaTeX 출력은 신뢰)
    mathStore.forEach(function (m) {
        safe = safe.split(m.key).join(m.html);
    });

    return safe;
}

function escapeHtml(text) {
    return String(text)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;');
}

// ─── 지도 초기화 ────────────────────────────────────────────────────────────
function initMapsInElement(el) {
    var mapDivs = el.querySelectorAll('.map-embed');
    mapDivs.forEach(function (div) {
        var mapId = div.id;
        var info = {
            lat: parseFloat(div.dataset.lat),
            lng: parseFloat(div.dataset.lng),
            zoom: parseInt(div.dataset.zoom, 10),
            title: div.dataset.title
        };
        if (state.naverClientId) {
            if (state.naverMapsReady) {
                initNaverMap(mapId, info);
            } else {
                state.pendingMaps[mapId] = info;
            }
        } else {
            initLeafletMap(mapId, info);
        }
    });
}

function initNaverMap(mapId, info) {
    var container = document.getElementById(mapId);
    if (!container) return;
    container.innerHTML = '';
    try {
        var mapObj = new naver.maps.Map(container, {
            center: new naver.maps.LatLng(info.lat, info.lng),
            zoom: info.zoom,
            mapTypeId: naver.maps.MapTypeId.NORMAL
        });
        new naver.maps.Marker({
            position: new naver.maps.LatLng(info.lat, info.lng),
            map: mapObj,
            title: info.title
        });
    } catch (e) {
        initLeafletMap(mapId, info);
    }
}

function initLeafletMap(mapId, info) {
    var container = document.getElementById(mapId);
    if (!container) return;
    container.innerHTML = '';
    try {
        var map = L.map(container, {
            center: [info.lat, info.lng],
            zoom: info.zoom,
            zoomControl: true
        });
        L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
            attribution: '© OpenStreetMap contributors'
        }).addTo(map);
        L.marker([info.lat, info.lng])
            .addTo(map)
            .bindPopup(info.title)
            .openPopup();
    } catch (e) {
        container.innerHTML = '<div class="map-loading">지도를 불러올 수 없습니다.</div>';
    }
}

// ─── 메시지 생성 헬퍼 ───────────────────────────────────────────────────────
function getTimestamp() {
    var d = new Date();
    return d.getHours().toString().padStart(2, '0') + ':' +
           d.getMinutes().toString().padStart(2, '0');
}

function createMessageRow(role, htmlContent, ts) {
    var isUser = (role === 'user');
    var row = document.createElement('div');
    row.className = 'message-row ' + (isUser ? 'user-row' : 'jarvis-row');

    // 아바타 (JARVIS만)
    if (!isUser) {
        var avatar = document.createElement('div');
        avatar.className = 'avatar';
        avatar.textContent = '◈';
        row.appendChild(avatar);
    }

    // 버블 래퍼
    var wrap = document.createElement('div');
    wrap.className = 'bubble-wrap';

    var bubble = document.createElement('div');
    bubble.className = 'bubble ' + (isUser ? 'user-bubble' : 'jarvis-bubble');
    bubble.innerHTML = htmlContent;

    var timestamp = document.createElement('div');
    timestamp.className = 'timestamp';
    timestamp.textContent = ts || getTimestamp();

    wrap.appendChild(bubble);
    wrap.appendChild(timestamp);
    row.appendChild(wrap);

    return { row: row, bubble: bubble };
}

function scrollToBottom() {
    var area = document.getElementById('chat-area');
    area.scrollTop = area.scrollHeight;
}

// ─── Public API (Python → JS) ────────────────────────────────────────────────

window.addUserMessage = function (htmlText, timestamp) {
    var ts = timestamp || getTimestamp();
    var result = createMessageRow('user', htmlText, ts);
    document.getElementById('chat-area').appendChild(result.row);
    scrollToBottom();
};

window.addJarvisMessage = function (htmlText, timestamp) {
    var ts = timestamp || getTimestamp();
    var formatted = formatMessage(htmlText);
    var result = createMessageRow('jarvis', formatted, ts);
    var chatArea = document.getElementById('chat-area');
    chatArea.appendChild(result.row);
    initMapsInElement(result.bubble);
    scrollToBottom();
};

window.startJarvisStreaming = function (messageId) {
    state.streamingId = messageId;
    state.streamingBuffer = '';

    var ts = getTimestamp();
    var result = createMessageRow('jarvis', '', ts);
    result.bubble.classList.add('streaming-cursor');
    result.bubble.setAttribute('data-streaming-id', messageId);

    document.getElementById('chat-area').appendChild(result.row);
    state.streamingBubble = result.bubble;
    scrollToBottom();
};

window.appendToStreaming = function (messageId, chunk) {
    if (state.streamingId !== messageId) return;
    state.streamingBuffer += chunk;
    if (state.streamingBubble) {
        state.streamingBubble.innerHTML = formatMessage(state.streamingBuffer);
        scrollToBottom();
    }
};

window.finishStreaming = function (messageId) {
    if (state.streamingId !== messageId) return;
    if (state.streamingBubble) {
        state.streamingBubble.classList.remove('streaming-cursor');
        // 최종 렌더링 (지도 포함)
        state.streamingBubble.innerHTML = formatMessage(state.streamingBuffer);
        initMapsInElement(state.streamingBubble);
        scrollToBottom();
    }
    state.streamingId = null;
    state.streamingBuffer = '';
    state.streamingBubble = null;
};

window.setThinking = function (isThinking) {
    state.isThinking = isThinking;
    var indicator = document.getElementById('thinking-indicator');
    var sendBtn = document.getElementById('send-btn');

    if (isThinking) {
        indicator.classList.remove('hidden');
        sendBtn.disabled = true;
        document.body.classList.add('thinking');
        document.getElementById('status-dot').className = 'dot-thinking';
        document.getElementById('status-text').textContent = 'THINKING...';
        scrollToBottom();
    } else {
        indicator.classList.add('hidden');
        sendBtn.disabled = false;
        document.body.classList.remove('thinking');
        if (!state.isListening) {
            document.getElementById('status-dot').className = 'dot-online';
            document.getElementById('status-text').textContent = 'ONLINE';
        }
    }
};

window.setListening = function (isListening) {
    state.isListening = isListening;
    var btn = document.getElementById('btn-voice');
    var label = document.getElementById('voice-label');

    if (isListening) {
        btn.classList.add('listening');
        label.textContent = '음성 인식 중지';
        document.getElementById('status-dot').className = 'dot-listening';
        document.getElementById('status-text').textContent = '음성 인식 중...';
    } else {
        btn.classList.remove('listening');
        label.textContent = '음성 인식 시작';
        if (!state.isThinking) {
            document.getElementById('status-dot').className = 'dot-online';
            document.getElementById('status-text').textContent = 'ONLINE';
        }
    }
};

window.clearConversation = function () {
    document.getElementById('chat-area').innerHTML = '';
    state.streamingId = null;
    state.streamingBuffer = '';
    state.streamingBubble = null;
};

// 로딩 화면 종료 — Main UI / Second UI 가 모두 준비되면 Python(run.py 코디네이터)이 호출.
// 페이드아웃 후 DOM 에서 제거해 채팅 화면을 드러낸다.
window.hideLoadingScreen = function () {
    var el = document.getElementById('loading-screen');
    if (!el) return;
    el.classList.add('loading-done');
    setTimeout(function () {
        if (el) el.style.display = 'none';
    }, 600);
};

// 싱글모니터 모드 — Python(run.py)이 모니터 1개를 감지하면 호출.
// 채팅 헤더에 "대시보드" 전환 버튼(.single-only)을 노출한다.
window.setSingleMonitorMode = function (on) {
    document.body.classList.toggle('single-on', !!on);
};

// "대시보드" 버튼 — 채팅을 숨기고 Second UI(대시보드)를 표시 (Python 이 창 전환 처리).
window.handleToggleView = function () {
    if (window.pywebview && window.pywebview.api && window.pywebview.api.on_toggle_view) {
        window.pywebview.api.on_toggle_view();
    }
};

// ─── 입력 핸들러 ────────────────────────────────────────────────────────────
window.handleSend = function () {
    if (state.isThinking) return;
    var input = document.getElementById('chat-input');
    var text = input.value.trim();
    if (!text) return;

    input.value = '';
    autoResize(input);

    window.pywebview.api.on_send_message(text);
};

window.handleInputKeydown = function (event) {
    if (event.key === 'Enter' && !event.shiftKey) {
        event.preventDefault();
        handleSend();
    }
};

window.autoResize = function (el) {
    el.style.height = 'auto';
    el.style.height = Math.min(el.scrollHeight, 120) + 'px';
};

window.handleVoice = function () {
    window.pywebview.api.on_voice_toggle();
};

// 방송 모드 — IP·위치·호스트명 등 민감 정보를 가린다(화면 전용 토글, 백엔드 무관).
window.handleBroadcast = function () {
    var on = document.body.classList.toggle('broadcast');
    var btn = document.getElementById('btn-broadcast');
    if (btn) btn.classList.toggle('active', on);
    var lbl = document.getElementById('broadcast-label');
    if (lbl) lbl.textContent = on ? '방송 모드 ON' : '방송 모드';
};

window.handleReset = function () {
    window.pywebview.api.on_reset();
};

window.handleBdi = function () {
    window.pywebview.api.on_open_bdi_debug();
};

window.handleSettings = function () {
    window.pywebview.api.on_open_settings();
};

window.handleExit = function () {
    if (!confirm('JARVIS를 완전히 종료하시겠습니까?')) return;
    window.pywebview.api.on_exit();
};

// ─── 모드 토글 (Main Chat / EDU Chat) ───────────────────────────────────
// 양쪽 모두 DOM/iframe 콘텐츠를 그대로 두고 CSS class 만 토글하므로
// 전환 시 어느 쪽도 초기화되지 않는다 (유휴 상태로 유지).
window._jarvisMode = 'main';
const EDU_BASE = 'http://127.0.0.1:8000';

window.setMode = function (mode) {
    if (mode !== 'main' && mode !== 'edu') return;
    if (mode === window._jarvisMode) return;

    document.body.classList.remove('mode-main', 'mode-edu');
    document.body.classList.add('mode-' + mode);

    var btnMain = document.getElementById('btn-mode-main');
    var btnEdu  = document.getElementById('btn-mode-edu');
    if (btnMain) {
        btnMain.classList.toggle('active', mode === 'main');
        btnMain.setAttribute('aria-selected', mode === 'main' ? 'true' : 'false');
    }
    if (btnEdu) {
        btnEdu.classList.toggle('active', mode === 'edu');
        btnEdu.setAttribute('aria-selected', mode === 'edu' ? 'true' : 'false');
    }

    // EDU 첫 활성화 시 iframe.src 를 lazy 로드 (이후 전환 시에는 그대로 둔다)
    if (mode === 'edu') {
        var f = document.getElementById('edu-frame');
        if (f && !f.dataset.loaded) {
            f.src = EDU_BASE + '/chat';
            f.dataset.loaded = '1';
        }
    }

    window._jarvisMode = mode;
};

// ─── EDU 툴바 — iframe 내비게이션 ───────────────────────────────────────
function eduGoTo(path) {
    var f = document.getElementById('edu-frame');
    if (!f) return;
    f.src = EDU_BASE + path;
    f.dataset.loaded = '1';
}
window.handleEduTutor   = function () { eduGoTo('/chat'); };
window.handleEduPdf     = function () { eduGoTo('/pdf-study'); };
window.handleEduHistory = function () { eduGoTo('/history-view'); };
window.handleEduPrompt  = function () { eduGoTo('/admin/prompts'); };
window.handleEduDb      = function () { eduGoTo('/admin/db'); };
