/**
 * 설정 → LLM → Claude 계정 — MIVIS 안에서 Claude 구독에 로그인·로그아웃한다(백엔드 claude_auth.py).
 *
 * 흐름: [로그인] → 백엔드가 `claude auth login` 을 띄우고 주소를 준다 → 그 주소를 브라우저 탭으로 연다 →
 *       사람이 Anthropic 페이지에서 로그인 → 마지막 화면의 코드를 여기 붙여 넣는다 → [확인].
 * 비밀번호는 MIVIS 가 보지 않는다(Anthropic 페이지에 사람이 넣는다). 각자 자기 계정으로.
 * 틀린 코드면 CLI 가 끝나 버리므로 처음부터 다시 한다(restart).
 */
'use strict';

(function () {
    var STATUS_TTL = 30 * 1000;        // 설정 탭을 열 때마다 묻지 않는다(claude.exe 를 한 번 띄운다)
    var lastAt = 0, loginTab = '', loginUrl = '';

    function $(id) { return document.getElementById(id); }
    function api() { return (window.pywebview && window.pywebview.api) || null; }
    function call(action, arg) {
        var a = api();
        if (!a || typeof a.claude_auth !== 'function') return Promise.resolve({ ok: false, error: '백엔드에 연결되지 않았습니다' });
        return Promise.resolve(a.claude_auth(action, arg || '')).catch(function (e) { return { ok: false, error: String(e) }; });
    }
    function msg(text, err) {
        var m = $('cl-msg');
        if (!m) return;
        m.textContent = text;
        m.classList.toggle('err', !!err);
    }
    function busy(on) {
        ['cl-login', 'cl-logout', 'cl-code-ok', 'cl-cancel', 'cl-reopen'].forEach(function (id) {
            var b = $(id);
            if (b) b.disabled = !!on;
        });
    }
    var PLAN = { max: 'Max', pro: 'Pro', team: 'Team', enterprise: 'Enterprise' };

    function show(st) {
        var acct = $('cl-acct'), login = $('cl-login'), logout = $('cl-logout');
        if (!acct) return;
        if (!st || !st.ok) {
            acct.textContent = '상태를 읽지 못했습니다';
            acct.dataset.state = 'err';
            if (st && st.error) msg(st.error, true);
            if (login) login.hidden = false;
            if (logout) logout.hidden = true;
            return;
        }
        if (st.loggedIn) {
            var plan = PLAN[String(st.subscription || '').toLowerCase()] || st.subscription || '';
            acct.textContent = (st.email || '로그인됨') + (plan ? ' · ' + plan : '') +
                               (st.method && st.method !== 'claude.ai' ? ' (' + st.method + ')' : '');
            acct.dataset.state = 'ok';
        } else {
            acct.textContent = '로그인 안 됨';
            acct.dataset.state = 'off';
        }
        if (login) { login.hidden = false; login.textContent = st.loggedIn ? '다른 계정으로' : '로그인'; }
        if (logout) logout.hidden = !st.loggedIn;
    }

    function refresh(force) {
        if (!force && Date.now() - lastAt < STATUS_TTL) return;
        lastAt = Date.now();
        call('status').then(show);
    }

    function flow(on) {
        var f = $('cl-flow');
        if (f) f.hidden = !on;
        if (on) setTimeout(function () { var i = $('cl-code'); if (i) { i.value = ''; i.focus(); } }, 50);
    }
    function closeLoginTab() {
        if (!loginTab) return;
        var x = document.querySelector('.shell-tab[data-pane="' + loginTab + '"] .tab-close');
        if (x) x.click();
        loginTab = '';
    }
    function openLoginTab() {
        if (!loginUrl || typeof window.openBrowserTab !== 'function') return false;
        closeLoginTab();
        loginTab = window.openBrowserTab(loginUrl, 'Claude 로그인') || '';
        return true;
    }

    function start() {
        busy(true);
        msg('로그인을 준비하는 중…');
        call('start').then(function (r) {
            busy(false);
            if (!r || !r.ok) { msg((r && r.error) || '로그인을 시작하지 못했습니다', true); return; }
            loginUrl = r.url;
            if (!openLoginTab()) { msg('브라우저 탭을 열 수 없습니다', true); return; }
            flow(true);
            msg('열린 탭에서 로그인한 뒤, 마지막 화면의 코드를 위 칸에 붙여 넣으세요.');
        });
    }
    function submit() {
        var i = $('cl-code');
        var code = i ? i.value.trim() : '';
        if (!code) { msg('코드를 붙여 넣어 주세요', true); if (i) i.focus(); return; }
        busy(true);
        msg('확인하는 중… (최대 1분)');
        call('code', code).then(function (r) {
            busy(false);
            if (r && r.ok) {
                flow(false);
                closeLoginTab();
                loginUrl = '';
                show(r);
                lastAt = Date.now();
                msg('로그인했습니다. 다음 대화부터 이 계정으로 답합니다.');
                if (window.MivisNotify) window.MivisNotify('ok', 'Claude 로그인 완료', r.email || '');
                return;
            }
            msg((r && r.error) || '로그인하지 못했습니다', true);
            if (r && r.restart) { flow(false); loginUrl = ''; }
        });
    }
    function cancel() {
        call('cancel');
        flow(false);
        closeLoginTab();
        loginUrl = '';
        msg('로그인을 그만뒀습니다.');
    }
    function logout() {
        if (!confirm('Claude 계정에서 로그아웃할까요?\n제공자가 claude_code 면 다시 로그인할 때까지 대화가 멈춥니다.')) return;
        busy(true);
        call('logout').then(function (r) {
            busy(false);
            if (r && r.ok) { show(r); lastAt = Date.now(); msg('로그아웃했습니다.'); }
            else msg((r && r.error) || '로그아웃하지 못했습니다', true);
        });
    }

    document.addEventListener('DOMContentLoaded', function () {
        var b;
        if ((b = $('cl-login'))) b.addEventListener('click', start);
        if ((b = $('cl-logout'))) b.addEventListener('click', logout);
        if ((b = $('cl-code-ok'))) b.addEventListener('click', submit);
        if ((b = $('cl-cancel'))) b.addEventListener('click', cancel);
        if ((b = $('cl-reopen'))) b.addEventListener('click', function () { if (!openLoginTab()) start(); });
        var i = $('cl-code');
        if (i) {
            i.addEventListener('keydown', function (e) {
                if (e.isComposing || e.keyCode === 229) return;      // 한글 조합 중 Enter 는 가로채지 않는다
                if (e.key === 'Enter') { e.preventDefault(); submit(); }
            });
        }
        // 설정 탭을 열 때 상태를 본다(30초에 한 번까지). 이전 훅을 먼저 부른다.
        var _prev = window.__onPaneChange;
        window.__onPaneChange = function (pid) {
            if (_prev) { try { _prev(pid); } catch (e) { /* noop */ } }
            if (pid === 'pane-settings') refresh(false);
        };
    });

    window.MivisClaudeAccount = { refresh: function () { refresh(true); } };
})();
