/**
 * MIVIS — UI 리모컨. 대화로 시키면 AI 가 **정해진 동작만** 화면에서 한다(agent_tools 원칙 3-e).
 *
 * 왜 '보고 누르기'가 아니라 동작표인가 — MIVIS 화면에는 AI 가 누르면 안 되는 것이 있다.
 *   승인 카드(자기 승인 = 사람 확인이 사라진다) · 터미널 탭과 VS Code(명령 실행) ·
 *   파일 편집기(작업 폴더 밖 저장) · 설정 저장과 키 칸(자기 권한 넓히기). 화면 전체를 누를 수 있게
 *   하면 '실행 함수는 등록하지 않는다'는 원칙이 화면을 통해 우회된다. 그래서 여기엔 클릭·입력이
 *   없다. 열고, 바꾸고, 보여 줄 뿐이다 — 위험한 곳은 **열어 보여 주기까지만**.
 *
 * 백엔드(agent_tools._register_ui_remote_tools)가 request 로 부른다:
 *   mivisRemote(action, args) → JSON 문자열 {ok, …} | {ok:false, error}
 *   action: state · open · tab · music · mode
 */
'use strict';

(function () {
    function $(id) { return document.getElementById(id); }
    function ok(extra) { return JSON.stringify(Object.assign({ ok: true }, extra || {})); }
    function fail(msg) { return JSON.stringify({ ok: false, error: msg }); }
    function pause(ms) { return new Promise(function (z) { setTimeout(z, ms); }); }

    // pane id → 종류. shell.js iconForPane 과 같은 규칙.
    function kindOf(pid) {
        if (!pid) return 'other';
        if (pid === 'pane-shell' || pid.indexOf('pane-chat-') === 0) return 'chat';
        if (pid.indexOf('pane-call') === 0) return 'call';
        var table = [['pane-settings', 'settings'], ['pane-bdi', 'bdi'], ['pane-char-create', 'character'],
                     ['pane-browser', 'browser'], ['pane-term', 'terminal'], ['pane-media', 'media'],
                     ['pane-agent', 'ai'], ['pane-user', 'web'], ['pane-health', 'health'], ['pane-pdfs', 'pdf'],
                     ['pane-files', 'files']];
        for (var i = 0; i < table.length; i++) if (pid.indexOf(table[i][0]) === 0) return table[i][1];
        return 'other';
    }
    // 닫아도 되는 종류. 대화·통화는 대화가 사라지고, 설정·캐릭터는 고치던 내용이 사라진다 — 닫지 않는다.
    var CLOSABLE = { browser: 1, terminal: 1, media: 1, ai: 1, web: 1, health: 1, bdi: 1, pdf: 1, files: 1 };

    function tabs() {
        var out = [], bar = $('shell-tabs');
        if (!bar) return out;
        Array.prototype.forEach.call(bar.querySelectorAll('.shell-tab'), function (t, i) {
            var pid = t.dataset.pane || '';
            if (!pid || !$(pid)) return;
            var lbl = t.querySelector('.tab-label');
            var label = String((lbl ? lbl.textContent : t.textContent) || '').replace(/[×\s]+$/, '').trim();
            out.push({ n: out.length + 1, label: label.slice(0, 60), kind: kindOf(pid), pane: pid,
                       active: t.classList.contains('active') });
        });
        return out;
    }

    function findTab(which) {
        var list = tabs(), w = String(which == null ? '' : which).trim();
        if (!w) return null;
        if (/^\d+$/.test(w)) return list[Number(w) - 1] || null;
        var lw = w.toLowerCase();
        return list.filter(function (t) { return t.label.toLowerCase() === lw; })[0]
            || list.filter(function (t) { return t.label.toLowerCase().indexOf(lw) >= 0; })[0]
            || list.filter(function (t) { return t.kind === lw; })[0] || null;
    }

    function music() {
        var y = window.MivisYTM, s = (y && y.state && y.state()) || {};
        return { up: !!(y && y.isUp && y.isUp()), playing: !!(s.ok && !s.paused), muted: !!s.muted,
                 title: s.title || '', artist: s.artist || '',
                 volume: window.MivisAudio && window.MivisAudio.master ? Math.round(window.MivisAudio.master() * 100) : null };
    }

    // ── 설정의 칸 ─────────────────────────────────────────────────────────
    // 이름 → 그 칸의 제목 글자(index.html settings-section-title). 펼치기만 한다 — 값은 건드리지 않는다.
    var SETTINGS_SECTIONS = {
        '캐릭터': '캐릭터', 'llm': 'LLM', '대화 ai': 'LLM', '사용자 정보': '사용자 정보', '사용자': '사용자 정보',
        '아침 브리핑': '아침 브리핑', '브리핑': '아침 브리핑', '상태 점검': '상태 점검', '점검': '상태 점검',
        '캘린더': '캘린더', '폰 연결': '폰 연결', '폰': '폰 연결', '위치': '위치 · 길찾기', '길찾기': '위치 · 길찾기',
        'ui': 'UI', '화면': 'UI', 'ai 파일 접근': 'AI 파일 접근', '파일 접근': 'AI 파일 접근',
        'ai 웹 작업': 'AI 웹 작업', '웹 작업': 'AI 웹 작업', '로그인': 'AI 웹 작업',
        '기기': '기기', '와이파이': '기기', 'wi-fi': '기기', '블루투스': '기기', '배터리': '기기', '밝기': '기기'
    };
    function revealSettings(section) {
        var title = SETTINGS_SECTIONS[String(section || '').trim().toLowerCase()];
        if (!section) return Promise.resolve({ section: '' });
        if (!title) return Promise.resolve({ section: '', note: '그런 칸이 없어 설정 첫 화면을 열었습니다' });
        var pane = $('pane-settings');
        var hit = null;
        if (pane) {
            Array.prototype.forEach.call(pane.querySelectorAll('.settings-section-title'), function (t) {
                if (!hit && t.textContent.trim() === title) hit = t;
            });
        }
        if (!hit) return Promise.resolve({ section: '', note: '그 칸을 찾지 못했습니다' });
        var head = hit.closest('.settings-acc-head');
        if (head && head.getAttribute('aria-expanded') !== 'true') head.click();   // 펼치기(상태 점검은 이때 점검)
        return pause(80).then(function () {
            (head || hit).scrollIntoView({ block: 'start', behavior: 'smooth' });
            return { section: title };
        });
    }

    // ── 열기 ─────────────────────────────────────────────────────────────
    // 앱 타일(apps.js)은 launchApp 으로 — 사용 기록·폴백이 같이 돈다. 사용자 브라우저(persist:
    // mivis-browser)에 **임의 주소**는 열지 않는다: 사용자의 로그인으로 GET 한 번이 '행동'이 되는
    // 사이트가 있다(페이지 글이 시킨 주소일 수도 있다). 임의 주소는 AI 탭(open_web_page)으로.
    var OPEN = {
        settings: function (a) {
            if (typeof window.handleSettings !== 'function') return Promise.reject(new Error('설정 화면이 없습니다'));
            window.handleSettings();
            return pause(250).then(function () { return revealSettings(a.section); });
        },
        history: function () { return call(typeof window.openHistory === 'function' ? 'openHistory' : 'openArchive'); },
        health: function () { return call('openHealth'); },
        bdi: function () { return call('handleBdi'); },
        character: function () { return call('handleCharacterCreate'); },
        vscode: function () { return app('vscode'); },
        terminal: function () { return app('terminal'); },
        // 파일 탭 — 열어 보이기만. 그 안의 이름 바꾸기·옮기기·휴지통은 사람이 누른다(여기엔 클릭이 없다).
        files: function () { return app('files'); },
        ytmusic: function () { return app('ytmusic'); },
        youtube: function () { return app('youtube'); },
        discord: function () { return app('discord'); },
        chrome: function () { return app('chrome'); },
        new_chat: function () {
            var b = $('btn-new-chat');
            if (!b) return Promise.reject(new Error('새 대화 버튼이 없습니다'));
            var before = tabs().length;
            b.click();
            // 버튼은 눌렸어도 백엔드가 대화를 못 만들면 탭이 안 생긴다 — 눌렀다고 '열었다'고 하지 않는다.
            var t0 = Date.now();
            return (function wait() {
                if (tabs().length > before) return Promise.resolve({});
                if (Date.now() - t0 > 2500) return Promise.reject(new Error('새 대화를 만들지 못했습니다'));
                return pause(150).then(wait);
            })();
        },
        ai_tab: function () {
            var t = tabs().filter(function (x) { return x.kind === 'ai'; })[0];
            if (!t) return Promise.reject(new Error('AI 탭이 아직 없습니다 — 웹 작업을 시키면 생깁니다'));
            window.activatePane(t.pane);
            return Promise.resolve({});
        }
    };
    function call(fn) {
        if (typeof window[fn] !== 'function') return Promise.reject(new Error('이 화면에는 그 기능이 없습니다(' + fn + ')'));
        window[fn]();
        return pause(250).then(function () { return {}; });
    }
    function app(id) {
        if (typeof window.launchApp !== 'function') return Promise.reject(new Error('앱 실행기가 없습니다'));
        window.launchApp(id);
        return pause(400).then(function () { return {}; });
    }

    // ── 음악(YT Music 배경 플레이어) ─────────────────────────────────────
    function doMusic(a) {
        var y = window.MivisYTM, act = String(a.action || '').toLowerCase();
        if (act === 'volume') {
            if (!window.MivisAudio || !window.MivisAudio.setMaster) return Promise.reject(new Error('음량 조절기가 없습니다'));
            var v = Math.max(0, Math.min(100, Number(a.value)));
            if (!isFinite(v)) return Promise.reject(new Error('음량은 0~100'));
            window.MivisAudio.setMaster(v / 100, true);
            return Promise.resolve({});
        }
        if (!y) return Promise.reject(new Error('음악 플레이어가 없습니다'));
        if (!y.isUp() && act !== 'play') return Promise.reject(new Error('음악 플레이어가 꺼져 있습니다 — 먼저 재생하세요'));
        var fn = { play: y.play, pause: y.pause, next: y.next, prev: y.prev }[act];
        if (act === 'mute' || act === 'unmute') { y.mute(act === 'mute'); return Promise.resolve({}); }
        if (!fn) return Promise.reject(new Error('모르는 음악 동작: ' + act));
        var go = (act === 'play' && !y.isUp() && y.ensure) ? Promise.resolve(y.ensure()).then(function () { return pause(1500); })
                                                         : Promise.resolve();
        return go.then(function () { return fn(); }).then(function () { return pause(600); }).then(function () { return {}; });
    }

    window.mivisRemote = function (action, args) {
        args = args || {};
        var p;
        try {
            if (action === 'state') {
                var at = tabs().filter(function (t) { return t.active; })[0] || null;
                return Promise.resolve(ok({ tabs: tabs(), active: at, mode: window._mivisMode || 'main', music: music() }));
            }
            if (action === 'open') {
                var f = OPEN[String(args.target || '')];
                if (!f) return Promise.resolve(fail('열 수 없는 대상: ' + args.target));
                p = Promise.resolve(f(args));
            } else if (action === 'tab') {
                var t = findTab(args.tab);
                if (!t) return Promise.resolve(fail('그런 탭이 없습니다: ' + args.tab));
                if (args.op === 'close') {
                    if (!CLOSABLE[t.kind]) {
                        return Promise.resolve(fail("'" + t.label + "' 탭은 닫지 않습니다(" +
                            (t.kind === 'chat' || t.kind === 'call' ? '대화가 사라집니다' : '고치던 내용이 사라질 수 있습니다') + ')'));
                    }
                    var tabEl = document.querySelector('#shell-tabs .shell-tab[data-pane="' + t.pane + '"]');
                    var x = tabEl && tabEl.querySelector('.tab-close');
                    if (!x) return Promise.resolve(fail('닫기 단추가 없는 탭입니다'));
                    x.click();          // 각 탭의 닫기 처리(터미널 세션 정리 등)를 그대로 쓴다
                    p = pause(200).then(function () { return { closed: t.label }; });
                } else {
                    window.activatePane(t.pane);
                    p = Promise.resolve({ switched: t.label });
                }
            } else if (action === 'music') {
                p = doMusic(args);
            } else if (action === 'mode') {
                var m = String(args.mode || '');
                if (m === 'main' || m === 'edu') {
                    if (typeof window.setMode !== 'function') return Promise.resolve(fail('모드 전환이 없습니다'));
                    window.setMode(m);
                    p = Promise.resolve({});
                } else if (m === 'toggle_view') {
                    if (typeof window.handleToggleView !== 'function') return Promise.resolve(fail('화면 전환이 없습니다'));
                    window.handleToggleView();
                    p = Promise.resolve({});
                } else return Promise.resolve(fail('모르는 모드: ' + m));
            } else {
                return Promise.resolve(fail('모르는 동작: ' + action));
            }
        } catch (e) {
            return Promise.resolve(fail(String(e && e.message || e)));
        }
        return Promise.resolve(p || {}).then(function (extra) {
            var at2 = tabs().filter(function (t) { return t.active; })[0] || null;
            return ok(Object.assign({}, extra || {}, { active: at2, music: music() }));
        }).catch(function (e) { return fail(String(e && e.message || e)); });
    };
})();
