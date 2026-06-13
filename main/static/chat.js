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
    script.src = 'https://oapi.map.naver.com/openapi/v3/maps.js?ncpKeyId=' + clientId + '&submodules=geocoder';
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

// ═══════════════ 비주얼노벨 대화 UI ═══════════════
// Python → JS 계약(addUserMessage/addJarvisMessage/스트리밍)은 그대로 두고,
// 출력만 하단 대사창(타자기 효과) + 우측 상단 대화 로그로 바꾼다.

var vn = {
    name: 'JARVIS',          // 대사창에 표시할 화자명
    target: '',              // 타이핑으로 도달할 목표 텍스트(평문)
    shown: 0,                // 현재까지 표시된 글자 수
    timer: null,             // 타자기 setInterval 핸들
    speed: 28,               // 글자당 ms (작을수록 빠름)
    logSeededId: null,       // 스트리밍 로그 엔트리(완료 시 갱신용)
};

// ── 캐릭터 감정 표정 ──────────────────────────────────────────────
var VN_EMOTIONS = ['neutral','calm','talk','happy','smug','surprised','flustered','unamused','sad'];

// 캐릭터 이미지 교체 (유효한 표정일 때만)
function setEmotion(name) {
    if (!name || VN_EMOTIONS.indexOf(name) < 0) return;
    var img = document.getElementById('vn-char');
    if (!img) return;
    var next = 'chars/Yuuka_' + name + '.png';
    if (img.getAttribute('src') === next) return;
    // 살짝 페이드 후 교체
    img.style.opacity = '0.35';
    var pre = new Image();
    pre.onload = function () { img.src = next; img.style.opacity = '1'; };
    pre.onerror = function () { img.style.opacity = '1'; };
    pre.src = next;
}

// 완성된 [emotion:xxx] 태그를 텍스트에서 제거하고 감정값을 반환.
// 반환: { text: 태그 제거된 본문, emotion: 값|null }
function extractEmotion(text) {
    var emotion = null;
    var cleaned = (text || '').replace(/\[emotion:\s*([a-zA-Z]+)\s*\]/g, function (m, e) {
        emotion = e.toLowerCase();
        return '';
    });
    return { text: cleaned, emotion: emotion };
}

// 스트리밍 중 표시용: 끝에 걸친 '부분 태그'(예: '[', '[emo', '[emotion:hap')를
// 잘라내 화면에 깜빡이지 않게 한다. 완성 태그는 extractEmotion 이 따로 처리.
// 태그는 답변 맨 끝에만 오므로, 끝에서 '[emotion:...' 형태로 자라는 중인 조각만 가린다.
function stripPartialEmotionTag(text) {
    if (!text) return text;
    // 완성 태그 먼저 제거
    text = text.replace(/\[emotion:\s*[a-zA-Z]+\s*\]/g, '');
    // 끝에서 형성 중인 부분 태그를 가린다. 닫히지 않은 마지막 '[...' 조각이
    //  '[emotion:' 또는 '[emotion:<글자들>' 의 접두사이면 미완성 태그로 보고 잘라낸다.
    var m = text.match(/\[[^\]]*$/);   // 마지막 '['부터 끝까지 (']' 없음)
    if (m) {
        var frag = m[0].toLowerCase();          // 예: '[', '[emo', '[emotion:hap'
        var head = '[emotion:';
        var isPrefix =
            head.indexOf(frag) === 0 ||         // frag 가 '[emotion:' 의 접두사
            (frag.indexOf(head) === 0 && /^[a-z]*$/.test(frag.slice(head.length))); // '[emotion:글자'
        if (isPrefix) text = text.slice(0, m.index);
    }
    return text;
}

// HTML/마크다운을 대사창용 평문으로 변환 (타자기는 글자 단위라 평문 필요)
function toPlainText(text) {
    if (!text) return '';
    var html = formatMessage(text);
    var tmp = document.createElement('div');
    tmp.innerHTML = html;
    return (tmp.textContent || tmp.innerText || '').trim();
}

// 대화 로그에 한 줄 추가. 반환: 생성된 엔트리 element (스트리밍 갱신용)
function appendLog(role, rawText) {
    var body = document.getElementById('vn-log-body');
    if (!body) return null;
    var entry = document.createElement('div');
    entry.className = 'vn-log-entry ' + (role === 'user' ? 'user' : 'jarvis');
    var who = document.createElement('span');
    who.className = 'who';
    who.textContent = (role === 'user' ? '나' : vn.name) + ':';
    var what = document.createElement('span');
    what.className = 'what';
    what.innerHTML = formatMessage(rawText);
    initMapsInElement(what);
    entry.appendChild(who);
    entry.appendChild(what);
    body.appendChild(entry);
    body.scrollTop = body.scrollHeight;
    return entry;
}

function showDialogue(name) {
    var box = document.getElementById('vn-dialogue');
    var nameEl = document.getElementById('vn-name');
    if (nameEl) nameEl.textContent = name || vn.name;
    if (box) {
        box.classList.remove('hidden');
        // 새 대사는 항상 접힌 상태로 시작
        box.classList.remove('expanded', 'overflowing', 'has-text');
        var more = document.getElementById('vn-more');
        if (more) more.textContent = '▼ 더보기';
    }
}

// 접힌 상태에서 내용이 넘치는지 검사 → '더보기' 버튼 노출 여부 갱신.
// 접혀 있을 때는 항상 최신(아래) 텍스트가 보이도록 스크롤한다.
function refreshOverflow() {
    var box = document.getElementById('vn-dialogue');
    var textEl = document.getElementById('vn-text');
    if (!box || !textEl) return;
    var overflowing = textEl.scrollHeight > textEl.clientHeight + 2;
    box.classList.toggle('overflowing', overflowing);
    if (!box.classList.contains('expanded')) {
        // 접힘: 타자기가 진행되는 최신 줄을 항상 보이게
        textEl.scrollTop = textEl.scrollHeight;
    }
}

// '▼ 더보기 / ▲ 접기' 토글
window.toggleDialogueExpand = function () {
    var box = document.getElementById('vn-dialogue');
    var textEl = document.getElementById('vn-text');
    var more = document.getElementById('vn-more');
    if (!box) return;
    var expanded = box.classList.toggle('expanded');
    if (more) more.textContent = expanded ? '▲ 접기' : '▼ 더보기';
    if (textEl) textEl.scrollTop = expanded ? 0 : textEl.scrollHeight;
};

// 타자기: vn.target 까지 한 글자씩 vn-text 에 채운다.
function startTyping() {
    var textEl = document.getElementById('vn-text');
    var box = document.getElementById('vn-dialogue');
    if (!textEl) return;
    if (vn.timer) { clearInterval(vn.timer); vn.timer = null; }
    textEl.classList.add('typing');
    if (box) box.classList.add('typing', 'has-text');
    vn.timer = setInterval(function () {
        if (vn.shown >= vn.target.length) {
            // 더 채울 글자가 없으면 (스트리밍 진행 중이면 대기) 멈춘다
            clearInterval(vn.timer);
            vn.timer = null;
            return;
        }
        vn.shown++;
        textEl.textContent = vn.target.slice(0, vn.shown);
        refreshOverflow();
    }, vn.speed);
}

// 타이핑 완료 처리 (커서/인디케이터 정리, 전체 즉시 표시)
function finishTyping() {
    var textEl = document.getElementById('vn-text');
    var box = document.getElementById('vn-dialogue');
    if (vn.timer) { clearInterval(vn.timer); vn.timer = null; }
    if (textEl) {
        textEl.textContent = vn.target;
        textEl.classList.remove('typing');
    }
    if (box) box.classList.remove('typing');
    vn.shown = vn.target.length;
    refreshOverflow();
}

// ─── Public API (Python → JS) ────────────────────────────────────────────────

window.addUserMessage = function (htmlText, timestamp) {
    // 사용자 발화는 대사창을 차지하지 않고 로그에만 남긴다.
    appendLog('user', htmlText);
};

window.addJarvisMessage = function (htmlText, timestamp) {
    // 비스트리밍 1회 응답: 감정 태그 분리 후 대사창에 타자기로 출력 + 로그 기록.
    var ex = extractEmotion(htmlText);
    finishTyping();
    vn.target = toPlainText(ex.text);
    vn.shown = 0;
    showDialogue(vn.name);
    var textEl = document.getElementById('vn-text');
    if (textEl) textEl.textContent = '';
    startTyping();
    appendLog('jarvis', ex.text);
    if (ex.emotion) setEmotion(ex.emotion);
};

window.startJarvisStreaming = function (messageId) {
    state.streamingId = messageId;
    state.streamingBuffer = '';

    finishTyping();
    vn.target = '';
    vn.shown = 0;
    showDialogue(vn.name);
    var textEl = document.getElementById('vn-text');
    if (textEl) textEl.textContent = '';
    // 로그 엔트리를 미리 만들어두고 스트리밍 동안 갱신한다.
    vn.logSeededId = messageId;
    state.streamingBubble = appendLog('jarvis', '');
};

window.appendToStreaming = function (messageId, chunk) {
    if (state.streamingId !== messageId) return;
    state.streamingBuffer += chunk;
    // 대사창: 끝에 걸친 감정 태그(부분 포함)를 가린 평문으로 타이핑.
    var visible = stripPartialEmotionTag(state.streamingBuffer);
    vn.target = toPlainText(visible);
    if (!vn.timer && vn.shown < vn.target.length) startTyping();
    // 로그: 부분 태그만 가린 채 실시간 렌더(완성 태그는 finish 에서 정리)
    if (state.streamingBubble) {
        var what = state.streamingBubble.querySelector('.what');
        if (what) what.innerHTML = formatMessage(visible);
        var body = document.getElementById('vn-log-body');
        if (body) body.scrollTop = body.scrollHeight;
    }
};

window.finishStreaming = function (messageId) {
    if (state.streamingId !== messageId) return;
    // 감정 태그 분리(완성 태그 제거 + 감정값 확보)
    var ex = extractEmotion(state.streamingBuffer);
    // 대사창: 남은 글자 즉시 채워 마무리
    vn.target = toPlainText(ex.text);
    finishTyping();
    // 로그: 태그 제거 + 지도 등 최종 렌더
    if (state.streamingBubble) {
        var what = state.streamingBubble.querySelector('.what');
        if (what) {
            what.innerHTML = formatMessage(ex.text);
            initMapsInElement(what);
        }
    }
    if (ex.emotion) setEmotion(ex.emotion);
    state.streamingId = null;
    state.streamingBuffer = '';
    state.streamingBubble = null;
    vn.logSeededId = null;
};

// 대화 로그 패널 토글 (우측 상단 🗒 LOG 버튼)
window.toggleConversationLog = function () {
    var panel = document.getElementById('vn-log-panel');
    var toggle = document.getElementById('vn-log-toggle');
    if (!panel) return;
    var willShow = panel.classList.contains('hidden');
    panel.classList.toggle('hidden', !willShow);
    // 패널이 열리면 토글 버튼은 숨겨 겹침 방지 (패널 안 ✕ 로 닫음)
    if (toggle) toggle.style.display = willShow ? 'none' : '';
    if (willShow) {
        var body = document.getElementById('vn-log-body');
        if (body) body.scrollTop = body.scrollHeight;
    }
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
    var chatArea = document.getElementById('chat-area');
    if (chatArea) chatArea.innerHTML = '';
    // 대사창/로그 초기화
    if (vn.timer) { clearInterval(vn.timer); vn.timer = null; }
    vn.target = ''; vn.shown = 0; vn.logSeededId = null;
    var logBody = document.getElementById('vn-log-body');
    if (logBody) logBody.innerHTML = '';
    // 대사창은 숨기지 않고(항상 표시) 본문만 비운다.
    var dlg = document.getElementById('vn-dialogue');
    if (dlg) dlg.classList.remove('typing', 'expanded', 'overflowing', 'has-text');
    var textEl = document.getElementById('vn-text');
    if (textEl) { textEl.textContent = ''; textEl.classList.remove('typing'); }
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
