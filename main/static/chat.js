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
        avatar.textContent = 'J';
        row.appendChild(avatar);
    }

    // 버블 래퍼
    var wrap = document.createElement('div');
    wrap.className = 'bubble-wrap';

    var bubble = document.createElement('div');
    bubble.className = 'bubble ' + (isUser ? 'user-bubble' : 'jarvis-bubble');

    var timestamp = document.createElement('div');
    timestamp.className = 'timestamp';
    timestamp.textContent = ts || getTimestamp();

    var result = { row: row, bubble: bubble };

    if (isUser) {
        bubble.innerHTML = htmlContent;
    } else {
        // JARVIS 버블: 본문(.page-body) + 페이지 푸터(.bubble-page)
        var body = document.createElement('div');
        body.className = 'page-body';
        body.innerHTML = htmlContent || '';
        bubble.appendChild(body);

        var footer = document.createElement('div');
        footer.className = 'bubble-page is-hidden';
        var count = document.createElement('span');
        count.className = 'page-count';
        var prev = document.createElement('button');
        prev.type = 'button';
        prev.textContent = '▲ 이전';
        var next = document.createElement('button');
        next.type = 'button';
        next.textContent = '▼ 계속 보기';
        footer.appendChild(count);
        footer.appendChild(prev);
        footer.appendChild(next);
        bubble.appendChild(footer);

        result.body = body;
        result.footer = footer;
        result.countEl = count;
        result.prevBtn = prev;
        result.nextBtn = next;
    }

    wrap.appendChild(bubble);
    wrap.appendChild(timestamp);
    row.appendChild(wrap);

    return result;
}

function scrollToBottom() {
    // 스크롤 컨테이너는 #chat-scroll (버블 무대). 구버전 호환으로 #chat-area 도 시도.
    var area = document.getElementById('chat-scroll') || document.getElementById('chat-area');
    if (area) area.scrollTop = area.scrollHeight;
}

// ═══════════════ 말풍선 채팅 + 페이지 분할 (BlueArchive) ═══════════════
// Python → JS 계약(addUserMessage/addJarvisMessage/스트리밍)은 그대로 두고,
// 출력을 "왼쪽 말풍선 채팅 + 우측 캐릭터"로 바꾼다. 긴 JARVIS 응답은 버블
// 안에서 페이지로 나누어 보여준다(타자기 효과 + "1/3" + 계속 보기/이전).

var vn = {
    name: 'JARVIS',          // 화자명
    speed: 22,               // 타자기 글자당 ms (작을수록 빠름)
    pageBudget: 230,         // 한 페이지 최대 평문 글자 수(대략)
    active: null,            // 현재 타이핑 중인 JARVIS 버블 컨트롤러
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

// ── 페이지 분할 ────────────────────────────────────────────────
// 평문을 문단/문장 경계 기준으로 budget 글자 이하의 페이지 배열로 나눈다.
// 짧으면 [원문] 한 페이지. 한글 중간 끊김을 피하려고 경계 우선 분할.
function paginate(plain, budget) {
    plain = (plain || '').trim();
    if (!plain) return [''];
    budget = budget || vn.pageBudget;
    if (plain.length <= budget) return [plain];

    // 1차: 빈 줄(문단) 단위로 모으되, 한 문단이 budget 초과면 문장/길이로 재분할
    var paras = plain.split(/\n{2,}/);
    var units = [];
    paras.forEach(function (p) {
        p = p.trim();
        if (!p) return;
        if (p.length <= budget) { units.push(p); return; }
        // 문장 경계(。.!?…\n 뒤 공백/끝)로 자르기
        var sentences = p.match(/[^.!?。…\n]+[.!?。…]?\s*|\n+/g) || [p];
        var buf = '';
        sentences.forEach(function (s) {
            if ((buf + s).length > budget && buf) { units.push(buf.trim()); buf = ''; }
            if (s.length > budget) {
                // 한 문장이 너무 길면 글자 단위로 강제 분할
                if (buf) { units.push(buf.trim()); buf = ''; }
                for (var i = 0; i < s.length; i += budget) units.push(s.slice(i, i + budget).trim());
            } else {
                buf += s;
            }
        });
        if (buf.trim()) units.push(buf.trim());
    });

    // 2차: 인접 units 를 budget 안에서 합쳐 페이지 수 최소화
    var pages = [];
    var cur = '';
    units.forEach(function (u) {
        if (!cur) { cur = u; return; }
        if ((cur + '\n\n' + u).length <= budget) cur += '\n\n' + u;
        else { pages.push(cur); cur = u; }
    });
    if (cur) pages.push(cur);
    return pages.length ? pages : [plain];
}

// ── JARVIS 버블 컨트롤러 ────────────────────────────────────────
// 하나의 JARVIS 응답 = 하나의 버블. 긴 응답이면 pages[] 를 가지고
// 현재 페이지만 타자기로 보여주며 하단 푸터(1/3 + 계속/이전)로 넘긴다.
function JarvisBubble() {
    var made = createMessageRow('jarvis', '', getTimestamp());
    this.row = made.row;
    this.bubble = made.bubble;
    this.body = made.body;        // .page-body (타이핑 대상)
    this.footer = made.footer;    // .bubble-page
    this.countEl = made.countEl;
    this.prevBtn = made.prevBtn;
    this.nextBtn = made.nextBtn;
    this.pages = [''];
    this.cur = 0;
    this.full = '';               // 전체 평문(로그/페이지 재계산용)
    this.timer = null;
    this.shown = 0;
    this.typedPage = -1;          // 마지막으로 타이핑 시작한 페이지(전환 감지용)
    this.streaming = false;
    document.getElementById('chat-area').appendChild(this.row);
    var self = this;
    this.prevBtn.onclick = function () { self.go(self.cur - 1); };
    this.nextBtn.onclick = function () { self.go(self.cur + 1); };
}

// 전체 마크다운 텍스트를 설정하고(스트리밍 중간/완료) 페이지 재분할.
// pages[] 는 '마크다운 원문' 조각을 담는다(완료 시 formatMessage 로 렌더하기 위함).
// 타자기는 각 페이지의 평문(toPlainTextFast)을 사용한다.
JarvisBubble.prototype.setFull = function (mdText, repaginate) {
    this.full = mdText;
    if (repaginate) {
        this.pages = paginate(mdText, vn.pageBudget);
        // 스트리밍 중에는 항상 마지막 페이지를 따라가도록(새 내용이 보이게)
        if (this.streaming) this.cur = this.pages.length - 1;
        else if (this.cur >= this.pages.length) this.cur = this.pages.length - 1;
        if (this.cur < 0) this.cur = 0;
    }
};

// 현재 페이지의 평문(타자기 대상) — 마크다운 마커 제거.
JarvisBubble.prototype.pagePlain = function () {
    return toPlainTextFast(this.pages[this.cur] || '');
};

// 현재 페이지를 타자기로 표시 (평문)
JarvisBubble.prototype.typeCurrent = function () {
    var self = this;
    var target = this.pagePlain();
    this.stopTimer();
    this.bubble.classList.add('typing');
    // 페이지가 바뀌었으면 그 페이지를 처음부터 타이핑(이전 페이지 진행도 무효).
    // 같은 페이지에서 내용만 늘어난 경우(스트리밍)는 shown 을 이어간다.
    if (this.typedPage !== this.cur) { this.shown = 0; this.typedPage = this.cur; }
    if (this.shown > target.length) this.shown = 0;
    this.updateFooter();
    this.timer = setInterval(function () {
        target = self.pagePlain();   // 스트리밍으로 같은 페이지가 길어질 수 있어 매번 갱신
        if (self.shown >= target.length) { self.stopTimer(); return; }
        self.shown++;
        self.body.textContent = target.slice(0, self.shown);
        scrollToBottom();
    }, vn.speed);
};

// 타이핑 즉시 완료(현재 페이지 전체 표시) — 마크다운/지도/수식 렌더
JarvisBubble.prototype.finishCurrent = function () {
    this.stopTimer();
    this.bubble.classList.remove('typing');
    this.shown = this.pagePlain().length;
    this.typedPage = this.cur;
    // 페이지 마크다운을 HTML 로 렌더(완료 시점)
    this.body.innerHTML = formatMessage(this.pages[this.cur] || '');
    initMapsInElement(this.body);
    this.updateFooter();
    scrollToBottom();
};

JarvisBubble.prototype.stopTimer = function () {
    if (this.timer) { clearInterval(this.timer); this.timer = null; }
};

// 페이지 이동 (경계 검증)
JarvisBubble.prototype.go = function (n) {
    if (n < 0 || n >= this.pages.length) return;
    this.cur = n;
    this.shown = 0;
    this.finishCurrent();   // 페이지 전환은 즉시 표시(타이핑 생략)
};

// 푸터(1/N + 버튼) 갱신
JarvisBubble.prototype.updateFooter = function () {
    var total = this.pages.length;
    if (total <= 1) { this.footer.classList.add('is-hidden'); return; }
    this.footer.classList.remove('is-hidden');
    this.countEl.textContent = (this.cur + 1) + ' / ' + total;
    this.prevBtn.disabled = (this.cur === 0);
    this.nextBtn.disabled = (this.cur >= total - 1);
    this.prevBtn.classList.toggle('is-hidden', this.cur === 0);
    this.nextBtn.textContent = (this.cur >= total - 1) ? '끝' : '▼ 계속 보기';
};

// ─── Public API (Python → JS) ────────────────────────────────────────────────

window.addUserMessage = function (htmlText, timestamp) {
    // 사용자 발화는 우측 정렬 말풍선으로 추가하고 로그에도 남긴다.
    var made = createMessageRow('user', htmlText, timestamp);
    document.getElementById('chat-area').appendChild(made.row);
    appendLog('user', htmlText);
    scrollToBottom();
};

window.addJarvisMessage = function (htmlText, timestamp) {
    // 비스트리밍 1회 응답: 감정 태그 분리 → 새 버블 → 페이지 분할 → 1페이지 타이핑.
    var ex = extractEmotion(htmlText);
    if (vn.active) vn.active.finishCurrent();   // 진행 중 버블이 있으면 마무리
    var b = new JarvisBubble();
    vn.active = b;
    b.streaming = false;
    b.setFull(ex.text, true);   // 마크다운 원문 전달(렌더는 finishCurrent 가 처리)
    b.cur = 0;
    b.shown = 0;
    b.typeCurrent();
    appendLog('jarvis', ex.text);
    if (ex.emotion) setEmotion(ex.emotion);
    scrollToBottom();
};

window.startJarvisStreaming = function (messageId) {
    state.streamingId = messageId;
    state.streamingBuffer = '';
    if (vn.active) vn.active.finishCurrent();
    var b = new JarvisBubble();
    b.streaming = true;
    vn.active = b;
    state.streamingBubble = b;            // (호환 필드: 이제 버블 컨트롤러)
};

window.appendToStreaming = function (messageId, chunk) {
    if (state.streamingId !== messageId) return;
    state.streamingBuffer += chunk;
    var b = state.streamingBubble;
    if (!b) return;
    // 끝에 걸친 감정 태그(부분 포함)만 가린 마크다운 원문으로 페이지 재분할.
    // 평문화/타이핑은 typeCurrent→pagePlain(toPlainTextFast)이 담당(매 청크 전체 marked 파싱 회피).
    var visible = stripPartialEmotionTag(state.streamingBuffer);
    var oldPage = b.cur;
    b.setFull(visible, true);   // streaming 중이면 cur 가 마지막 페이지로 점프할 수 있음
    if (b.cur !== oldPage) {
        // 페이지가 새로 생겨 점프 → 도는 타이머의 target 클로저가 옛 페이지를
        //  가리키므로 반드시 멈추고 새 페이지로 재시작한다.
        b.stopTimer();
        b.typeCurrent();
    } else if (!b.timer) {
        // 같은 페이지에 새 글자가 추가됨 → 타이머가 멈춰 있으면 이어서 가동
        b.typeCurrent();
    }
};

window.finishStreaming = function (messageId) {
    if (state.streamingId !== messageId) return;
    var b = state.streamingBubble;
    var ex = extractEmotion(state.streamingBuffer);
    if (b) {
        b.streaming = false;
        b.setFull(ex.text, true);   // 마크다운 원문(태그 제거)
        // 스트리밍 중 따라가던 마지막 페이지를 그대로 마무리 표시(setFull 이 cur 클램프).
        // 사용자는 '이전' 버튼으로 1페이지부터 다시 볼 수 있다.
        b.finishCurrent();
        // 로그엔 전문(태그 제거) 기록
        appendLog('jarvis', ex.text);
    }
    if (ex.emotion) setEmotion(ex.emotion);
    state.streamingId = null;
    state.streamingBuffer = '';
    state.streamingBubble = null;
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
    var mic = document.getElementById('mic-btn');        // 입력바 마이크 버튼

    if (isListening) {
        if (btn) btn.classList.add('listening');
        if (label) label.textContent = '음성 인식 중지';
        if (mic) mic.classList.add('listening');
        document.getElementById('status-dot').className = 'dot-listening';
        document.getElementById('status-text').textContent = '음성 인식 중...';
    } else {
        if (btn) btn.classList.remove('listening');
        if (label) label.textContent = '음성 인식 시작';
        if (mic) mic.classList.remove('listening');
        if (!state.isThinking) {
            document.getElementById('status-dot').className = 'dot-online';
            document.getElementById('status-text').textContent = 'ONLINE';
        }
    }
};

window.clearConversation = function () {
    if (vn.active) { vn.active.stopTimer(); vn.active = null; }
    var chatArea = document.getElementById('chat-area');
    if (chatArea) chatArea.innerHTML = '';
    var logBody = document.getElementById('vn-log-body');
    if (logBody) logBody.innerHTML = '';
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
