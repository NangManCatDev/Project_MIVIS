/* chat_links.js — 대화에 뜬 링크를 누르면 **AI 브라우저 탭**에서 연다.
 *
 * 왜 별도 파일인가. chat.js 는 버블을 만들고 agent_browser.js 는 탭을 만든다.
 * 그 둘을 잇는 규칙은 어느 쪽의 책임도 아니고, 무엇보다 **로드 순서에 의존하면
 * 안 된다** — 여기서는 클릭이 일어난 시점에 window.openAgentWebPage 를 찾는다.
 *
 * 왜 문서 전체에 위임하는가. chat_tab.js 가 pane 을 복제하면서 id 를 떼고 동명
 * class 로 바꾼다. 그래서 특정 요소에 리스너를 달면 복제 탭에서 조용히 죽는다
 * (agent_flow.js 가 chatAreaOf 를 쓰는 것과 같은 이유). 버블마다 다는 방법도
 * 스트리밍 중 innerHTML 이 통째로 갈리므로 유지가 안 된다.
 *
 * ══ 안전 규칙 — 이 파일에서 제일 중요한 부분 ══════════════════════════════
 * 메인 창은 contextIsolation:false 로 preload.js 를 달고 있고, 그 preload 는
 * window.pywebview.api.term_run(=PowerShell 실행)·fs_save 를 페이지 world 에
 * 직접 주입한다. 즉 **메인 창이 다른 문서로 이동하면 그 문서가 임의 명령 실행에
 * 닿는다.** 그런데 링크 문자열은 LLM 이 쓴다.
 *
 * DOMPurify 는 javascript:/data:/file: 은 지우지만 **스킴 없는 경로는 남긴다**
 * (실측: `//호스트/x.html` → file://호스트/x.html, `/C:/Windows/win.ini` →
 * file:///C:/…, `example.com` → file:///…/main/static/example.com).
 * 그래서 규칙을 "http(s)만 가로챈다" 로 두면 **나머지가 전부 기본 이동으로 샌다.**
 *
 * 규칙은 반대로 세운다:
 *   · 같은 문서 안 앵커(#…)  → 그대로 둔다
 *   · http(s)                → 기본 이동 막고 AI 브라우저 탭으로
 *   · **그 외 전부**          → 기본 이동만 막고 아무 데도 안 간다
 * 이동을 못 하는 링크가 되는 것은 불편이지만, 창이 날아가는 것은 복구 불가다.
 */
(function () {
    'use strict';

    // 대화가 보이는 모든 곳. 하나라도 빠지면 그 영역의 링크는 이 방어를 못 받는다.
    //   .chat-area/#chat-area — 채팅 버블(복제 탭 포함) · 작업 과정 타임라인(.flow)
    //   .hist .what           — 대화 기록 오버레이 전문(archive_panel.js)
    //   #live-log/.evlog      — 5열 이벤트 로그의 대화 tail(shell.js)
    var ZONES = '.chat-area, #chat-area, .rc-steps, .flow, .hist .what, #live-log, .evlog';

    function classify(a) {
        var raw = a.getAttribute('href') || '';
        if (!raw) return 'ignore';
        if (raw.charAt(0) === '#') return 'ignore';          // 문서 내 앵커
        var u = '';
        try { u = a.href || ''; } catch (e) { u = ''; }      // 해석된 절대 URL
        if (/^https?:\/\//i.test(u)) return u;               // 유일하게 여는 것
        return 'block';                                      // file:·mailto:·그 외 전부
    }

    function handle(ev) {
        var a = ev.target && ev.target.closest ? ev.target.closest('a[href]') : null;
        if (!a) return;
        if (!a.closest(ZONES)) return;                       // 대화 밖은 관여하지 않음
        var what = classify(a);
        if (what === 'ignore') return;

        // 여기부터는 무슨 일이 있어도 기본 이동을 막는다.
        // ⚠ stopPropagation 은 부르지 않는다 — 캡처 단계에서 전파를 끊으면 document
        //   버블 리스너까지 죽어서 '바깥 클릭으로 팝오버 닫기'(shell.js·chat_views.js·
        //   notify.js)가 안 돈다. 이동을 막는 데는 preventDefault 하나면 충분하다.
        ev.preventDefault();
        if (what === 'block') {
            console.warn('[chat_links] 앱 밖으로 나갈 수 없는 링크라 무시:', a.getAttribute('href'));
            return;
        }
        // 수식키·가운데 버튼이면 탭을 전환하지 않고 뒤에서 연다(읽던 자리를 지킨다).
        var background = !!(ev.ctrlKey || ev.metaKey || ev.shiftKey || ev.button === 1);
        // 기록 오버레이는 전체화면 모달이라, 닫지 않으면 새 탭이 그 뒤에 가려 보이지
        // 않는다 — 사용자 눈에는 '눌러도 아무 일 없음' 이 된다.
        if (!background && a.closest('.hist') && typeof window.closeHistory === 'function') {
            try { window.closeHistory(); } catch (e) { /* noop */ }
        }
        try {
            if (typeof window.openAgentWebPage === 'function') {
                window.openAgentWebPage(what, { background: background, user: true });
            } else {
                console.warn('[chat_links] 에이전트 브라우저를 찾을 수 없습니다:', what);
            }
        } catch (e) {
            console.warn('[chat_links] 링크 열기 실패:', e);
        }
    }

    // click 은 주 버튼 전용이다. 가운데 버튼은 Chromium 이 auxclick 으로 쏘므로
    // 따로 받는다(예전 코드의 `button === 1` 분기는 도달할 수 없었다).
    document.addEventListener('click', handle, true);
    document.addEventListener('auxclick', function (ev) {
        if (ev.button === 1) handle(ev);                     // 우클릭(2)은 그대로 둔다
    }, true);

    // 어디로 가는지, 그리고 **앱 안의 다른 탭이 열린다**는 것을 알린다.
    // title 은 키보드 포커스에 안 뜨므로 aria-label 을 함께 붙인다.
    document.addEventListener('mouseover', function (ev) {
        var a = ev.target && ev.target.closest ? ev.target.closest('a[href]') : null;
        if (!a || !a.closest(ZONES) || a.dataset.mivisLink) return;
        var what = classify(a);
        if (typeof what !== 'string' || what === 'ignore' || what === 'block') return;
        a.dataset.mivisLink = '1';
        // 링크 글자가 곧 URL 이면(자동링크) 툴팁에 URL 을 되풀이하지 않는다.
        var same = (a.textContent || '').trim() === what;
        a.title = same ? 'AI 브라우저 탭에서 열기' : 'AI 브라우저 탭에서 열기 — ' + what;
        a.setAttribute('aria-label', (a.textContent || '').trim() + ' — AI 브라우저 탭에서 열기');
    }, true);
}());
