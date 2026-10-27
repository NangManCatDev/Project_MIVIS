/**
 * MIVIS Chat UI - Frontend Logic
 * - KakaoTalk style bubble messages
 * - HTML/Markdown rendering
 * - Streaming support
 * - Leaflet(OpenStreetMap) map embed + 경로 카드
 */

'use strict';

// ─── 상태 ───────────────────────────────────────────────────────────────────
const state = {
    isListening: false,
    isThinking: false,
    streamingId: null,
    streamingBuffer: '',
    streamingBubble: null,
    mapCounter: 0,
};

// ─── 멀티탭: 활성 pane 추적 + 요소 리졸버 ─────────────────────────────────────
// 채팅 렌더가 단일 #chat-area 에 박혀 있던 것을 '활성 pane 의 영역'으로 추상화한다.
// 단일 탭(기본 pane-shell)일 땐 정적 #chat-area 를 그대로 반환 → 동작 무변경(P2 Step1 de-risk).
// 복제 pane 은 id 충돌을 피해 클래스(.chat-area/.chat-scroll 등)를 쓰고, 정적 pane 은 id 유지.
var _activePaneId = 'pane-shell';
function activePane() {
    return document.getElementById(_activePaneId) || document.getElementById('pane-shell');
}
function activeChatArea() {
    var p = activePane();
    return (p && p.querySelector('.chat-area, #chat-area')) || document.getElementById('chat-area');
}
function activeChatScroll() {
    var p = activePane();
    return (p && p.querySelector('.chat-scroll, #chat-scroll'))
        || document.getElementById('chat-scroll') || activeChatArea();
}
// 활성 pane 의 큰 캐릭터 이미지. 복제 pane 은 .vn-char(클래스), 정적 pane 은 #vn-char(id).
function activeCharImg() {
    var p = activePane();
    return (p && p.querySelector('.vn-char, #vn-char')) || document.getElementById('vn-char');
}

// ─── 세션별 스트리밍/활성버블 상태 ─────────────────────────────────────────────
// 전역 vn.active/state.streaming* 를 세션(cid)별로 분리 → 두 탭이 동시에 흘러도 안 섞임.
// 'main' = 기본 pane-shell 세션. pane-chat-<cid> → cid.
var MAIN_CID = 'main';
window.MAIN_CID = MAIN_CID;          // chat_tab.js 등에서 공유
var _sessions = {};                  // cid → { activeBubble, streamingId, streamingBuffer, pane }

function cidOfPane(paneId) {
    if (!paneId || paneId === 'pane-shell') return MAIN_CID;
    return (paneId.indexOf('pane-chat-') === 0) ? paneId.slice('pane-chat-'.length) : MAIN_CID;
}
function activeCid() { return cidOfPane(_activePaneId); }

// 백엔드는 메인 대화(pane-shell)를 'main' 이 아니라 **실제 기본 cid**(app._default_cid)로 부른다.
// 그 cid 는 등록된 pane 이 없어서, 예전엔 '지금 보고 있는 탭'에 그렸다 — 메인에 질문하고 첫 글자 전에 탭 B 로
// 옮기면 메인의 답이 B 에 생기고 끝까지 B 에서 흘렀다(감사). 기본 cid 는 'main' 으로 맞춘다.
// 기본 cid 를 아직 모르면(목록 로드 전 — 부팅 복원) 등록 안 된 cid 는 메인으로 본다.
function normCid(cid) {
    if (!cid) return activeCid();
    if (cid === MAIN_CID) return MAIN_CID;
    if (_sessions[cid] && _sessions[cid].pane) return cid;
    var d = window.MivisSessions && window.MivisSessions.defaultCid;
    if (!d || cid === d) return MAIN_CID;
    return cid;                                  // 닫힌 탭의 대화 — chatAreaOf 가 화면 밖으로 보낸다
}
window.mivisNormCid = normCid;

function sess(cid) {
    cid = normCid(cid);
    return _sessions[cid] || (_sessions[cid] = {
        activeBubble: null, streamingId: null, streamingBuffer: '', pane: null,
    });
}
// 세션의 chat-area. 버블은 **자기 대화의 pane** 에만 — 지금 보고 있는 탭으로 떨어지지 않는다.
//   메인('main')       → pane-shell 의 #chat-area (pane-shell 은 세션 등록이 없어 예전엔 활성 pane 으로 떨어졌다)
//   닫힌 탭의 대화     → 화면 밖(붙지 않은 상자). 대화는 DB 에 남고, 다시 열면 복원된다.
var _orphanArea = null;
function chatAreaOf(cid) {
    cid = normCid(cid);
    var s = _sessions[cid];
    if (s && s.pane) {
        var a = s.pane.querySelector('.chat-area, #chat-area');
        if (a) return a;
    }
    if (cid === MAIN_CID) {
        var m = document.querySelector('#pane-shell #chat-area') || document.getElementById('chat-area');
        if (m) return m;
        return activeChatArea();
    }
    if (!_orphanArea) { _orphanArea = document.createElement('div'); _orphanArea.className = 'chat-area'; }
    return _orphanArea;
}

// 작업 과정 타임라인(agent_flow.js)이 cid→pane 해석에 쓴다.
// **id 로 찾으면 안 되기 때문에** 노출한다 — chat_tab.js 가 복제 pane 의 id 를 제거하고
// 동명 class 로 바꾸므로, getElementById 는 복제 탭에서 조용히 실패한다.
window.chatAreaOf = chatAreaOf;

// chat_tab.js 가 쓰는 브리지 헬퍼(IIFE 내부 _sessions/_activePaneId 접근용).
// 등록·해제는 **원래 cid** 로 — normCid 를 거치면 기본 대화가 탭으로도 열렸을 때 그 탭이 메인(pane-shell)의
// 자리를 차지했고, 탭을 닫으면 메인 대화의 답이 떨어져 나간 노드에 그려져 재시작 전까지 안 보였다(최종 검수).
window._registerChatPane = function (cid, pane) {
    (_sessions[cid] || (_sessions[cid] = {
        activeBubble: null, streamingId: null, streamingBuffer: '', pane: null,
    })).pane = pane;
};
window._dropChatSession = function (cid) { delete _sessions[cid]; };
window._setActivePaneId = function (pid) { _activePaneId = pid || 'pane-shell'; };

// MAP 마커 패턴: [[MAP:lat,lng,zoom,title]]
const MAP_PATTERN = /\[\[MAP:([-\d.]+),([-\d.]+),(\d+),([^\]]*)\]\]/g;

// ROUTE 마커 패턴: [[ROUTE:r3]] — 경로(출발/도착 마커 + 폴리라인) 지도.
// 좌표를 본문에 싣지 않는 이유는 백엔드(transport_service._register_route) 주석 참고 —
// 자동차 경로 하나가 좌표 900쌍이라 답변에 실을 수 없다. id 만 받아 좌표는 따로 가져온다.
const ROUTE_PATTERN = /\[\[ROUTE:([A-Za-z0-9_-]+)\]\]/g;

// ─── 초기화 ─────────────────────────────────────────────────────────────────
document.addEventListener('DOMContentLoaded', function () {
    // pywebview가 준비될 때까지 대기
    waitForPywebview(function () {
        // 준비 신호를 가장 먼저 보낸다 — 지도 client_id 조회/로딩 실패가
        // on_ready 를 가로막아 로딩 화면이 무한히 남는 것을 방지.
        try {
            window.pywebview.api.on_ready();
        } catch (e) { /* noop */ }

    });
});

// ─── 창 포커스 복귀 시 채팅 입력 되살리기 ─────────────────────────────────────
// 증상: Alt+Tab 으로 돌아오거나 <webview>/iframe(브라우저·EDU) 안을 클릭했다가 메인 창으로
// 복귀하면 #chat-input 이 '죽어' 타이핑이 씹히고, 다시 Alt+Tab 해야 풀린다. main.js 의
// win.webContents.focus() 가 포커스를 페이지로 내려주고, 여기서 그 포커스를 채팅 입력으로
// 되돌린다. 단, 채팅 페인이 활성일 때만 — 비채팅 페인/EDU 의 입력 포커스는 빼앗지 않는다.
window.addEventListener('focus', function () {
    // 채팅 입력이 숨겨지는 모드면(터미널/탐색기/브라우저/설정/BDI = pane-no-input, EDU = mode-edu)
    // 관여하지 않는다 — 그 페인의 입력(#term-input 등)에서 포커스를 뺏지 않기 위함.
    if (document.body.classList.contains('pane-no-input')) return;
    if (document.body.classList.contains('mode-edu')) return;

    var input = document.getElementById('chat-input');
    if (!input || input.disabled) return;
    if (document.activeElement === input) return;   // 이미 채팅 입력이면 그대로 둔다

    // 포커스가 '새거나 떨어진' 경우에만 회수: 활성 요소 없음 / body / documentElement /
    // 자식 프레임(IFRAME·WEBVIEW). 사용자가 의도적으로 둔 컨트롤(전송 버튼 등)은 건드리지 않는다.
    var ae = document.activeElement;
    var tag = (ae && ae.tagName) ? ae.tagName.toUpperCase() : '';
    var lost = (!ae || ae === document.body || ae === document.documentElement
                || tag === 'IFRAME' || tag === 'WEBVIEW');
    if (!lost) return;

    // Chromium 이 focus 이벤트 시점엔 activeElement 를 아직 확정 못 해 한 프레임 뒤 재확인.
    requestAnimationFrame(function () {
        if (document.body.classList.contains('pane-no-input')) return;
        if (document.body.classList.contains('mode-edu')) return;
        if (input.disabled || document.activeElement === input) return;
        try { input.focus({ preventScroll: true }); } catch (e) { input.focus(); }
    });
});

function waitForPywebview(callback) {
    if (window.pywebview && window.pywebview.api) {
        callback();
    } else {
        setTimeout(function () { waitForPywebview(callback); }, 50);
    }
}

// 지도는 Leaflet(OpenStreetMap) 하나로 그린다.
// 예전엔 네이버 지도 JS SDK 를 먼저 시도하고 실패하면 Leaflet 으로 떨어졌는데,
// 2026-08-07 길찾기를 카카오로 통합하며 네이버 키 자체를 없앴다. 키가 없으면 절대
// 탈 수 없는 경로라 통째로 지웠다(카카오 지도 SDK 는 REST 키가 아니라 JavaScript 키 +
// 웹 도메인 등록이 필요한데 Electron 은 file:// 오리진이라 등록이 마땅치 않다).
// 지도 자체를 크게 보려면 경로 카드의 '지도 앱에서 열기' 가 실제 카카오맵을 띄운다.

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

    // 지도 마커를 자리표시 **요소**로 바꾼다. 필요한 값은 전부 data 속성에 싣는다.
    //
    // ⚠ 예전엔 `<MAP_PLACEHOLDER id="map_1">` 를 넣고, 정화 후 **같은 대문자 문자열**로
    //   다시 찾아 치환했다. HTML 태그명은 파싱 과정에서 소문자가 되므로(`map_placeholder`)
    //   그 문자열은 영영 일치하지 않았고, 자리표시자는 빈 요소로 남아 **지도가 통째로
    //   사라졌다.** 라이브 경로 지도는 푸시로 그려서 이 코드를 안 타 드러나지 않았고,
    //   복원된 대화에서만 증상이 보였다.
    //   이제 문자열 수술 대신 DOM 을 다룬다(materializeMaps) — 대소문자와 무관하다.
    var processed = text.replace(MAP_PATTERN, function (match, lat, lng, zoom, title) {
        return '<mivis-map data-kind="point"'
            + ' data-lat="' + escapeHtml(lat) + '"'
            + ' data-lng="' + escapeHtml(lng) + '"'
            + ' data-zoom="' + escapeHtml(zoom) + '"'
            + ' data-title="' + escapeHtml(title.trim()) + '"></mivis-map>';
    });

    processed = processed.replace(ROUTE_PATTERN, function (match, routeId) {
        return '<mivis-map data-kind="route"'
            + ' data-route-id="' + escapeHtml(routeId) + '"></mivis-map>';
    });

    // Markdown → HTML
    var html;
    try {
        html = marked.parse(processed);
    } catch (e) {
        html = processed.replace(/\n/g, '<br>');
    }

    // XSS 방지 (자리표시 요소는 보존 — data-* 는 DOMPurify 가 기본 허용)
    var safe = DOMPurify.sanitize(html, { ADD_TAGS: ['mivis-map'] });

    // 수식 자리표시자를 KaTeX HTML 로 복원 (정화 후 — KaTeX 출력은 신뢰)
    mathStore.forEach(function (m) {
        safe = safe.split(m.key).join(m.html);
    });

    return safe;
}

// 자리표시 요소(<mivis-map>)를 실제 지도 DOM 으로 바꾼다.
// formatMessage 결과가 화면에 꽂힌 **뒤**에 부른다(initMapsInElement 진입점).
function materializeMaps(el) {
    if (!el) return;
    el.querySelectorAll('mivis-map').forEach(function (ph) {
        var d = ph.dataset;
        // 같은 경로가 한 답변에 두 번 나와도 각각 별개 id 를 준다 — 같은 id 면
        // getElementById 가 첫 번째만 찾아 두 번째 지도가 영영 로딩 상태로 남는다.
        var mapId = (d.kind === 'route' ? 'route_' : 'map_') + (++state.mapCounter);

        var frag = document.createDocumentFragment();

        var title = document.createElement('div');
        title.className = 'map-title';
        title.textContent = (d.kind === 'route') ? '경로' : (d.title || '');
        frag.appendChild(title);

        var box = document.createElement('div');
        box.id = mapId;
        var loading = document.createElement('div');
        loading.className = 'map-loading';

        if (d.kind === 'route') {
            box.className = 'map-embed route-embed';
            box.dataset.routeId = d.routeId || '';
            loading.textContent = '경로를 불러오는 중...';
            box.appendChild(loading);
            frag.appendChild(box);

            var sum = document.createElement('div');
            sum.className = 'route-summary';
            sum.id = mapId + '_sum';
            sum.hidden = true;
            frag.appendChild(sum);
        } else {
            box.className = 'map-embed';
            box.dataset.lat = d.lat;
            box.dataset.lng = d.lng;
            box.dataset.zoom = d.zoom;
            box.dataset.title = d.title || '';
            loading.textContent = '지도를 불러오는 중...';
            box.appendChild(loading);
            frag.appendChild(box);
        }

        // 마커가 홀로 있는 줄이면 marked 가 <p> 로 감싼다. 그 <p> 안에 지도 div 를
        // 넣으면 문단 여백이 지도를 감싸 어색해진다 — 자리표시자가 <p> 의 유일한
        // 내용이면 <p> 째로 바꾼다.
        var target = ph;
        var p = ph.parentNode;
        if (p && p.tagName === 'P' && p.childNodes.length === 1) target = p;
        target.parentNode.replaceChild(frag, target);
    });
}

// Leaflet 팝업에 넣을 **글자 노드**. bindPopup(문자열)은 innerHTML 로 들어간다 — [[MAP:…,제목]] 의 제목은
// LLM 이 쓰고(웹 페이지 글이 유도할 수 있다), data-title 은 꺼낼 때 이스케이프가 풀린다. 이 창엔 term_run 이
// 붙어 있어 HTML 실행은 명령 실행까지 닿는다. 경로 카드의 출발·도착 이름도 같은 길이다.
function popupText(s) {
    var d = document.createElement('div');
    d.textContent = String(s == null ? '' : s);
    return d;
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
    if (!el) return;
    // 자리표시 요소를 먼저 실제 지도 DOM 으로 바꾼다(마크다운 렌더 직후 상태).
    materializeMaps(el);

    // ⚠ .route-embed 는 .map-embed 클래스를 함께 달고 있다(같은 상자 스타일을 쓰므로).
    //    :not() 로 빼지 않으면 경로 지도가 단일 마커 경로를 타서 data-lat 이 NaN 인
    //    지도를 그리려다 조용히 깨진다.
    el.querySelectorAll('.map-embed:not(.route-embed)').forEach(function (div) {
        var mapId = div.id;
        var info = {
            lat: parseFloat(div.dataset.lat),
            lng: parseFloat(div.dataset.lng),
            zoom: parseInt(div.dataset.zoom, 10),
            title: div.dataset.title
        };
        initLeafletMap(mapId, info);
    });

    el.querySelectorAll('.route-embed').forEach(function (div) {
        if (div.dataset.routeLoaded === '1') return;   // 재렌더 시 중복 호출 방지
        div.dataset.routeLoaded = '1';
        loadRouteMap(div.id, div.dataset.routeId);
    });
}

// ─── 경로 지도 ──────────────────────────────────────────────────────────────
// [[ROUTE:id]] → 백엔드에서 좌표를 받아 출발/도착 마커 + 폴리라인을 그린다.
function loadRouteMap(mapId, routeId) {
    var container = document.getElementById(mapId);
    if (!container || !routeId) return;

    // pywebview 는 api 객체를 메서드보다 먼저 노출한다 — 객체 유무가 아니라
    // **메서드가 함수인지** 를 봐야 한다(풀스크린에서 빈 화면 나던 것과 같은 함정).
    var api = window.pywebview && window.pywebview.api;
    if (!api || typeof api.route_geometry !== 'function') {
        routeFailed(mapId, '경로 정보를 사용할 수 없습니다.');
        return;
    }

    api.route_geometry(routeId).then(function (res) {
        if (!res || !res.ok || !res.route) {
            routeFailed(mapId, (res && res.reason) || '경로를 찾을 수 없습니다.');
            return;
        }
        // 복원된 대화도 라이브와 **같은 카드**로 그린다 — 자리표시자를 카드로 통째 교체.
        // (예전엔 여기서 지도만 그려서, 재시작 전후로 생김새가 달랐다.)
        var slot = document.getElementById(mapId);
        if (!slot) return;
        var card = buildRouteCard(res.route);
        var anchor = slot.previousElementSibling;      // materializeMaps 가 만든 '경로' 제목
        var summary = document.getElementById(mapId + '_sum');
        slot.parentNode.replaceChild(card, slot);
        if (anchor && anchor.classList.contains('map-title')) anchor.remove();
        if (summary) summary.remove();
    }).catch(function () {
        routeFailed(mapId, '경로를 불러오지 못했습니다.');
    });
}

function routeFailed(mapId, message) {
    var container = document.getElementById(mapId);
    if (container) {
        container.innerHTML = '<div class="map-loading">' + escapeHtml(message) + '</div>';
    }
}

// 경로 요약 줄(교통편·소요·출발/도착·환승·요금). 지도만으로는 숫자가 안 보인다.
function renderRouteSummary(mapId, route) {
    var box = document.getElementById(mapId + '_sum');
    if (!box) return;

    var modeLabel = { driving: '🚗 자동차', transit: '🚇 대중교통', walk: '🚶 도보' }[route.mode] || route.mode;
    var bits = [modeLabel];
    if (route.duration_minutes) bits.push(route.duration_minutes + '분');
    if (route.distance_km) bits.push(route.distance_km + 'km');
    if (route.departure_time) bits.push('출발 ' + route.departure_time);
    if (route.arrival_time) bits.push('도착 ' + route.arrival_time);
    if (route.transfer_count !== null && route.transfer_count !== undefined) {
        bits.push('환승 ' + route.transfer_count + '회');
    }
    if (route.fare) bits.push(route.fare.toLocaleString() + '원');

    box.textContent = '';
    var text = document.createElement('span');
    text.textContent = bits.join(' · ');
    box.appendChild(text);

    // '지도에서 보기' — 실제 카카오맵 길찾기 화면을 에이전트 브라우저 페인에 띄운다.
    // 검색창에 타이핑하거나 버튼을 누를 필요가 없다: 출발지·목적지가 URL 에 다 들어간다
    // (대중교통은 카카오 응답이 landingURL 을 직접 준다). 그래서 이 기능은 브라우저를
    // '조작' 하지 않으며, 에이전트 도구의 보기 전용 경계를 그대로 지킨다.
    if (route.landing_url) {
        var btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'route-open-map';
        btn.textContent = '지도에서 보기';
        btn.addEventListener('click', function () {
            if (typeof window.openAgentWebPage === 'function') {
                window.openAgentWebPage(route.landing_url);
            }
        });
        box.appendChild(btn);
    }

    box.hidden = false;
}

function drawRouteMap(mapId, route) {
    var coords = route.coords || [];
    var o = route.origin, d = route.destination;

    // 좌표열이 비어도(대중교통에서 정류장 목록이 안 오는 구간) 출발·도착 두 점은 있다.
    // 그 둘만으로 직선을 긋는 건 거짓말이라 선은 생략하고 마커만 찍는다.
    drawRouteLeaflet(mapId, coords, o, d);
}

function drawRouteLeaflet(mapId, coords, o, d) {
    var container = document.getElementById(mapId);
    if (!container) return;
    container.innerHTML = '';
    try {
        var map = L.map(container, { zoomControl: true }).setView([o.lat, o.lng], 13);
        L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
            attribution: '© OpenStreetMap contributors'
        }).addTo(map);

        var pts = coords.map(function (c) { return [c[0], c[1]]; });
        if (pts.length >= 2) {
            L.polyline(pts, { color: '#4dd0c7', weight: 5, opacity: 0.9 }).addTo(map);
        }

        L.marker([o.lat, o.lng]).addTo(map).bindPopup(popupText('출발: ' + o.label));
        L.marker([d.lat, d.lng]).addTo(map).bindPopup(popupText('도착: ' + d.label));

        var all = pts.concat([[o.lat, o.lng], [d.lat, d.lng]]);
        requestAnimationFrame(function () {
            map.invalidateSize();
            map.fitBounds(L.latLngBounds(all), { padding: [24, 24] });
        });
    } catch (e) {
        routeFailed(mapId, '지도를 불러올 수 없습니다.');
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
            .bindPopup(popupText(info.title))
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
    row.className = 'message-row ' + (isUser ? 'user-row' : 'mivis-row');

    // 사용자만 좌/우 아바타. MIVIS 는 버블 내부 헤더(얼굴+이름+상태)로 대체.
    if (isUser) {
        var avatar = document.createElement('div');
        avatar.className = 'avatar';
        // 라이브 버블과 복원 버블이 모두 이 함수를 지난다 — 한 곳만 고치면 둘 다 반영된다.
        paintUserAvatar(avatar);
        row.appendChild(avatar);
    }

    // 버블 래퍼
    var wrap = document.createElement('div');
    wrap.className = 'bubble-wrap';

    var bubble = document.createElement('div');
    bubble.className = 'bubble ' + (isUser ? 'user-bubble' : 'mivis-bubble');

    var timestamp = document.createElement('div');
    timestamp.className = 'timestamp';
    timestamp.textContent = ts || getTimestamp();

    var result = { row: row, bubble: bubble };

    if (isUser) {
        // 사용자 메시지도 새니타이즈 후 삽입(XSS 방지). 마크다운 렌더는 안 하지만 HTML 정화.
        bubble.innerHTML = (typeof DOMPurify !== 'undefined')
            ? DOMPurify.sanitize(htmlContent)
            : escapeHtml(htmlContent);
    } else {
        // MIVIS 버블 = 캐릭터 대사창: SF 프레임 + 헤더(얼굴/이름/상태/파형) + 본문 + '더 읽기' 노치
        bubble.classList.add('vn-panel');
        var charName = vn.charName || 'YUUKA';
        bubble.innerHTML =
            '<span class="corner c-tl"></span><span class="corner c-tr"></span>' +
            '<span class="corner c-bl"></span><span class="corner c-br"></span>' +
            '<span class="vn-circuit"></span>' +
            '<div class="bubble-head">' +
                '<span class="head-face-frame">' +
                    '<img class="head-face" src="' + charImg(vn.emotion) + '" alt="">' +
                '</span>' +
                '<div class="head-ident">' +
                    '<span class="head-name">' + escapeHtml(charName) + '</span>' +
                    '<span class="head-role">OPERATOR</span>' +
                '</div>' +
                '<span class="head-status status-speaking">SPEAKING</span>' +
                '<span class="head-wave">' +
                    '<i></i><i></i><i></i><i></i><i></i><i></i><i></i><i></i>' +
                '</span>' +
            '</div>' +
            '<div class="page-body"></div>' +
            '<button class="read-more" type="button"><span>▼ 더 읽기</span></button>';

        var body = bubble.querySelector('.page-body');
        body.innerHTML = htmlContent || '';
        result.body = body;
        result.face = bubble.querySelector('.head-face');
        result.statusEl = bubble.querySelector('.head-status');
        result.readMore = bubble.querySelector('.read-more');
    }

    wrap.appendChild(bubble);
    wrap.appendChild(timestamp);
    row.appendChild(wrap);

    return result;
}

function scrollToBottom() {
    // 스크롤 컨테이너는 #chat-scroll (버블 무대). 구버전 호환으로 #chat-area 도 시도.
    var area = activeChatScroll();
    if (area) area.scrollTop = area.scrollHeight;
}

// ═══════════════ 말풍선 채팅 + 캐릭터 무대 (BlueArchive) ═══════════════
// Python → JS 계약(addUserMessage/addMivisMessage/스트리밍)은 그대로 두고,
// 출력을 "왼쪽 말풍선 채팅 + 우측 캐릭터"로 바꾼다. MIVIS 응답은 한 버블에
// 전체를 담고, 길어지면 버블이 상한 높이까지 늘어난 뒤 내부 스크롤(CSS)한다.

var vn = {
    name: 'MIVIS',          // 로그용 화자명
    charName: 'YUUKA',       // 대사창 헤더에 표시할 캐릭터명(displayName)
    charDir: 'characters/Yuuka',  // 이미지 베이스 경로(static 기준 상대). setCharacter 가 교체.
    emotions: ['neutral','calm','talk','happy','smug','surprised','flustered','unamused','sad'],
    speed: 22,               // 타자기 글자당 ms (작을수록 빠름)
    active: null,            // 현재 타이핑 중인 MIVIS 버블 컨트롤러
    emotion: 'neutral',      // 현재 캐릭터 감정(헤더 얼굴/큰 캐릭터 공유)
};

// 상태 라벨(헤더 배지)
var VN_STATUS = { thinking: 'THINKING', speaking: 'RESPONDING', done: 'DONE', idle: 'IDLE' };

// 현재 캐릭터의 표정 이미지 경로. 보유 표정이 아니면 default(또는 neutral)로 폴백.
function charImg(emotion) {
    var e = (vn.emotions.indexOf(emotion) >= 0) ? emotion
          : (vn.emotions.indexOf('neutral') >= 0 ? 'neutral' : (vn.emotions[0] || 'neutral'));
    return vn.charDir + '/' + e + '.png';
}

// 캐릭터 이미지 교체 (유효한 표정일 때만) — 큰 캐릭터 + 그 대화의 버블 헤더 얼굴 동기화.
// cid 를 주면 **그 대화의** 화면만 바꾼다. 예전엔 늘 지금 보는 탭을 바꿔서, 뒤에서 끝난 탭 B 의 [emotion:sad]
// 가 보고 있던 탭 A 의 캐릭터와 A 에서 흐르던 버블 얼굴까지 sad 로 바꿨다(감사).
function setEmotion(name, cid) {
    if (!name || vn.emotions.indexOf(name) < 0) return;
    var mine = !cid || normCid(cid) === activeCid();
    if (mine) vn.emotion = name;
    var next = charImg(name);
    var img = activeCharImg();
    if (!mine) {
        var p = sess(cid).pane;
        img = p ? p.querySelector('.vn-char, #vn-char') : null;
    }
    if (img && img.getAttribute('src') !== next) {
        img.style.opacity = '0.35';
        var pre = new Image();
        pre.onload = function () { img.src = next; img.style.opacity = '1'; };
        pre.onerror = function () { img.style.opacity = '1'; };
        pre.src = next;
    }
    // 그 대화의 진행 버블 헤더의 작은 얼굴도 같은 표정으로
    var _ab = sess(cid).activeBubble;
    if (_ab && _ab.face && _ab.face.getAttribute('src') !== next) {
        _ab.face.src = next;
    }
}

// ─── 사용자 프로필 (Python _push_user_to_gui → setUserProfile) ───────────────
// 채팅 버블 아바타·이름과 다른 화면(shell.js 로그, archive_panel.js 기록)이 같은 값을
// 봐야 하므로 여기 한 곳에 두고 window 로 내보낸다. chat.js 상단은 전역 스코프다.
var mivisUser = { name: '', callName: '', job: '', avatarUrl: '', hasAvatar: false };

/** 화면에 사용자를 가리킬 때 쓸 이름. 이름이 없으면 예전처럼 '나'. */
function userLabel() { return mivisUser.name || '나'; }
window.userLabel = userLabel;
window.mivisUser = mivisUser;

window.setUserProfile = function (u) {
    if (!u) return;
    mivisUser.name = u.name || '';
    mivisUser.callName = u.callName || '';
    mivisUser.job = u.job || '';
    mivisUser.avatarUrl = u.hasAvatar ? (u.avatarUrl || '') : '';
    mivisUser.hasAvatar = !!u.hasAvatar;
    // 이미 그려진 버블도 갱신한다 — 아바타를 바꿨는데 지난 말풍선만 옛 얼굴이면 어색하다.
    var rows = document.querySelectorAll('.message-row.user-row .avatar');
    Array.prototype.forEach.call(rows, function (av) { paintUserAvatar(av); });
    if (window.MivisRefreshProfileCard) window.MivisRefreshProfileCard();
    if (window.MivisRefreshAvatarPreview) window.MivisRefreshAvatarPreview();   // 설정 탭 미리보기
};

/** 아바타 원 하나를 현재 프로필로 칠한다. 이미지가 없거나 깨지면 이니셜로 되돌린다. */
function paintUserAvatar(box) {
    if (!box) return;
    box.textContent = '';
    if (!mivisUser.avatarUrl) { box.textContent = userLabel().slice(0, 1); return; }
    var im = document.createElement('img');
    im.className = 'avatar-img';
    im.alt = '';
    // 파일이 지워졌거나 못 읽으면 깨진 아이콘 대신 글자로 — 캐릭터 얼굴(:391)이
    // onerror 를 빠뜨려 깨진 아이콘이 그대로 나오는 실수를 여기서 반복하지 않는다.
    im.onerror = function () { box.textContent = userLabel().slice(0, 1); };
    // src 는 setAttribute 로만. 경로가 사용자 입력에서 오고 이 페이지엔 CSP 가 없다.
    im.setAttribute('src', mivisUser.avatarUrl);
    box.appendChild(im);
}
window.paintUserAvatar = paintUserAvatar;

// 캐릭터 프리셋 전환 (Python set_character → 이미지 베이스/이름/표정 교체).
// preset: { name, displayName, charDir|imageBase, emotions[], default } 또는 문자열(폴더명).
window.setCharacter = function (preset) {
    if (!preset) return;
    if (typeof preset === 'string') preset = { name: preset, imageBase: 'characters/' + preset };
    vn.charName = preset.displayName || (preset.name ? preset.name.toUpperCase() : vn.charName);
    vn.charDir = preset.charDir || preset.imageBase || ('characters/' + (preset.name || ''));
    if (Array.isArray(preset.emotions) && preset.emotions.length) vn.emotions = preset.emotions;
    vn.emotion = preset['default'] || (vn.emotions.indexOf('neutral') >= 0 ? 'neutral' : vn.emotions[0]);
    // 큰 캐릭터 이미지 즉시 교체(활성 pane — 복제 pane 은 .vn-char)
    var img = activeCharImg();
    if (img) img.src = charImg(vn.emotion);
    // 활성 세션 버블 헤더(있으면)도 갱신
    var _ab = sess().activeBubble;
    if (_ab) {
        if (_ab.face) _ab.face.src = charImg(vn.emotion);
        var nm = _ab.bubble && _ab.bubble.querySelector('.head-name');
        if (nm) nm.textContent = vn.charName;
    }
};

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

// 마크다운 마커를 제거한 가벼운 평문화 — 타자기/페이지분할용.
// 흔한 마크다운 마커만 제거해 타자기/페이지분할용 평문을 만든다.
function toPlainTextFast(text) {
    if (!text) return '';
    return text
        .replace(/```[\s\S]*?```/g, function (m) { return m.replace(/```\w*\n?/g, ''); }) // 코드펜스 마커만 제거
        .replace(/`([^`]+)`/g, '$1')          // 인라인 코드
        .replace(/^\s{0,3}#{1,6}\s+/gm, '')    // 헤더 #
        .replace(/\*\*([^*]+)\*\*/g, '$1')      // 볼드
        .replace(/(^|[^*])\*([^*]+)\*/g, '$1$2') // 이탤릭
        .replace(/^\s*[-*+]\s+/gm, '• ')        // 불릿
        .replace(/!?\[([^\]]*)\]\([^)]*\)/g, '$1') // 링크/이미지 → 텍스트만
        .replace(/[ \t]+$/gm, '');              // 줄끝 공백
}

// 대화 한 줄을 로그로 흘린다. 소비자는 5열 '이벤트 로그'(#live-log, FR-PNL-10) —
// shell.js 가 window.__mivisLiveLog 를 정의하고, panels.js 가 그 위를 감싸 비활성 탭 점등까지 한다.
// (무대 안 로그 오버레이는 제거됐지만 이 함수는 그 잔재가 아니라 라이브 로그의 유일한 입구다.)
function appendLog(role, rawText) {
    if (!window.__mivisLiveLog) return;
    try { window.__mivisLiveLog(role, rawText); } catch (e) { /* noop */ }
}

// ── MIVIS 버블 컨트롤러 ────────────────────────────────────────
// 하나의 MIVIS 응답 = 하나의 버블. 페이지 분할 없이 전체 내용을 한 버블에
// 담는다. 길어지면 CSS(max-height + overflow-y:auto)가 버블 내부 스크롤을
// 자동 처리한다. 타자기로 평문을 찍고, 완료 시 마크다운으로 렌더한다.
function MivisBubble(targetArea) {
    var made = createMessageRow('mivis', '', getTimestamp());
    this.row = made.row;
    this._area = targetArea || null;   // 소유 세션의 chat-area(없으면 활성)
    this.bubble = made.bubble;
    this.body = made.body;        // .page-body (타이핑/렌더 대상)
    this.face = made.face;        // 헤더 작은 얼굴
    this.statusEl = made.statusEl;// 헤더 상태 배지
    this.readMore = made.readMore;// '▼ 더 읽기' 노치
    this.full = '';               // 전체 마크다운 원문(완료 렌더용)
    this.timer = null;
    this.shown = 0;
    this.streaming = false;
    // 새 버블은 현재 감정 얼굴로 시작
    if (this.face) this.face.src = charImg(vn.emotion);
    // '더 읽기' 클릭 → 본문 아래로 한 화면 스크롤
    var self = this;
    if (this.readMore) {
        this.readMore.addEventListener('click', function () {
            if (!self.body) return;
            self.body.scrollTop = Math.min(
                self.body.scrollTop + self.body.clientHeight * 0.85,
                self.body.scrollHeight
            );
            self.updateReadMore();
        });
        this.body.addEventListener('scroll', function () { self.updateReadMore(); });
    }
    (this._area || activeChatArea()).appendChild(this.row);
}

// 정리: 타이머 중단 + speaking 상태 해제 (대화 초기화/교체 시)
MivisBubble.prototype.dispose = function () {
    this.stopTimer();
    document.body.classList.remove('speaking');
};

// 헤더 상태 배지 변경 (thinking/speaking/done/idle)
MivisBubble.prototype.setStatus = function (key) {
    if (!this.statusEl) return;
    this.statusEl.textContent = VN_STATUS[key] || key;
    this.statusEl.className = 'head-status status-' + key;
    document.body.classList.toggle('speaking', key === 'speaking');
};

// 전체 마크다운 텍스트를 설정(스트리밍 중간/완료). 렌더는 type()/finish() 가 처리.
MivisBubble.prototype.setFull = function (mdText) {
    this.full = mdText || '';
};

// 타자기 대상 평문(마크다운 마커 제거)
MivisBubble.prototype.plain = function () {
    return toPlainTextFast(this.full);
};

// 타자기로 평문을 한 글자씩 표시. 스트리밍으로 내용이 길어지면 이어서 찍는다.
MivisBubble.prototype.type = function () {
    var self = this;
    this.stopTimer();
    this.bubble.classList.add('typing');
    this.setStatus('speaking');
    var target = this.plain();
    if (this.shown > target.length) this.shown = 0;   // 내용이 줄면(드묾) 리셋
    this.timer = setInterval(function () {
        target = self.plain();   // 스트리밍으로 늘어날 수 있어 매번 갱신
        if (self.shown >= target.length) { self.stopTimer(); return; }
        self.shown++;
        self.body.textContent = target.slice(0, self.shown);
        self.keepBottom();
    }, vn.speed);
};

// 타이핑 즉시 완료 → 마크다운/지도/수식 렌더 + 상태 DONE
MivisBubble.prototype.finish = function () {
    this.stopTimer();
    this.bubble.classList.remove('typing');
    this.setStatus('done');
    this.shown = this.plain().length;
    this.body.innerHTML = formatMessage(this.full);
    initMapsInElement(this.body);
    // 완료된 긴 답변은 처음부터 읽도록 본문 맨 위로, '더 읽기' 노출 판정.
    this.body.scrollTop = 0;
    this.updateReadMore();
    scrollToBottom();
};

MivisBubble.prototype.stopTimer = function () {
    if (this.timer) { clearInterval(this.timer); this.timer = null; }
};

// 버블이 내부 스크롤 상태면 버블 안을 맨 아래로, 그리고 채팅 전체도 맨 아래로.
MivisBubble.prototype.keepBottom = function () {
    var b = this.body;
    if (b && b.scrollHeight > b.clientHeight + 2) b.scrollTop = b.scrollHeight;
    this.updateReadMore();
    scrollToBottom();
};

// '▼ 더 읽기' 노치: 본문 아래에 안 보이는 내용이 남아있을 때만 노출.
MivisBubble.prototype.updateReadMore = function () {
    if (!this.readMore || !this.body) return;
    var b = this.body;
    var hasMoreBelow = b.scrollHeight - b.scrollTop - b.clientHeight > 6;
    this.bubble.classList.toggle('has-more', hasMoreBelow);
};

// ─── Public API (Python → JS) ────────────────────────────────────────────────

// 모든 Python→JS 렌더 함수는 trailing optional cid 를 받는다(생략 시 활성 세션).
// 버블/스트리밍 상태는 sess(cid)에 격리 → 두 탭이 동시에 흘러도 안 섞임.
window.addUserMessage = function (htmlText, timestamp, cid) {
    var area = chatAreaOf(cid || activeCid());
    var made = createMessageRow('user', htmlText, timestamp);
    area.appendChild(made.row);
    appendLog('user', htmlText);
    scrollToBottom();
    // 새 질문이 시작되면 **이 대화의** 아직 못 붙인 지도는 버린다 — 직전 턴이 중간에 끊겼을 때
    // 그 지도가 엉뚱한 답변에 딸려 붙는 것을 막는다(다른 탭의 지도는 건드리지 않는다).
    sess(cid).pendingRouteMaps = [];
};

// ─── 경로 지도 푸시 (Python → JS) ────────────────────────────────────────────
// 백엔드가 경로를 계산한 순간 좌표를 통째로 보내온다. 답변 본문에 [[ROUTE:id]] 토큰을
// 끼워 넣고 다시 파싱하던 왕복을 없앤 것 — 그 방식은 LLM 이 토큰을 빼먹거나(캐릭터 말투)
// 백엔드의 턴 상태가 어긋나면 조용히 지도가 사라졌다. 이제 텍스트와 무관하다.
//
// 도구 호출은 답변 스트리밍보다 **먼저** 끝나므로 버블이 아직 없다. 큐에 담아 두었다가
// finishStreaming 에서 붙인다.
// 대기열은 **대화별**이다(geo.cid — 그 턴의 대화). 전역 하나였던 동안 탭 A 에서 길찾기가 도는 사이 탭 B 의 답이
// 먼저 끝나면 A 의 경로 카드가 B 답 아래 붙었다(감사).
window.routeMap = function (geo) {
    if (!geo || !geo.origin || !geo.destination) return;
    var s = sess(geo.cid);
    (s.pendingRouteMaps = s.pendingRouteMaps || []).push(geo);
    // 스트리밍이 이미 끝난 뒤 도착했으면(재조회 등) 지금 바로 붙인다.
    if (!s.streamingId && s.activeBubble && s.activeBubble.body) {
        flushRouteMaps(s.activeBubble.body, s);
    }
};

// 그 대화의 대기열에 쌓인 경로 지도를 주어진 컨테이너에 붙인다.
function flushRouteMaps(parent, s) {
    if (!parent || !s || !s.pendingRouteMaps || !s.pendingRouteMaps.length) return;
    var queued = s.pendingRouteMaps;
    s.pendingRouteMaps = [];
    queued.forEach(function (geo) {
        parent.appendChild(buildRouteCard(geo));
    });
    scrollToBottom();
}

// ─── 경로 카드 ──────────────────────────────────────────────────────────────
// 숫자 한 줄로 흘려보내던 것을 카드로 세운다. 길찾기 답변은 '얼마나 · 언제 · 얼마' 를
// 한눈에 비교하는 성격이라, 문장보다 표가 읽기 쉽다.
function fmtDuration(min) {
    min = Math.round(min || 0);
    if (min < 60) return min + '분';
    var h = Math.floor(min / 60), m = min % 60;
    return m ? (h + '시간 ' + m + '분') : (h + '시간');
}

function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
}

// ─── 단계 아이콘 ────────────────────────────────────────────────────────────
// 단계마다 하는 일이 다른데 점이 전부 같으면 문구를 읽어야만 구분된다. 안내 문구가
// 이미 서술적이라('좌회전' · '톨게이트 진입' · '고속도로 출구') 거기서 뽑는다.
// 백엔드 계약을 늘리지 않는 대신, 못 알아본 문구는 기본 점으로 얌전히 떨어진다.
//
// ⚠ 순서가 규칙이다. '왼쪽에 고속도로 출구' 는 '고속도로'·'왼쪽' 둘 다 걸리므로
//   더 구체적인 것(고속도로 출구)을 먼저 둔다. 위에서부터 처음 맞는 것이 이긴다.
var STEP_ICONS = [
    [/^출발/, '●', 'start'],
    [/^목적지|^도착/, '⚑', 'goal'],
    [/톨게이트|요금소|원톨링|하이패스/, '🎫', ''],
    [/고속도로.*출구|고속도로.*나가/, '⤵', ''],
    [/고속도로.*(진입|입구)/, '⤴', ''],
    // ⚠ 고가도로를 지하차도·터널보다 먼저 본다. '수정터널 … 고가도로 진입' 처럼
    //   **지명에 터널이 섞여** 실제 동작(고가도로)을 가로채는 경우가 있다.
    //   반대(고가가 지명에 섞이는 경우)는 훨씬 드물다.
    [/고가도로|고가차도/, '◡', ''],
    [/지하차도|터널/, '◠', ''],
    [/유턴|U턴/i, '↺', ''],
    [/회전교차로|로터리/, '◌', ''],
    [/좌회전/, '↰', ''],
    [/우회전/, '↱', ''],
    [/왼쪽|좌측/, '↖', ''],
    [/오른쪽|우측/, '↗', ''],
    [/직진|\d+시 방향/, '↑', ''],
];

// 대중교통 단계는 이미 문구 앞에 아이콘이 붙어 온다(🚇/🚌/🚶) — 그걸 떼어 아이콘으로 쓴다.
var LEADING_ICON = /^([\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}])\s*/u;

function stepIcon(text) {
    var s = String(text || '');
    var lead = s.match(LEADING_ICON);
    if (lead) return { icon: lead[1], kind: '', text: s.replace(LEADING_ICON, '') };

    for (var i = 0; i < STEP_ICONS.length; i++) {
        if (STEP_ICONS[i][0].test(s)) {
            return { icon: STEP_ICONS[i][1], kind: STEP_ICONS[i][2], text: s };
        }
    }
    return { icon: '·', kind: 'plain', text: s };
}

// 교통 상황 요약: 가장 큰 비중을 한 단어로("원활"/"서행"/"정체").
function trafficWord(traffic) {
    if (!traffic) return null;
    var best = null, bestPct = -1;
    Object.keys(traffic).forEach(function (k) {
        if (k !== '정보없음' && traffic[k] > bestPct) { best = k; bestPct = traffic[k]; }
    });
    return best ? ('교통 ' + best) : null;
}

// 구조화된 단계(kind)별 아이콘. 문구 매칭(stepIcon)보다 우선한다 — 백엔드가 이미
// 무슨 동작인지 알고 보내 주므로 추측할 이유가 없다.
var KIND_ICONS = {
    start: '●', goal: '◎',
    highway: '║', subway: '◉', bus: '▣', walk: '↧',
};

function fmtStepDistance(m) {
    m = m || 0;
    if (!m) return '';
    return m >= 1000 ? (Math.round(m / 1000) + ' km') : (m + ' m');
}

// 목업 형태의 한 줄: [아이콘] 동작(굵게) 부연(흐리게) ............ 거리(오른쪽)
function buildStepRow(r, hidden) {
    var row = el('div', 'rc-step' + (hidden ? ' rc-step-more' : '')
                        + (r.highlight ? ' rc-step-hl' : ''));

    var icon = KIND_ICONS[r.kind];
    if (!icon) icon = stepIcon(r.action || '').icon;   // 구형 경로 대비
    var mark = el('span', 'rc-step-ic rc-ic-' + (r.kind || 'turn'), icon);
    mark.setAttribute('aria-hidden', 'true');
    row.appendChild(mark);

    var body = el('div', 'rc-step-body');
    body.appendChild(el('span', 'rc-step-act', r.action || ''));
    if (r.detail) body.appendChild(el('span', 'rc-step-det', r.detail));
    row.appendChild(body);

    var dist = fmtStepDistance(r.distance_m);
    if (dist) row.appendChild(el('span', 'rc-step-d', dist));
    return row;
}

// 카드 아랫면 액션. 실패해도 카드는 살아 있어야 하므로 각 버튼이 스스로 상태를 말한다.
function buildRouteActions(geo) {
    var bar = el('div', 'rc-actions');

    function act(label, handler) {
        var b = el('button', 'rc-act', label);
        b.type = 'button';
        b.addEventListener('click', function () {
            b.disabled = true;
            Promise.resolve()
                .then(handler)
                .then(function (msg) {
                    if (msg) { b.textContent = msg; }
                    setTimeout(function () { b.textContent = label; b.disabled = false; }, 2200);
                })
                .catch(function () {
                    b.textContent = '실패';
                    setTimeout(function () { b.textContent = label; b.disabled = false; }, 2200);
                });
        });
        bar.appendChild(b);
        return b;
    }

    if (geo.landing_url) {
        act('📍 지도 앱에서 열기', function () {
            if (typeof window.openAgentWebPage !== 'function') throw new Error('no browser');
            window.openAgentWebPage(geo.landing_url);
        });
    }

    act('🏠 출발지를 집으로 고정', function () {
        var api = window.pywebview && window.pywebview.api;
        if (!api || typeof api.set_home_location !== 'function') throw new Error('no api');
        return api.set_home_location(geo.origin.label).then(function (r) {
            if (!r || !r.ok) throw new Error((r && r.reason) || 'fail');
            return '고정됨 ✓';
        });
    });

    act('🔖 기억에 저장', function () {
        var api = window.pywebview && window.pywebview.api;
        if (!api || typeof api.remember_route !== 'function') throw new Error('no api');
        return api.remember_route(geo.route_id).then(function (r) {
            if (!r || !r.ok) throw new Error((r && r.reason) || 'fail');
            return '저장됨 ✓';
        });
    });

    act('🔗 공유', function () {
        var lines = [
            geo.origin.label + ' → ' + geo.destination.label,
            (geo.mode_label || '') + ' · ' + fmtDuration(geo.duration_minutes)
                + ' · ' + geo.distance_km + 'km'
                + (geo.fare ? ' · ' + geo.fare.toLocaleString() + '원' : ''),
        ];
        if (geo.landing_url) lines.push(geo.landing_url);
        return navigator.clipboard.writeText(lines.join('\n')).then(function () {
            return '복사됨 ✓';
        });
    });

    return bar;
}

function buildRouteCard(geo) {
    var card = el('div', 'route-card');
    var mapId = 'route_' + (++state.mapCounter);

    // ── 머리: 교통편 배지 + 출발/도착 ──
    var head = el('div', 'rc-head');
    head.appendChild(el('span', 'rc-mode', geo.mode_label || '경로'));
    if (geo.mode === 'driving' && geo.traffic) {
        head.appendChild(el('span', 'rc-live', '실시간 교통 반영'));
    }
    card.appendChild(head);

    var ends = el('div', 'rc-ends');
    ends.appendChild(el('span', 'rc-dot rc-dot-a'));
    ends.appendChild(el('span', 'rc-end', geo.origin.label));
    ends.appendChild(el('span', 'rc-arrow', '→'));
    ends.appendChild(el('span', 'rc-dot rc-dot-b'));
    ends.appendChild(el('span', 'rc-end rc-end-to', geo.destination.label));
    card.appendChild(ends);

    // ── 큰 숫자 줄 ──
    var stats = el('div', 'rc-stats');
    function stat(value, label) {
        var s = el('div', 'rc-stat');
        s.appendChild(el('div', 'rc-stat-v', value));
        s.appendChild(el('div', 'rc-stat-l', label));
        stats.appendChild(s);
    }
    stat(fmtDuration(geo.duration_minutes), '예상 소요');
    stat(geo.distance_km + 'km', '총 거리');
    if (geo.arrival_time) stat(geo.arrival_time, '도착 예정');
    if (geo.fare) {
        stat(geo.fare.toLocaleString() + '원',
             geo.mode === 'driving' ? '통행료' : '요금');
    }
    if (geo.mode !== 'driving' && geo.transfer_count != null) {
        stat(geo.transfer_count + '회', '환승');
    }
    card.appendChild(stats);

    // ── 칩(교통 상황 / 톨게이트 / 주요 도로) ──
    var chips = el('div', 'rc-chips');
    var tw = trafficWord(geo.traffic);
    if (tw) chips.appendChild(el('span', 'rc-chip rc-chip-ok', tw));
    if (geo.toll_gates) chips.appendChild(el('span', 'rc-chip', '톨게이트 ' + geo.toll_gates));
    (geo.main_roads || []).slice(0, 2).forEach(function (r) {
        chips.appendChild(el('span', 'rc-chip', r[0] + ' 경유'));
    });
    if (geo.buffer_minutes) {
        chips.appendChild(el('span', 'rc-chip', '여유 ' + geo.buffer_minutes + '분 포함'));
    }
    if (chips.children.length) card.appendChild(chips);

    // ── 대안 경로 탭 ──
    var options = [{
        key: 'recommend', label: '추천',
        duration_seconds: (geo.duration_minutes || 0) * 60,
        distance_meters: Math.round((geo.distance_km || 0) * 1000),
        toll: geo.fare || 0, coords: geo.coords,
    }].concat(geo.alternatives || []);

    if (options.length > 1) {
        var tabs = el('div', 'rc-tabs');
        options.forEach(function (opt, i) {
            var t = el('button', 'rc-tab' + (i === 0 ? ' on' : ''));
            t.type = 'button';
            t.appendChild(el('span', 'rc-tab-l', opt.label));
            t.appendChild(el('span', 'rc-tab-v',
                fmtDuration(opt.duration_seconds / 60) + ' · '
                + (opt.distance_meters / 1000).toFixed(0) + 'km'));
            t.addEventListener('click', function () {
                tabs.querySelectorAll('.rc-tab').forEach(function (x) { x.classList.remove('on'); });
                t.classList.add('on');
                // 지도만 갈아 끼운다 — 숫자까지 바꾸면 '추천 기준' 답변 문장과 어긋난다.
                drawRouteMap(mapId, {
                    coords: opt.coords, origin: geo.origin, destination: geo.destination,
                });
            });
            tabs.appendChild(t);
        });
        card.appendChild(tabs);
    }

    // ── 지도 ──
    var box = el('div', 'map-embed route-embed');
    box.id = mapId;
    box.dataset.routeLoaded = '1';   // initMapsInElement 가 다시 가져오지 않도록
    box.appendChild(el('div', 'map-loading', '경로를 불러오는 중...'));
    card.appendChild(box);

    // ── 단계 목록(앞 6줄 + 전체 보기) ──
    var rows = geo.steps_detail || [];
    if (!rows.length) {
        // 구형 경로(네이버 클라이언트 등): 문자열 steps 를 최소 형태로 감싼다.
        rows = (geo.steps || []).map(function (s) {
            var ic = stepIcon(s);
            return { kind: ic.kind || 'turn', action: ic.text, detail: '', distance_m: 0 };
        });
    }
    if (rows.length) {
        var list = el('div', 'rc-steps');
        rows.forEach(function (r, i) {
            list.appendChild(buildStepRow(r, i >= 6));
        });
        card.appendChild(list);

        if (rows.length > 6) {
            var more = el('button', 'rc-more', '전체 ' + rows.length + '단계 보기');
            more.type = 'button';
            more.addEventListener('click', function () {
                var open = list.classList.toggle('all');
                more.textContent = open ? '접기' : ('전체 ' + rows.length + '단계 보기');
            });
            card.appendChild(more);
        }
    }

    // ── 액션 ──
    card.appendChild(buildRouteActions(geo));

    // ── 정확도 안내 ──
    if (geo.origin_estimated) {
        card.appendChild(el('div', 'rc-note',
            '현재 위치는 IP 기반 추정이라 오차가 있을 수 있어요. 출발지를 고정하면 더 정확해집니다.'));
    }

    // 지도는 카드가 DOM 에 붙은 뒤 그린다(fitBounds 가 크기를 필요로 한다).
    requestAnimationFrame(function () { drawRouteMap(mapId, geo); });
    return card;
}

// 복원용 사용자 버블: addUserMessage 와 동일하되 '.history'(흐리게) + 복원 시각.
window.addUserMessageInstant = function (htmlText, timestamp, cid) {
    var area = chatAreaOf(cid || activeCid());
    var made = createMessageRow('user', htmlText, timestamp);
    made.row.classList.add('history');
    area.appendChild(made.row);
    appendLog('user', htmlText);
    scrollToBottom();
};

window.addMivisMessage = function (htmlText, timestamp, cid) {
    // 비스트리밍 1회 응답: 감정 태그 분리 → 새 버블 → 타이핑(긴 내용은 버블 내부 스크롤).
    var s = sess(cid);
    var ex = extractEmotion(htmlText);
    // 이 대화의 답이 흐르는 중이면 그 버블은 건드리지 않는다 — 예전엔 진행 중인 답을 끝난 것으로 굳히고
    // 자기 버블로 바꿔치기해, 이어지는 청크가 방금 온 안내문을 덮어 지웠다(감사). 옆에 따로 즉시 그린다.
    var streaming = !!s.streamingId;
    if (!streaming && s.activeBubble) s.activeBubble.finish();   // 이 세션의 진행 버블 마무리
    var b = new MivisBubble(chatAreaOf(cid || activeCid()));
    if (!streaming) s.activeBubble = b;
    b.streaming = false;
    b.shown = 0;
    b.setFull(ex.text);   // 마크다운 원문(렌더는 finish 가 처리)
    if (streaming) b.finish(); else b.type();
    appendLog('mivis', ex.text);
    if (ex.emotion) setEmotion(ex.emotion, cid);
    tabUnread(cid);
    scrollToBottom();
};

// 복원용: 직전 세션 MIVIS 답변을 타이핑 없이 즉시 렌더(라이브와 동일 마크다운/지도 렌더 = finish()).
window.addMivisMessageInstant = function (htmlText, timestamp, cid) {
    var ex = extractEmotion(htmlText);
    var b = new MivisBubble(chatAreaOf(cid || activeCid()));
    b.streaming = false;
    b.setFull(ex.text);
    b.finish();              // 타이핑 생략, 즉시 마크다운/지도 렌더 + DONE
    b.row.classList.add('history');
    if (timestamp) {
        var tsEl = b.row.querySelector('.timestamp');
        if (tsEl) tsEl.textContent = timestamp;
    }
    sess(cid).activeBubble = null;   // 복원 버블은 활성 버블로 두지 않음
    appendLog('mivis', ex.text);
    scrollToBottom();
};

// 보관소에서 다시 연 대화를 그 pane 에 즉시 렌더. messages=[{role,content,ts}].
// openChatTab 으로 pane 이 만들어진 뒤(=cid 로 chatAreaOf 가 그 pane 을 찾음) 호출해야 한다.
// 멱등: 대상 area 에 이미 내용이 있으면(이미 렌더됨/이미 열린 탭) 중복 렌더하지 않는다.
window.renderRestoredMessages = function (cid, messages) {
    if (!cid || !messages || !messages.length) return;
    var area = chatAreaOf(cid);
    if (area && area.children.length > 0) return;   // 이미 채워진 pane → 중복 방지
    window.addHistoryDivider('── 이전 대화 ──', cid);
    messages.forEach(function (m) {
        if (m.role === 'user') {
            window.addUserMessageInstant(m.content, m.ts || '', cid);
        } else {
            window.addMivisMessageInstant(m.content, m.ts || '', cid);
        }
    });
};

// 복원 블록 위에 '── 이전 대화 ──' 구분선.
window.addHistoryDivider = function (label, cid) {
    var area = chatAreaOf(cid || activeCid());
    if (!area) return;
    var d = document.createElement('div');
    d.className = 'history-divider';
    d.textContent = label || '── 이전 대화 ──';
    area.appendChild(d);
};

// ── 작업 모드: 쓰기 승인 카드 ─────────────────────────────────────────────
// 쓰기 도구가 실행 **직전에** 띄운다(app.request_approval). 누르기 전까지 도구가 멈춰 있고,
// 시간이 지나면 하지 않은 것으로 끝난다. 결말은 approvalResolve 가 알려 준다.
// ⚠ 미리보기는 textContent 로만 넣는다 — 파일 내용이 HTML 로 해석되면 안 된다.
var _approvalCards = {};

function approvalPreview(text) {
    var pre = el('pre', 'ap-preview');
    var isDiff = /^--- /.test(text);
    String(text).split('\n').forEach(function (line, i) {
        if (i) pre.appendChild(document.createTextNode('\n'));
        var cls = '';
        if (isDiff && /^\+(?!\+\+ )/.test(line)) cls = 'ap-add';
        else if (isDiff && /^-(?!-- )/.test(line)) cls = 'ap-del';
        else if (isDiff && /^@@/.test(line)) cls = 'ap-hunk';
        pre.appendChild(cls ? el('span', cls, line) : document.createTextNode(line));
    });
    return pre;
}

window.approvalRequest = function (req) {
    if (!req || !req.id) return;
    var L = req.labels || {};
    var area = chatAreaOf(req.cid || activeCid());
    // 웹 조작·로그인(kind web/login)은 AI 브라우저 탭 위에도 같은 카드를 띄운다 — 그때 사용자는 그 탭을
    // 보고 있다(agent_browser.js). 대화 탭이 없어도 그쪽은 뜬다. 어느 쪽을 눌러도 같은 reply 다.
    var mirrored = false;
    function reply(ok) {
        var api = window.pywebview && window.pywebview.api;
        var c = _approvalCards[req.id];
        if (!api || typeof api.approval_reply !== 'function') {
            if (c) c.status.textContent = '승인 API 준비 중 — 잠시 뒤 다시 눌러 주세요';
            return;
        }
        if (c) {
            c.yes.disabled = c.no.disabled = true;
            c.status.textContent = ok ? '보내는 중…' : '거부 보내는 중…';
        }
        Promise.resolve(api.approval_reply(req.id, ok)).then(function (r) {
            if (c && r && r.ok === false && r.error) c.status.textContent = r.error;
        }).catch(function () { /* 결말은 approvalResolve 가 알려 준다 */ });
    }
    if ((req.kind === 'web' || req.kind === 'login') && typeof window.agentApprovalBanner === 'function') {
        try { mirrored = !!window.agentApprovalBanner(req, reply); } catch (e) { /* noop */ }
    }
    if (!area) return;
    var card = el('div', 'approval-card');
    var head = el('div', 'ap-head');
    head.appendChild(el('span', 'ap-title', req.action || '작업 승인'));
    var timer = el('span', 'ap-timer', '');
    head.appendChild(timer);
    card.appendChild(head);
    card.appendChild(el('div', 'ap-summary', req.summary || ''));
    if (req.preview) card.appendChild(approvalPreview(req.preview));
    if (mirrored) card.appendChild(el('div', 'ap-hint', 'AI 탭 화면 위에도 같은 카드가 떠 있습니다.'));
    var actions = el('div', 'ap-actions');
    var yes = el('button', 'ap-btn ap-yes', L.yes || '승인');
    var no = el('button', 'ap-btn ap-no', L.no || '거부');
    actions.appendChild(yes);
    actions.appendChild(no);
    card.appendChild(actions);
    var status = el('div', 'ap-status', '');
    card.appendChild(status);
    area.appendChild(card);
    scrollToBottom();
    tabUnread(req.cid);

    var left = req.timeout || 120;
    function tick() { timer.textContent = left > 0 ? left + '초' : ''; }
    tick();
    var iv = setInterval(function () { left -= 1; tick(); if (left <= 0) clearInterval(iv); }, 1000);

    yes.addEventListener('click', function () { reply(true); });
    no.addEventListener('click', function () { reply(false); });
    _approvalCards[req.id] = { card: card, yes: yes, no: no, status: status, timer: timer, iv: iv, labels: L };
};

window.approvalResolve = function (r) {
    if (r && typeof window.agentApprovalBannerDone === 'function') {
        try { window.agentApprovalBannerDone(r.id, r.status); } catch (e) { /* noop */ }
    }
    var c = r && _approvalCards[r.id];
    if (!c) return;
    clearInterval(c.iv);
    c.yes.disabled = c.no.disabled = true;
    c.timer.textContent = '';
    c.status.textContent = (c.labels && c.labels[r.status]) || ({ approved: '승인됨', denied: '거부됨',
                              expired: '시간 초과 — 하지 않았습니다' })[r.status] || r.status;
    c.card.classList.add('ap-' + r.status);
    delete _approvalCards[r.id];
};

// 탭 상태 점(FR-TAB-02) — shell.js 가 제공. 없으면 조용히 넘어간다.
function tabBusy(cid, on) {
    if (window.__mivisTabBusy) { try { window.__mivisTabBusy(cid, on); } catch (e) { /* noop */ } }
}
function tabUnread(cid) {
    if (window.__mivisTabUnread) { try { window.__mivisTabUnread(cid); } catch (e) { /* noop */ } }
}

window.startMivisStreaming = function (messageId, cid) {
    var s = sess(cid);
    tabBusy(cid, true);
    s.streamingId = messageId;
    s.streamingBuffer = '';
    if (s.activeBubble) s.activeBubble.finish();
    var b = new MivisBubble(chatAreaOf(cid || activeCid()));
    b.streaming = true;
    b.setStatus('thinking');   // 첫 청크 전엔 생각 중
    s.activeBubble = b;
};

window.appendToStreaming = function (messageId, chunk, cid) {
    var s = sess(cid);
    if (s.streamingId !== messageId) return;
    s.streamingBuffer += chunk;
    var b = s.activeBubble;
    if (!b) return;
    // 끝에 걸친 감정 태그(부분 포함)만 가린 마크다운 원문을 버블에 누적.
    b.setFull(stripPartialEmotionTag(s.streamingBuffer));
    if (!b.timer) b.type();   // 타이머가 멈춰 있으면(따라잡음) 이어서 가동
};

window.finishStreaming = function (messageId, cid) {
    var s = sess(cid);
    if (s.streamingId !== messageId) return;
    var b = s.activeBubble;
    var ex = extractEmotion(s.streamingBuffer);
    if (b) {
        b.streaming = false;
        b.setFull(ex.text);   // 마크다운 원문(태그 제거)
        b.finish();           // 전체 즉시 표시 + 마크다운 렌더
        appendLog('mivis', ex.text);   // 로그엔 전문 기록
        // 이번 턴에 계산된 경로가 있으면 답변 아래에 지도를 붙인다.
        flushRouteMaps(b.body, s);
    }
    if (ex.emotion) setEmotion(ex.emotion, cid);
    s.streamingId = null;
    s.streamingBuffer = '';
    s.activeBubble = null;
    tabBusy(cid, false);
    tabUnread(cid);     // 비활성 탭이면 미확인 표시 (활성 탭이면 shell.js 가 무시)
};

window.setThinking = function (isThinking) {
    state.isThinking = isThinking;
    var indicator = document.getElementById('thinking-indicator');
    var sendBtn = document.getElementById('send-btn');
    var dot = document.getElementById('status-dot');
    var statusText = document.getElementById('status-text');

    if (isThinking) {
        if (indicator) indicator.classList.remove('hidden');
        if (sendBtn) sendBtn.disabled = true;
        document.body.classList.add('thinking');
        if (dot) dot.className = 'dot-thinking';
        if (statusText) statusText.textContent = 'THINKING...';
        scrollToBottom();
    } else {
        if (indicator) indicator.classList.add('hidden');
        if (sendBtn) sendBtn.disabled = false;
        document.body.classList.remove('thinking');
        if (!state.isListening) {
            if (dot) dot.className = 'dot-online';
            if (statusText) statusText.textContent = 'ONLINE';
        }
    }
};

window.setListening = function (isListening) {
    state.isListening = isListening;
    var btn = document.getElementById('btn-voice');     // 헤더 툴바 버튼
    var label = document.getElementById('voice-label');

    if (isListening) {
        if (btn) btn.classList.add('listening');
        if (label) label.textContent = '음성 인식 중지';
        document.getElementById('status-dot').className = 'dot-listening';
        document.getElementById('status-text').textContent = '음성 인식 중...';
    } else {
        if (btn) btn.classList.remove('listening');
        if (label) label.textContent = '음성 인식 시작';
        if (!state.isThinking) {
            document.getElementById('status-dot').className = 'dot-online';
            document.getElementById('status-text').textContent = 'ONLINE';
        }
    }
};

window.clearConversation = function (cid) {
    // 해당(없으면 활성) 세션의 진행 버블 타이머·speaking 정리 후 그 세션 영역만 비운다.
    var s = sess(cid);
    if (s.activeBubble) s.activeBubble.dispose();
    s.activeBubble = null;
    s.streamingId = null;
    s.streamingBuffer = '';
    document.body.classList.remove('speaking');
    var area = chatAreaOf(cid || activeCid());
    if (area) area.innerHTML = '';
    tabBusy(cid, false);
    if (window.__mivisClearLiveLog) window.__mivisClearLiveLog();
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

// ─── 입력창에 프로그램으로 글을 넣는 유일한 통로 ─────────────────────────────
//
// 기억 카드의 '대화에 넣기', 빠른 작업 상용구가 여기를 지난다.
// **직접 input.value = ... 하지 말 것.** 이 함수가 감당하는 네 가지가 있고,
// 하나만 빠져도 증상이 제각각으로 나타난다.
//
//  1) 한글 조합 중 대입 금지.
//     조합 중(compositionstart~end)에 value 를 갈아치우면 IME 가 들고 있던 미완성
//     음절이 갈 곳을 잃어 입력이 stuck 된다. 확정될 때까지 미룬다. 조합을 Esc 로
//     포기하면 compositionend 가 안 오는 경우가 있어 타임아웃 백스톱을 함께 둔다.
//     (이 저장소의 기존 IME 방어는 전부 '키/blur 를 가로챌 때' 용이다 —
//      '프로그램이 value 를 덮어쓸 때' 방어는 여기가 처음이다.)
//  2) 입력창이 안 보이는 상태. 지식/작업실/도구 뷰에서는 #input-area 가 display:none 이고,
//     display:none 요소의 focus() 는 무동작이다 — 글자만 조용히 쌓이고 사용자는 모른다.
//     그래서 대화 뷰로 먼저 돌려놓는다. 아예 입력창이 없는 상태(비채팅 pane·EDU)는 거절한다.
//  3) 이어 붙이기가 기본. 사용자가 치던 문장을 말없이 날리지 않는다.
//     통째로 갈아 끼우려면 {replace:true} 를 명시해야 한다.
//  4) autoResize + 커서 끝. 프로그램 대입은 input 이벤트를 안 띄우므로
//     인라인 oninput="autoResize(this)" 가 돌지 않아 한 줄로 눌린 채 남는다.
//
// 반환값은 **실제로 넣었는가** 다. false 면 부르는 쪽이 사용자에게 알려야 한다.
(function () {
    var composing = false, pending = null, backstop = 0;

    function flush() {
        if (backstop) { clearTimeout(backstop); backstop = 0; }
        var fn = pending; pending = null; composing = false;
        if (fn) { try { fn(); } catch (e) { /* noop */ } }
    }
    function bindIme(input) {
        if (input.__mivisImeBound) return;
        input.__mivisImeBound = true;
        input.addEventListener('compositionstart', function () { composing = true; });
        input.addEventListener('compositionend', function () { composing = false; flush(); });
    }

    window.insertIntoChatInput = function (text, opts) {
        text = String(text == null ? '' : text).trim();
        if (!text) return false;
        opts = opts || {};

        // (2) 입력창이 아예 없는 화면 — 넣어 봐야 보이지 않는다.
        if (document.body.classList.contains('pane-no-input')) return false;
        if (document.body.classList.contains('mode-edu')) return false;
        if (document.body.getAttribute('data-cview') !== 'chat' && window.setChatView) {
            window.setChatView('chat');
        }
        var input = document.getElementById('chat-input');
        if (!input || input.disabled) return false;
        bindIme(input);

        var put = function () {
            var cur = input.value;
            // (3) 비어 있으면 그대로, 아니면 줄바꿈으로 잇는다.
            input.value = (opts.replace || !cur.trim())
                ? text
                : (cur.replace(/\s+$/, '') + '\n' + text);
            if (window.autoResize) window.autoResize(input);       // (4)
            try { input.focus({ preventScroll: true }); } catch (e) { input.focus(); }
            var end = input.value.length;
            try { input.setSelectionRange(end, end); } catch (e) { /* noop */ }
        };

        if (composing) {                                            // (1)
            pending = put;
            if (backstop) clearTimeout(backstop);
            backstop = setTimeout(flush, 400);
            return true;
        }
        put();
        return true;
    };
})();

// ─── 입력 핸들러 ────────────────────────────────────────────────────────────
window.handleSend = function () {
    if (state.isThinking) return;
    var input = document.getElementById('chat-input');
    var text = input.value.trim();
    if (!text) return;

    input.value = '';
    autoResize(input);

    // 활성 세션(탭)에 메시지를 귀속 — 백엔드가 그 세션 belief/history 로 라우팅.
    var cid = activeCid();
    window.pywebview.api.on_send_message(text, cid === MAIN_CID ? null : cid);
};

window.handleInputKeydown = function (event) {
    // 한글 IME 조합 중 Enter 는 '글자 확정'용 — 이때 전송하면 조합이 깨지고 입력이 씹힌다.
    // isComposing / keyCode 229(조합중 표준값) 면 전송하지 않고 IME 에 양보.
    if (event.isComposing || event.keyCode === 229) return;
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
    // 툴바 🧠 — 활성 세션 기준 BDI 탭(=현재 포그라운드 탭). 무대 버튼과 동일하게 cid 전달.
    handleStageBdi();
};

// 무대(채팅 화면) 우측 상단 🧠 BDI 버튼 — 이 탭(세션)의 BDI 를 연다.
// 복제 pane 에서도 인라인 onclick 으로 그대로 호출되며, activeCid()가 그 pane 을 가리킨다.
// MAIN_CID('main')는 백엔드 기본 cid 와 다르므로 null 로 보내 활성 세션을 쓰게 한다(handleSend 와 동일 규약).
window.handleStageBdi = function () {
    if (!window.openBdiTab) {
        try { console.warn('[bdi] BDI 탭 미준비 — bdi_tab.js 로드 확인'); } catch (e) { /* noop */ }
        return;
    }
    var cid = activeCid();
    window.openBdiTab(cid === MAIN_CID ? null : cid);
};

window.handleSettings = function () {
    // 설정은 메인 UI 의 HTML 탭으로 연다(settings_tab.js). 레거시 Tkinter 창은 완전 대체됨.
    // 탭 인프라가 없으면(로드 실패 등) Tkinter 창을 띄우지 않고 경고만 남긴다.
    if (window.openSettingsTab) {
        window.openSettingsTab();
    } else {
        try { console.warn('[settings] 설정 탭 미준비 — settings_tab.js 로드 확인'); } catch (e) { /* noop */ }
    }
};

window.handleExit = function () {
    if (!confirm('MIVIS를 완전히 종료하시겠습니까?')) return;
    window.pywebview.api.on_exit();
};

// ─── 모드 토글 (Main Chat / EDU Chat) ───────────────────────────────────
// 양쪽 모두 DOM/iframe 콘텐츠를 그대로 두고 CSS class 만 토글하므로
// 전환 시 어느 쪽도 초기화되지 않는다 (유휴 상태로 유지).
window._mivisMode = 'main';
const EDU_BASE = 'http://127.0.0.1:8000';

window.setMode = function (mode) {
    if (mode !== 'main' && mode !== 'edu') return;
    if (mode === window._mivisMode) return;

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

    window._mivisMode = mode;
    // 집중 모드는 학습 모드(iframe)에서 걸리면 안 된다 — 모드가 바뀌면 다시 판정한다. 예전엔 집중 모드에서
    // '학습'을 누르면 EDU iframe 이 창 전체로 늘어났다(감사).
    if (window.MivisFocus && window.MivisFocus.reapply) window.MivisFocus.reapply();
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
