/**
 * MIVIS — PDF 학습 탭 (BDI_edu `pdf-study` 이식본)
 *
 * 파일 탐색기에서 PDF 를 열면 이 탭이 뜬다. 왼쪽은 뷰어, 오른쪽은 학습 도구다.
 *
 * 도구 칼럼은 **--char-w(400px)** 를 쓴다. 그 폭은 원래 무대에서 캐릭터(Live2D
 * 캔버스 #vn-live2d-box / 정적 이미지 #vn-char)가 서 있던 몫이고, pane 은 전부
 * 같은 사각형에 절대배치되므로 PDF 탭에서 이 칼럼은 화면상 **캐릭터가 있던 바로
 * 그 자리**다. 새 자리를 만들지 않고 그 자리를 빌려 쓴다.
 *
 * 페이지는 pdf.js 가 아니라 Python(PyMuPDF)이 PNG 로 구워 준다 — CDN 을 못 쓰는
 * 오프라인 앱이라 그렇다. 문장 강조는 어차피 텍스트 레이어가 아니라 서버가 준
 * 정규화 좌표(0~1) 사각형을 이미지 위에 얹어서 만든다(BDI_edu 와 같은 방식).
 *
 * 탭 인프라(#shell-tabs / #panes / window.activatePane)는 fs_browser.js 것을 쓴다.
 */
'use strict';

(function () {
    if (!('activatePane' in window)) {
        console.warn('[pdf_study] window.activatePane 미정의 — fs_browser.js 로드 순서 확인');
    }

    var seq = 0;
    var tabs = {};      // path → state
    var byDoc = {};     // doc_id → state (OCR 푸시를 받을 탭을 찾는 열쇠)

    var MIN_ZOOM = 0.5, MAX_ZOOM = 3.0;

    function $(id) { return document.getElementById(id); }
    function api() { return (window.pywebview && window.pywebview.api) || null; }

    // 풀스크린 등 느린 초기화에서 api 객체는 떴는데 메서드가 아직 함수가 아닌 순간이 있다.
    // 객체 유무가 아니라 **그 메서드가 함수인지**를 폴링해야 빈손 로드를 막는다.
    function whenReady(method, cb, tries) {
        tries = (tries == null) ? 50 : tries;   // 50 × 100ms = 최대 5초
        var a = api();
        if (a && typeof a[method] === 'function') { cb(a); return; }
        if (tries <= 0) { cb(null); return; }
        setTimeout(function () { whenReady(method, cb, tries - 1); }, 100);
    }

    function call(method, args) {
        return new Promise(function (resolve, reject) {
            whenReady(method, function (a) {
                if (!a) { reject(new Error(method + ' 브리지 없음')); return; }
                try {
                    Promise.resolve(a[method].apply(a, args || [])).then(resolve, reject);
                } catch (e) { reject(e); }
            });
        });
    }

    // fs_browser.js 의 같은 이름 함수와 동치. 저쪽은 IIFE 안에 숨어 있고, 이 네 줄을
    // 공유하자고 모듈 경계를 뚫는 것보다 각자 갖는 편이 싸다.
    function fileUrl(p) {
        var s = String(p).replace(/\\/g, '/');
        if (s[0] !== '/') s = '/' + s;                       // C:/… → /C:/…
        return 'file://' + encodeURI(s).replace(/#/g, '%23').replace(/\?/g, '%3F');
    }

    function esc(s) {
        return (s == null ? '' : String(s))
            .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;');
    }

    function el(tag, cls, text) {
        var e = document.createElement(tag);
        if (cls) e.className = cls;
        if (text != null) e.textContent = text;
        return e;
    }

    function btn(label, title) {
        var b = el('button', 'pdfs-btn', label);
        b.type = 'button';
        if (title) b.title = title;
        return b;
    }

    function status(st, msg, kind) {
        st.statusEl.textContent = msg || '';
        st.statusEl.className = 'ed-status' + (kind ? ' ' + kind : '');
    }

    // ═══════════════════════════════════════════════════════════════════════
    // 탭 생성
    // ═══════════════════════════════════════════════════════════════════════
    function open(path, name) {
        if (tabs[path]) { window.activatePane(tabs[path].id); return; }
        seq += 1;
        var pid = 'pane-pdfs-' + seq;

        var st = {
            id: pid, path: path, name: name || path.split(/[\\/]/).pop(),
            docId: null, pages: 0, page: 1, zoom: 1.5, fitted: false,
            sentences: [], rendering: false, queued: null, hiSent: null,
            trOn: false, trPage: 0, trCache: {}, quiz: null, ocrBusy: false,
        };

        // ── pane ──
        var pane = el('div', 'pane pdfs-pane');
        pane.id = pid;

        // 상단 바 — 경로 + 페이지 이동 + 줌 + 번역 토글 + 도구칼럼 접기
        var bar = el('div', 'editor-bar');
        var pathEl = el('span', 'ed-path', path);
        pathEl.title = path;
        st.statusEl = el('span', 'ed-status');
        var prev = btn('◀', '이전 페이지');
        var next = btn('▶', '다음 페이지');
        st.pagesEl = el('span', 'pdfs-pages mono', '— / —');
        var zout = btn('−', '축소');
        var zin = btn('+', '확대');
        var fit = btn('맞춤', '뷰어 폭에 맞추기');
        st.trBtn = btn('🌐 번역', '이 페이지를 한국어로 번역');
        st.foldBtn = btn('⇥', '학습 도구 칼럼 접기/펴기');
        bar.appendChild(pathEl);
        bar.appendChild(el('span', 'ed-spacer'));
        bar.appendChild(st.statusEl);
        bar.appendChild(prev);
        bar.appendChild(st.pagesEl);
        bar.appendChild(next);
        bar.appendChild(zout);
        bar.appendChild(zin);
        bar.appendChild(fit);
        bar.appendChild(st.trBtn);
        bar.appendChild(st.foldBtn);

        // 본문 — 뷰어(1fr) + 도구(--char-w)
        var body = el('div', 'pdfs-body');
        st.wrap = el('div', 'pdfs-wrap');
        st.pageBox = el('div', 'pdfs-page');
        st.img = el('img', 'pdfs-img');
        st.img.alt = '';
        st.img.draggable = false;
        st.layer = el('div', 'pdfs-layer');
        st.pageBox.appendChild(st.img);
        st.pageBox.appendChild(st.layer);
        st.wrap.appendChild(st.pageBox);
        body.appendChild(st.wrap);
        body.appendChild(buildTool(st));
        pane.appendChild(bar);
        pane.appendChild(body);
        $('panes').appendChild(pane);

        // ── 탭 ──
        var tab = el('button', 'shell-tab');
        tab.dataset.pane = pid;
        tab.title = path;
        var lbl = el('span', 'tab-label', st.name);
        var close = el('span', 'tab-close', '×');
        tab.appendChild(lbl);
        tab.appendChild(close);
        $('shell-tabs').appendChild(tab);
        st.tab = tab;
        st.pane = pane;
        tabs[path] = st;

        // ── 이벤트 ──
        tab.addEventListener('click', function (ev) {
            if (ev.target === close) return;
            window.activatePane(pid);
        });
        close.addEventListener('click', function (ev) { ev.stopPropagation(); closeTab(st); });
        prev.addEventListener('click', function () { goPage(st, st.page - 1); });
        next.addEventListener('click', function () { goPage(st, st.page + 1); });
        zin.addEventListener('click', function () { setZoom(st, st.zoom + 0.2); });
        zout.addEventListener('click', function () { setZoom(st, st.zoom - 0.2); });
        fit.addEventListener('click', function () { fitWidth(st); });
        st.trBtn.addEventListener('click', function () { toggleTranslate(st); });
        st.foldBtn.addEventListener('click', function () {
            pane.classList.toggle('tool-folded');
        });
        // 좌우 방향키 / PageUp·Down 으로 페이지 이동. 입력창에 있을 때는 가로채지 않는다.
        pane.addEventListener('keydown', function (ev) {
            var t = ev.target;
            if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA')) return;
            if (ev.key === 'ArrowLeft' || ev.key === 'PageUp') { goPage(st, st.page - 1); ev.preventDefault(); }
            else if (ev.key === 'ArrowRight' || ev.key === 'PageDown') { goPage(st, st.page + 1); ev.preventDefault(); }
        });
        initSyncHover(st);

        window.activatePane(pid);
        loadDoc(st);
    }

    function closeTab(st) {
        var wasActive = st.tab.classList.contains('active');
        st.tab.remove();
        st.pane.remove();
        delete tabs[st.path];
        if (st.docId) delete byDoc[st.docId];
        if (wasActive) window.activatePane('pane-shell');
    }

    // ═══════════════════════════════════════════════════════════════════════
    // 도구 칼럼 (Live2D 가 서 있던 자리)
    // ═══════════════════════════════════════════════════════════════════════
    function buildTool(st) {
        var aside = el('aside', 'pdfs-tool');

        var tabsRow = el('div', 'pdfs-tabs');
        [['chat', '💬 대화'], ['quiz', '📝 퀴즈'], ['tr', '🌐 번역']].forEach(function (t) {
            var b = el('button', 'pdfs-tab' + (t[0] === 'chat' ? ' active' : ''), t[1]);
            b.type = 'button';
            b.dataset.tab = t[0];
            b.addEventListener('click', function () { switchTab(st, t[0]); });
            tabsRow.appendChild(b);
        });
        aside.appendChild(tabsRow);

        // 대화
        var chat = el('div', 'pdfs-view active');
        chat.dataset.view = 'chat';
        st.msgs = el('div', 'pdfs-msgs');
        st.msgs.appendChild(sysMsg('PDF 를 읽는 중입니다…'));
        var inputRow = el('div', 'pdfs-input');
        st.q = el('input');
        st.q.type = 'text';
        st.q.placeholder = 'PDF 내용에 대해 질문하세요…';
        st.q.spellcheck = false;
        st.send = el('button', 'pdfs-send', '전송');
        st.send.type = 'button';
        st.send.disabled = true;
        inputRow.appendChild(st.q);
        inputRow.appendChild(st.send);
        chat.appendChild(st.msgs);
        chat.appendChild(inputRow);
        aside.appendChild(chat);

        // 퀴즈
        var quiz = el('div', 'pdfs-view');
        quiz.dataset.view = 'quiz';
        st.quizBody = el('div', 'pdfs-scroll');
        quiz.appendChild(st.quizBody);
        aside.appendChild(quiz);

        // 번역
        var tr = el('div', 'pdfs-view');
        tr.dataset.view = 'tr';
        var trHead = el('div', 'pdfs-trhead');
        st.trPageEl = el('span', 'pdfs-trpage mono', '—');
        var reBtn = btn('↻', '다시 번역');
        trHead.appendChild(el('span', null, '페이지 번역'));
        trHead.appendChild(el('span', 'ed-spacer'));
        trHead.appendChild(st.trPageEl);
        trHead.appendChild(reBtn);
        st.trBody = el('div', 'pdfs-scroll pdfs-trbody');
        st.trBody.appendChild(el('div', 'pdfs-note', '번역 탭을 열면 현재 페이지를 번역합니다.'));
        tr.appendChild(trHead);
        tr.appendChild(st.trBody);
        aside.appendChild(tr);

        st.tabsRow = tabsRow;
        st.views = aside;

        // ⚠ 한글 IME: Enter 로 보낼 때 조합 중(isComposing / keyCode 229)이면 무시해야 한다.
        //    안 그러면 조합 중간 글자가 그대로 질문으로 나가고 입력창이 씹힌다.
        st.q.addEventListener('keydown', function (ev) {
            if (ev.key !== 'Enter') return;
            if (ev.isComposing || ev.keyCode === 229) return;
            ev.preventDefault();
            sendChat(st);
        });
        st.send.addEventListener('click', function () { sendChat(st); });
        reBtn.addEventListener('click', function () { runTranslate(st, true, st.page); });
        return aside;
    }

    function switchTab(st, name) {
        st.tabsRow.querySelectorAll('.pdfs-tab').forEach(function (b) {
            b.classList.toggle('active', b.dataset.tab === name);
        });
        st.views.querySelectorAll('.pdfs-view').forEach(function (v) {
            v.classList.toggle('active', v.dataset.view === name);
        });
        st.pane.classList.remove('tool-folded');
        // 번역이 켜져 있다는 것은 곧 **번역 탭을 보고 있다**는 뜻이다. 다른 탭으로 옮기고도
        // 켜 두면, 페이지를 넘길 때마다 아무도 안 보는 번역이 돌아가고 요금만 나간다.
        st.trOn = (name === 'tr');
        st.trBtn.classList.toggle('active', st.trOn);
        if (name === 'quiz' && !st.quiz) showQuizSetup(st);
        if (st.trOn) runTranslate(st, false, st.page);
    }

    // ═══════════════════════════════════════════════════════════════════════
    // 문서 로드 · 페이지 렌더
    // ═══════════════════════════════════════════════════════════════════════
    function loadDoc(st) {
        status(st, '여는 중…');
        call('pdf_study_open', [st.path]).then(function (r) {
            if (!r || !r.ok) throw new Error((r && r.error) || '문서를 열지 못했습니다.');
            st.docId = r.doc_id;
            st.pages = r.pages || 0;
            st.meta = r;
            byDoc[st.docId] = st;
            st.tab.querySelector('.tab-label').textContent = r.title || st.name;
            status(st, '');
            st.send.disabled = false;
            st.msgs.innerHTML = '';
            if (r.scanned && !r.ocr) {
                // 스캔(이미지) PDF — 본문 텍스트가 없어 내용 기반 답변이 불가능하다.
                // 여기서 '모르겠다'로 얼버무리지 않고 왜 안 되는지와 해결책을 준다.
                var box = sysMsg('');
                box.innerHTML =
                    '이 PDF 는 <b>스캔(이미지) 문서</b>라 본문 텍스트가 없습니다.<br>' +
                    'OCR 로 글자를 뽑아내면 내용 기반 질문·퀴즈·번역이 가능합니다.' +
                    '<br><span class="pdfs-dim">최대 30페이지 · OpenAI 비전 모델을 쓰므로 토큰 비용이 듭니다.</span>';
                var b = el('button', 'pdfs-act', '📄 OCR 로 텍스트 추출');
                b.type = 'button';
                b.addEventListener('click', function () { runOcr(st, b); });
                box.appendChild(document.createElement('br'));
                box.appendChild(b);
                st.msgs.appendChild(box);
            } else {
                st.msgs.appendChild(sysMsg('PDF 를 읽었습니다 (' + st.pages + '페이지). 내용에 대해 질문하세요.'));
            }
            renderPage(st, 1);
        }).catch(function (e) {
            status(st, String(e.message || e), 'err');
            st.msgs.innerHTML = '';
            st.msgs.appendChild(sysMsg('열기 실패: ' + (e.message || e)));
        });
    }

    function goPage(st, n) {
        if (!st.pages) return;
        n = Math.max(1, Math.min(n, st.pages));
        if (n === st.page && st.sentences.length) return;
        renderPage(st, n);
    }

    function setZoom(st, z) {
        z = Math.max(MIN_ZOOM, Math.min(z, MAX_ZOOM));
        if (Math.abs(z - st.zoom) < 0.01) return;
        st.zoom = z;
        renderPage(st, st.page);
    }

    function fitWidth(st) {
        // 서버가 준 표시 크기(width)는 현재 zoom 기준이므로, 포인트 폭으로 되돌린 뒤
        // 뷰어 폭에 맞춘 zoom 을 계산한다. (padding 2×16px + 스크롤바 여유 8px)
        if (!st.lastWidth || !st.zoom) return;
        var avail = st.wrap.clientWidth - 40;
        if (avail <= 0) return;
        setZoom(st, avail / (st.lastWidth / st.zoom));
    }

    /** 페이지 렌더. **최종 렌더가 끝난 뒤에 resolve 되는 Promise** 를 돌려준다 —
     *  근거 클릭(gotoSource)은 오버레이가 생긴 뒤에야 강조할 수 있어서 이 약속이 필요하다.
     *  렌더 중에 또 부르면 마지막 요청만 큐에 남기고 진행 중인 약속을 그대로 준다. */
    function renderPage(st, n) {
        if (!st.docId) return Promise.resolve(false);
        if (st.rendering) {
            st.queued = n;
            return st.renderPromise || Promise.resolve(false);
        }
        return renderNow(st, n);
    }

    function renderNow(st, n) {
        st.rendering = true;
        var dpr = window.devicePixelRatio || 1;
        var p = call('pdf_study_page', [st.docId, n, st.zoom, dpr]).then(function (r) {
            if (!r || !r.ok) throw new Error((r && r.error) || '페이지를 그리지 못했습니다.');
            st.page = r.page;
            st.pages = r.pages || st.pages;
            st.sentences = r.sentences || [];
            st.lastWidth = r.width;
            st.pageBox.style.width = r.width + 'px';
            st.pageBox.style.height = r.height + 'px';
            st.img.src = fileUrl(r.image);
            st.pagesEl.textContent = st.page + ' / ' + st.pages;
            buildOverlay(st, r.width, r.height);
            status(st, '');
            // 처음 한 번은 뷰어 폭에 맞춰 다시 굽는다 — 1.5배 고정은 A4 에서 좌우가 잘린다.
            if (!st.fitted) {
                st.fitted = true;
                var avail = st.wrap.clientWidth - 40;
                var want = avail / (r.width / st.zoom);
                if (avail > 0 && Math.abs(want - st.zoom) / st.zoom > 0.1) {
                    st.zoom = Math.max(MIN_ZOOM, Math.min(want, MAX_ZOOM));
                    st.rendering = false;
                    return renderNow(st, st.page);      // 최종 렌더의 약속을 그대로 잇는다
                }
            }
            if (st.trOn) runTranslate(st, false, st.page);
            st.rendering = false;
            return drain(st);
        }).catch(function (e) {
            status(st, String(e.message || e), 'err');
            st.rendering = false;
            return drain(st);
        });
        st.renderPromise = p;
        return p;
    }

    function drain(st) {
        if (st.queued === null) return true;
        var q = st.queued;
        st.queued = null;
        return renderNow(st, q);
    }

    // 이미지 위에 문장별 투명 사각형만 얹는다. 글자를 다시 그리지 않으므로 폰트·자간이
    // 어긋날 일이 없고(그래서 BDI_edu 도 pdf.js 텍스트 레이어를 걷어냈다), 호버하면 노랗게 뜬다.
    function buildOverlay(st, w, h) {
        st.layer.innerHTML = '';
        st.hiSent = null;
        st.layer.style.width = w + 'px';
        st.layer.style.height = h + 'px';
        var frag = document.createDocumentFragment();
        st.sentences.forEach(function (rects, sid) {
            (rects || []).forEach(function (r) {
                var d = el('div', 'pdfs-sent');
                d.dataset.sent = sid;
                d.style.left = (r.x * w) + 'px';
                d.style.top = (r.y * h) + 'px';
                d.style.width = (r.w * w) + 'px';
                d.style.height = (r.h * h) + 'px';
                frag.appendChild(d);
            });
        });
        st.layer.appendChild(frag);
    }

    // ═══════════════════════════════════════════════════════════════════════
    // 원문 ↔ 번역 동기 강조 (양방향)
    // ═══════════════════════════════════════════════════════════════════════
    function initSyncHover(st) {
        // 자식만 갈아끼우고 컨테이너는 유지되므로 리스너는 한 번만 단다.
        st.layer.addEventListener('mouseover', function (ev) {
            var d = ev.target;
            if (d && d.dataset && d.dataset.sent !== undefined) highlight(st, d.dataset.sent);
        });
        st.layer.addEventListener('mouseleave', function () { clearHi(st); });
        st.trBody.addEventListener('mouseover', function (ev) {
            var s = ev.target.closest ? ev.target.closest('.pdfs-trsent') : null;
            if (s && s.dataset.tsent !== undefined) highlight(st, s.dataset.tsent);
        });
        st.trBody.addEventListener('mouseleave', function () { clearHi(st); });
    }

    function highlight(st, sid) {
        if (sid === st.hiSent) return;
        clearHi(st);
        st.hiSent = sid;
        st.layer.querySelectorAll('[data-sent="' + sid + '"]').forEach(function (d) {
            d.classList.add('hi');
        });
        st.trBody.querySelectorAll('[data-tsent="' + sid + '"]').forEach(function (d) {
            d.classList.add('hi');
        });
    }

    function clearHi(st) {
        if (st.hiSent === null) return;
        st.layer.querySelectorAll('.pdfs-sent.hi').forEach(function (d) { d.classList.remove('hi'); });
        st.trBody.querySelectorAll('.hi').forEach(function (d) { d.classList.remove('hi'); });
        st.hiSent = null;
    }

    // ═══════════════════════════════════════════════════════════════════════
    // 도구 1 — 대화 (본문 근거 Q&A)
    // ═══════════════════════════════════════════════════════════════════════
    function sysMsg(text) {
        var d = el('div', 'pdfs-msg sys');
        if (text) d.textContent = text;
        return d;
    }

    function addMsg(st, text, role) {
        var d = el('div', 'pdfs-msg ' + role);
        if (role === 'bot' && window.marked) {
            var raw = marked.parse(text || '');
            d.innerHTML = window.DOMPurify ? DOMPurify.sanitize(raw) : raw;
        } else {
            d.textContent = text;
        }
        st.msgs.appendChild(d);
        st.msgs.scrollTop = st.msgs.scrollHeight;
        return d;
    }

    function sendChat(st) {
        if (!st.docId) return;
        var q = st.q.value.trim();
        if (!q) return;
        st.q.value = '';
        addMsg(st, q, 'me');
        st.send.disabled = true;
        st.send.textContent = '…';
        var wait = addMsg(st, '읽는 중…', 'sys');
        call('pdf_study_ask', [st.docId, q]).then(function (r) {
            wait.remove();
            if (!r || !r.ok) throw new Error((r && r.error) || '답변을 받지 못했습니다.');
            addMsg(st, r.answer, 'bot');
            if (r.sources && r.sources.length) addSources(st, r.sources);
            else if (r.grounded === false) addMsg(st, '⚠ 이 PDF 에서 관련 본문을 찾지 못했습니다.', 'sys');
        }).catch(function (e) {
            wait.remove();
            addMsg(st, '오류: ' + (e.message || e), 'sys');
        }).then(function () {
            st.send.disabled = false;
            st.send.textContent = '전송';
        });
    }

    // 근거 = 페이지 + 문장 스니펫. 누르면 뷰어가 그 문단으로 가서 파랗게 표시한다.
    function addSources(st, sources) {
        var box = el('div', 'pdfs-msg srcs');
        box.appendChild(el('div', 'src-title', '📄 근거 — 누르면 그 부분으로 이동'));
        sources.forEach(function (s) {
            var it = el('div', 'src-item');
            it.appendChild(el('span', 'src-page mono', 'p.' + s.page));
            it.appendChild(el('span', 'src-snip', (s.snippet || '') + '…'));
            it.addEventListener('click', function () { gotoSource(st, s.page, s.sents || []); });
            box.appendChild(it);
        });
        st.msgs.appendChild(box);
        st.msgs.scrollTop = st.msgs.scrollHeight;
    }

    function gotoSource(st, page, sents) {
        if (!page) return;
        clearSrcHi(st);
        if (page === st.page && st.sentences.length) { markSrc(st, sents); return; }
        // 렌더가 끝나야 오버레이가 생기므로 그 뒤에 강조한다.
        renderPage(st, page).then(function () {
            if (st.page === page) markSrc(st, sents);
        });
    }

    function markSrc(st, sents) {
        var first = null;
        (sents || []).forEach(function (i) {
            st.layer.querySelectorAll('[data-sent="' + i + '"]').forEach(function (d) {
                d.classList.add('src');
                if (!first) first = d;
            });
        });
        if (first) first.scrollIntoView({ behavior: 'smooth', block: 'center' });
    }

    function clearSrcHi(st) {
        st.layer.querySelectorAll('.pdfs-sent.src').forEach(function (d) { d.classList.remove('src'); });
    }

    // ═══════════════════════════════════════════════════════════════════════
    // 도구 2 — 퀴즈
    // ═══════════════════════════════════════════════════════════════════════
    function showQuizSetup(st) {
        st.quiz = null;
        var body = st.quizBody;
        body.innerHTML = '';
        if (!st.docId) {
            body.appendChild(el('div', 'pdfs-note', 'PDF 를 읽는 중입니다…'));
            return;
        }
        var wrapSetup = el('div', 'pdfs-setup');
        wrapSetup.appendChild(el('div', 'qs-label', '문제 수'));
        wrapSetup.appendChild(pills('count', [['5', '5'], ['10', '10'], ['15', '15']], '5'));
        wrapSetup.appendChild(el('div', 'qs-label', '난이도'));
        wrapSetup.appendChild(pills('diff', [['easy', '쉬움'], ['medium', '보통'], ['hard', '어려움']], 'easy'));
        var gen = el('button', 'pdfs-act wide', '퀴즈 생성');
        gen.type = 'button';
        gen.addEventListener('click', function () { generateQuiz(st, wrapSetup); });
        wrapSetup.appendChild(gen);
        body.appendChild(wrapSetup);
    }

    function pills(group, items, active) {
        var row = el('div', 'qs-pills');
        row.dataset.group = group;
        items.forEach(function (it) {
            var b = el('button', 'qs-pill' + (it[0] === active ? ' active' : ''), it[1]);
            b.type = 'button';
            b.dataset.v = it[0];
            b.addEventListener('click', function () {
                row.querySelectorAll('.qs-pill').forEach(function (x) { x.classList.remove('active'); });
                b.classList.add('active');
            });
            row.appendChild(b);
        });
        return row;
    }

    function pillValue(scope, group, fallback) {
        var a = scope.querySelector('[data-group="' + group + '"] .qs-pill.active');
        return a ? a.dataset.v : fallback;
    }

    function generateQuiz(st, setup) {
        var n = parseInt(pillValue(setup, 'count', '5'), 10);
        var diff = pillValue(setup, 'diff', 'easy');
        st.quizBody.innerHTML = '';
        st.quizBody.appendChild(el('div', 'pdfs-note', '생성 중… (10~30초)'));
        call('pdf_study_quiz', [st.docId, n, diff]).then(function (r) {
            if (!r || !r.ok) throw new Error((r && r.error) || '퀴즈를 만들지 못했습니다.');
            renderQuiz(st, r.questions || []);
        }).catch(function (e) {
            st.quizBody.innerHTML = '';
            var note = el('div', 'pdfs-note err', '생성 실패: ' + (e.message || e));
            st.quizBody.appendChild(note);
            var again = el('button', 'pdfs-act wide', '↻ 다시 시도');
            again.type = 'button';
            again.addEventListener('click', function () { showQuizSetup(st); });
            st.quizBody.appendChild(again);
        });
    }

    function renderQuiz(st, questions) {
        st.quizBody.innerHTML = '';
        if (!questions.length) {
            st.quizBody.appendChild(el('div', 'pdfs-note', '퀴즈를 생성하지 못했습니다.'));
            var again = el('button', 'pdfs-act wide', '↻ 다시 시도');
            again.type = 'button';
            again.addEventListener('click', function () { showQuizSetup(st); });
            st.quizBody.appendChild(again);
            return;
        }
        st.quiz = { questions: questions, answered: 0, correct: 0, done: [] };
        st.scoreBox = el('div', 'pdfs-score-slot');
        st.quizBody.appendChild(st.scoreBox);

        questions.forEach(function (q, i) {
            var card = el('div', 'quiz-q');
            card.appendChild(el('div', 'qtext', 'Q' + (i + 1) + '. ' + (q.question || '')));
            (q.choices || []).forEach(function (c, j) {
                var ch = el('div', 'choice', (j + 1) + '. ' + c);
                ch.dataset.q = i;
                ch.dataset.c = j;
                ch.addEventListener('click', function () { pick(st, i, j, q.answer_index, card); });
                card.appendChild(ch);
            });
            if (q.hint) {
                var hb = el('button', 'hint-btn', '💡 힌트');
                hb.type = 'button';
                var hx = el('div', 'hint-box', q.hint);
                hb.addEventListener('click', function () { hx.classList.toggle('show'); });
                card.appendChild(hb);
                card.appendChild(hx);
            }
            card.appendChild(el('div', 'expl', '💡 ' + (q.explanation || '')));
            if (q.source && q.source.page) {
                var src = el('div', 'qsrc');
                var link = el('span', 'src-link',
                    '📄 출처: p.' + q.source.page + ' · ' + (q.source.snippet || '') + '…');
                link.addEventListener('click', function () {
                    gotoSource(st, q.source.page, q.source.sents || []);
                });
                src.appendChild(link);
                card.appendChild(src);
            }
            st.quizBody.appendChild(card);
        });
    }

    function pick(st, qi, ci, correct, card) {
        if (!st.quiz || st.quiz.done[qi]) return;
        st.quiz.done[qi] = true;
        card.querySelectorAll('.choice').forEach(function (elm) {
            var c = parseInt(elm.dataset.c, 10);
            if (c === correct) elm.classList.add('correct');
            if (c === ci && ci !== correct) elm.classList.add('wrong');
            elm.style.pointerEvents = 'none';
        });
        st.quiz.answered += 1;
        if (ci === correct) st.quiz.correct += 1;
        if (st.quiz.answered === st.quiz.questions.length) revealAll(st);
    }

    function revealAll(st) {
        st.quizBody.querySelectorAll('.expl, .qsrc').forEach(function (d) { d.classList.add('show'); });
        st.scoreBox.innerHTML = '';
        st.scoreBox.appendChild(el('div', 'quiz-score',
            '결과: ' + st.quiz.questions.length + '문제 중 ' + st.quiz.correct + '개 정답'));
        var again = el('button', 'pdfs-act wide', '↻ 새 퀴즈 만들기');
        again.type = 'button';
        again.addEventListener('click', function () { showQuizSetup(st); });
        st.scoreBox.appendChild(again);
    }

    // ═══════════════════════════════════════════════════════════════════════
    // 도구 3 — 페이지 번역
    // ═══════════════════════════════════════════════════════════════════════
    // 상단 바 🌐 = 번역 탭 왕복 스위치. 켜고 끄는 일은 전부 switchTab 이 한다.
    function toggleTranslate(st) {
        switchTab(st, st.trOn ? 'chat' : 'tr');
    }

    function runTranslate(st, force, page) {
        if (!st.docId) return;
        page = page || st.page;
        st.trPageEl.textContent = page + ' / ' + st.pages;
        if (!force && st.trCache[page]) { renderTranslation(st, page, st.trCache[page]); return; }
        st.trBody.innerHTML = '';
        st.trBody.appendChild(el('div', 'pdfs-note', '번역 중… (수 초 소요)'));
        call('pdf_study_translate', [st.docId, page, !!force]).then(function (r) {
            if (!r || !r.ok) throw new Error((r && r.error) || '번역하지 못했습니다.');
            st.trCache[r.page] = { sentences: r.sentences || null, text: r.text || '' };
            // 응답이 오는 사이에 사용자가 다른 페이지로 갔다면 덮어쓰지 않는다.
            if (r.page === st.page && st.trOn) renderTranslation(st, r.page, st.trCache[r.page]);
        }).catch(function (e) {
            st.trBody.innerHTML = '';
            st.trBody.appendChild(el('div', 'pdfs-note err', '번역 실패: ' + (e.message || e)));
        });
    }

    // sentences 가 있으면 문장별 span(data-tsent)으로 그려 원문과 동기 강조한다.
    function renderTranslation(st, page, data) {
        var sents = data && data.sentences;
        st.trBody.innerHTML = '';
        if (!sents || !sents.length) {
            st.trBody.appendChild(el('div', 'pdfs-plain',
                (data && data.text) || '(번역 결과가 없습니다.)'));
            return;
        }
        var lay = (page === st.page) ? st.sentences : null;
        var html = '';
        for (var i = 0; i < sents.length; i++) {
            if (i > 0) html += (lay && isParagraphBreak(lay[i - 1], lay[i])) ? '<br><br>' : ' ';
            html += '<span class="pdfs-trsent" data-tsent="' + i + '">' + esc(sents[i]) + '</span>';
        }
        st.trBody.innerHTML = html;
    }

    // 원문 좌표의 수직 공백으로 단락 경계를 추정한다(가독성용).
    function isParagraphBreak(prevRects, curRects) {
        if (!prevRects || !curRects || !prevRects.length || !curRects.length) return false;
        var prevBottom = Math.max.apply(null, prevRects.map(function (r) { return r.y + r.h; }));
        var curTop = Math.min.apply(null, curRects.map(function (r) { return r.y; }));
        var lineH = Math.max.apply(null, curRects.map(function (r) { return r.h; })) || 0.02;
        return (curTop - prevBottom) > lineH * 1.2;
    }

    // ═══════════════════════════════════════════════════════════════════════
    // 도구 4 — OCR (스캔 PDF → 텍스트)
    // ═══════════════════════════════════════════════════════════════════════
    function runOcr(st, button) {
        if (!st.docId || st.ocrBusy) return;
        st.ocrBusy = true;
        if (button) { button.disabled = true; button.textContent = 'OCR 처리 중…'; }
        st.ocrBtn = button;
        st.ocrMsg = addMsg(st, 'OCR 처리 중입니다… 페이지 수에 따라 몇 분 걸릴 수 있어요.', 'sys');
        call('pdf_study_ocr', [st.docId]).catch(function (e) {
            st.ocrBusy = false;
            if (st.ocrMsg) st.ocrMsg.textContent = 'OCR 오류: ' + (e.message || e);
            if (button) { button.disabled = false; button.textContent = '📄 OCR 다시 시도'; }
        });
    }

    // Py→JS 푸시 (app_parts/pdf_study.py `_pdf_study_ocr` 가 스레드에서 흘려보낸다).
    // 15초 요청-응답으로는 몇 분짜리 전사를 담을 수 없어 진행을 따로 받는다.
    window.pdfStudyOcr = function (payload) {
        var p = payload || {};
        var st = byDoc[p.doc_id];
        if (!st) return;
        if (p.phase === 'progress') {
            if (st.ocrMsg) st.ocrMsg.textContent = 'OCR 처리 중… ' + p.done + ' / ' + p.total + ' 페이지';
            return;
        }
        st.ocrBusy = false;
        if (p.ok) {
            if (st.ocrMsg) {
                st.ocrMsg.textContent = '✅ OCR 완료 — ' + p.pages + '페이지에서 '
                    + p.content_chars + '자를 추출했습니다. 이제 내용 기반으로 질문하세요.';
            }
            if (st.ocrBtn) st.ocrBtn.remove();
            st.trCache = {};                       // 본문이 바뀌었으니 옛 번역은 버린다
            st.quiz = null;
            renderPage(st, st.page);               // 좌표도 다시 받는다
        } else {
            if (st.ocrMsg) st.ocrMsg.textContent = 'OCR 실패: ' + (p.error || '텍스트를 추출하지 못했습니다.');
            if (st.ocrBtn) { st.ocrBtn.disabled = false; st.ocrBtn.textContent = '📄 OCR 다시 시도'; }
        }
    };

    window.MivisPdfStudy = { open: open };
})();
