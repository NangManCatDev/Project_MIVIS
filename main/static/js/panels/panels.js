/**
 * MIVIS — TASKS · MEMORY · WIDGETS · CONSOLE 2탭
 *   §3.9 FR-TSK · §3.10 FR-MEM · §3.11 FR-WDG · §3.14 FR-BOT-03~06
 *
 * ── 무엇이 실데이터이고 무엇이 빈 상태인가 ──
 *   내 할 일   **Google Tasks 연동**(FR-TSK-01~04). 미연결이면 로컬 목록으로 물러난다.
 *   AI 작업    실데이터 없음 — TTS 학습이 외부 프로젝트로 빠지면서 유일한 공급원이
 *              사라졌다. 빈 상태 문구만 뜬다(지어내지 않는다, P-2).
 *   기억       기억 그래프의 노드(대화·개념·프로젝트·문서). 카드를 누르면 제자리에서 펼쳐진다.
 *   달력·일정  api.calendar_today() — 연동 안 됐으면 그 사유를 그대로 쓴다.
 *   날씨       Open-Meteo(키 불필요) — 기온·상태·최고/최저·습도·미세먼지. 백엔드 15분 캐싱.
 *   오디오     TTS 재생 레벨만 실측(voice.py 가 RMS 푸시). 미디어·웹은 취득 불가 → 사유 표시.
 *   오늘의 목표 로컬. 자정 초기화, 이월 없음(FR-WDG-05).
 *
 * ── 한글 입력 ──
 * 목표 추가/기억 검색은 새 입력창이다. Enter/Esc 를 가로채므로 조합 중(isComposing/229)
 * 방어를 반드시 넣는다 — 없으면 조합 중간 글자가 저장되거나 입력이 씹힌다.
 */
'use strict';

(function () {

    function $(id) { return document.getElementById(id); }
    function api() { return (window.pywebview && window.pywebview.api) || null; }
    function el(tag, cls, text) {
        var e = document.createElement(tag);
        if (cls) e.className = cls;
        if (text != null) e.textContent = text;
        return e;
    }
    function lsGet(k, d) {
        try { var v = localStorage.getItem(k); return v == null ? d : JSON.parse(v); }
        catch (e) { return d; }
    }
    function lsSet(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) { /* noop */ } }
    function todayKey() {
        var d = new Date(), p = function (n) { return String(n).padStart(2, '0'); };
        return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate());
    }
    /** 한글 조합 중이면 Enter/Esc 를 가로채지 않는다. */
    function composing(e) { return e.isComposing || e.keyCode === 229; }

    // ════════════════════ TASKS (§3.9) ════════════════════

    var TASK_KEY = 'mivis.ui.tasks';
    var tab = 'mine';
    var mine = lsGet(TASK_KEY, []);          // {id, text, due, done}
    var aiJobs = {};                          // id → {name, stage, pct, state}
    // Google Tasks (FR-TSK-01). 연결되면 이쪽이 정본이고, 아니면 로컬 목록으로 물러난다.
    var gTasks = { connected: false, items: [], syncedAt: 0, reason: '' };
    // 완료 항목은 기본으로 접는다 — 할 일 패널의 주인공은 '아직 안 한 것' 이다.
    var showDone = lsGet('mivis.ui.tasksShowDone', false);

    window.MivisTaskCount = function () {
        var src = gTasks.connected ? gTasks.items : mine;
        return src.filter(function (t) { return !t.done; }).length;
    };

    function saveMine() { lsSet(TASK_KEY, mine); refreshStatus(); }
    function refreshStatus() { if (window.MivisRefreshStatus) window.MivisRefreshStatus(); }

    function renderTasks() {
        var box = $('task-body');
        if (!box) return;
        // 할 일을 쓰는 중이면 지금은 다시 그리지 않는다 — 5분 주기 갱신이 입력 칸째 지워 쓰던 글이 사라지거나
        // (지우는 순간 blur 로) 반쯤 쓴 채 저장됐다(감사). 입력이 끝나면 inlineAdd 가 다시 그리게 한다.
        if (box.querySelector('.inline-add')) { box.__renderLater = true; return; }
        box.textContent = '';

        Array.prototype.forEach.call(document.querySelectorAll('.ttab [data-tt]'), function (b) {
            b.setAttribute('aria-selected', String(b.getAttribute('data-tt') === tab));
        });
        var add = $('task-add');
        if (add) add.hidden = (tab !== 'mine');

        if (tab === 'mine') return renderMine(box);
        return renderAi(box);
    }

    function renderMine(box) {
        // FR-TSK-04 — 마지막 동기화 시각. 언제 기준인지 모르면 목록을 믿을 수 없다.
        var head = el('div', 'tk-note');
        if (!gTasks.connected) {
            head.textContent = gTasks.reason || 'Google Tasks 가 연결되지 않았습니다';
            if (gTasks.hint) head.title = 'credentials.json 위치: ' + gTasks.hint;
            var btn = el('button', 'tk-link', 'Google 연결');
            btn.type = 'button';
            btn.addEventListener('click', connectGoogle);
            head.appendChild(btn);
        } else if (gTasks.failed) {
            // 연결됐지만 못 읽었다 — '할 일이 없습니다' 로 뭉개지 않는다(P-2).
            head.classList.add('warn');
            head.textContent = gTasks.reason || '할 일을 가져오지 못했습니다';
            var rb2 = el('button', 'tk-link', '새로고침');
            rb2.type = 'button';
            rb2.addEventListener('click', function () { loadTasks(true); });
            head.appendChild(rb2);
            box.appendChild(head);
            return;                       // 목록 자리에 빈 상태를 그리지 않는다
        } else {
            head.textContent = 'Google Tasks · ' +
                (gTasks.syncedAt ? (ago(gTasks.syncedAt) + ' 전 동기화') : '동기화 중…');
            if (gTasks.hiddenDone) {
                head.appendChild(el('span', 'tk-fold', gTasks.hiddenDone + '건은 오래돼 제외'));
            }
            var rb = el('button', 'tk-link', '새로고침');
            rb.type = 'button';
            rb.addEventListener('click', function () { loadTasks(true); });
            head.appendChild(rb);
        }
        box.appendChild(head);

        var all = gTasks.connected ? gTasks.items : mine;
        var pending = all.filter(function (t) { return !t.done; });
        var doneList = all.filter(function (t) { return t.done; });

        if (!all.length) {
            box.appendChild(el('div', 'empty', gTasks.connected
                ? '할 일이 없습니다'
                : '할 일이 없습니다 (이 PC 에만 저장됩니다)'));
            return;
        }
        if (!pending.length && !showDone) {
            box.appendChild(el('div', 'empty', '남은 할 일이 없습니다'));
        }
        // 미완료가 먼저, 완료는 접힌 채로 뒤에 (BDI 큐의 '완료 N' 과 같은 문법)
        var list = showDone ? pending.concat(doneList) : pending;
        var now = Date.now();
        list.forEach(function (t) {
            var row = el('div', 'tk' + (t.done ? ' done' : ''));
            var ck = document.createElement('input');
            ck.type = 'checkbox'; ck.className = 'ck'; ck.checked = !!t.done;
            ck.setAttribute('aria-label', t.text);
            ck.addEventListener('change', function () {
                if (gTasks.connected) { toggleGoogleTask(t, ck); return; }
                t.done = ck.checked;
                if (t.done && window.MivisNotify) window.MivisNotify('ok', '할 일 완료', t.text);
                saveMine(); renderTasks();
            });
            row.appendChild(ck);
            row.appendChild(el('span', 'tk-t', t.text));

            var dueMs = t.due ? (typeof t.due === 'number' ? t.due : Date.parse(t.due)) : null;
            if (dueMs) {
                // FR-TSK-02 — 지난 항목은 경고색 + '지남' 텍스트 병기(P-3)
                var over = !t.done && dueMs < now;
                var d = new Date(dueMs);
                row.appendChild(el('span', 'tk-d' + (over ? ' over' : ''),
                    (over ? '지남 · ' : '') + (d.getMonth() + 1) + '/' + d.getDate()));
            }
            if (!gTasks.connected) {
                var x = el('button', 'tk-x', '\u2715');
                x.type = 'button'; x.setAttribute('aria-label', '삭제');
                x.addEventListener('click', function () {
                    mine = mine.filter(function (o) { return o.id !== t.id; });
                    saveMine(); renderTasks();
                });
                row.appendChild(x);
            }
            box.appendChild(row);
        });

        if (doneList.length) {
            var tg = el('button', 'tk-donetoggle',
                (showDone ? '완료 ' + doneList.length + '건 접기' : '완료 ' + doneList.length + '건 보기'));
            tg.type = 'button';
            tg.setAttribute('aria-expanded', String(showDone));
            tg.addEventListener('click', function () {
                showDone = !showDone;
                lsSet('mivis.ui.tasksShowDone', showDone);
                renderTasks();
            });
            box.appendChild(tg);
        }
    }

    function renderAi(box) {
        var ids = Object.keys(aiJobs);
        if (!ids.length) {
            box.appendChild(el('div', 'empty', '실행 중인 AI 작업이 없습니다'));
            return;
        }
        ids.forEach(function (k) {
            var j = aiJobs[k];
            var row = el('div', 'ai2 ' + j.state);
            var top = el('div', 'ai2-h');
            top.appendChild(el('span', 'ai2-n', j.name));
            // FR-TSK-06 — 상태 3종을 텍스트로 병기
            top.appendChild(el('span', 'ai2-s',
                j.state === 'run' ? '실행' : j.state === 'done' ? '완료' : j.state === 'fail' ? '실패' : '대기'));
            row.appendChild(top);
            if (j.stage) row.appendChild(el('div', 'ai2-d', j.stage));
            // FR-TSK-05 — 총량을 아는 잡에만 진행률을 쓴다(P-7)
            if (j.pct != null) {
                var bar = el('div', 'ai2-b'); var i = document.createElement('i');
                i.style.width = Math.max(0, Math.min(100, j.pct)) + '%';
                bar.appendChild(i); row.appendChild(bar);
            }
            box.appendChild(row);
        });
    }

    function aiDot() {
        var d = $('ai-task-dot');
        if (!d) return;
        var run = Object.keys(aiJobs).some(function (k) { return aiJobs[k].state === 'run'; });
        d.hidden = !(run && tab !== 'ai');    // FR-TSK-07 실행 중이면 탭 라벨에 점
    }

    function jobSet(id, patch) {
        aiJobs[id] = Object.assign({ name: id, state: 'wait' }, aiJobs[id] || {}, patch);
        if (tab === 'ai') renderTasks();
        aiDot(); refreshStatus();
    }

    // 'AI 작업' 패널은 오랫동안 **공급원이 없었다**(TTS 학습이 외부 프로젝트로 빠진 뒤).
    // 이제 IntentionRunner 의 백그라운드 run 이 실데이터다 — bdi_progress.js 의
    // bdiRun 핸들러가 이걸 부른다. 노출하지 않으면 패널이 영영 "없습니다" 로 남는다.
    window.MivisPanels = window.MivisPanels || {};
    window.MivisPanels.aiJob = jobSet;

    function loadTasks(force) {
        var a = api();
        if (!a || typeof a.tasks_list !== 'function') return;
        a.tasks_list(!!force).then(function (r) {
            r = r || {};
            gTasks.connected = !!r.connected;
            gTasks.reason = r.reason || '';
            // 연결은 됐는데 조회가 실패한 경우(API 미사용 설정 등)를 구분한다.
            gTasks.failed = (r.ok === false);
            gTasks.hint = r.client_hint || '';
            gTasks.items = (r.items || []).map(function (t) {
                return { id: t.id, text: t.title, done: t.done, due: t.due };
            });
            if (r.synced_at) gTasks.syncedAt = r.synced_at * 1000;
            gTasks.hiddenDone = r.hidden_done || 0;
            gTasks.windowH = r.window_h || 24;
            if (tab === 'mine') renderTasks();
            refreshStatus();
        }).catch(function () { /* 연결 전 — 조용히 로컬 유지 */ });
    }

    function toggleGoogleTask(t, ck) {
        var a = api();
        var want = ck.checked;
        ck.disabled = true;                       // 구글이 받아 줄 때까지 잠근다
        a.tasks_set_done(t.id, want).then(function (r) {
            ck.disabled = false;
            if (r && r.ok) {
                t.done = want;
                if (want && window.MivisNotify) window.MivisNotify('ok', '할 일 완료', t.text);
                loadTasks(true);
            } else {
                // 실패했으면 체크를 되돌린다 — 거짓 성공을 보여 주지 않는다.
                ck.checked = !want;
                if (window.MivisNotify) window.MivisNotify('err', '할 일 반영 실패',
                    (r && r.reason) || '구글에 반영하지 못했습니다');
            }
        }).catch(function () { ck.disabled = false; ck.checked = !want; });
    }

    function connectGoogle() {
        var a = api();
        if (!a || typeof a.google_connect !== 'function') return;
        a.google_connect().then(function (r) {
            if (r && r.started) {
                if (window.MivisNotify) window.MivisNotify('info', 'Google 로그인',
                    '브라우저에서 로그인을 완료해 주세요');
            } else if (r && !r.ok && window.MivisNotify) {
                window.MivisNotify('err', 'Google 연결 실패', r.reason || '');
            }
        }).catch(function () { /* noop */ });
    }

    /** 인증이 끝나면 백엔드가 알려 준다(Py→JS 푸시). */
    window.mivisGoogleAuthDone = function (st) {
        // 설정 '상태 점검'이 열려 있으면 다시 보게 알린다(settings_tab.js).
        try { window.dispatchEvent(new CustomEvent('mivis-google-auth-done', { detail: st || {} })); } catch (e) { /* noop */ }
        if (st && st.connected) {
            if (window.MivisNotify) window.MivisNotify('ok', 'Google 연결됨', '할 일·일정을 동기화합니다');
            loadTasks(true);
            loadCalendar();
        } else if (window.MivisNotify) {
            window.MivisNotify('err', 'Google 연결 실패', (st && st.error) || '');
        }
    };

    function addTask(text, due) {
        text = String(text || '').trim();
        if (!text) return;
        if (gTasks.connected) {
            var a = api();
            if (a && a.tasks_add) {
                a.tasks_add(text.slice(0, 200), '').then(function (r) {
                    if (r && r.ok) loadTasks(true);
                    else if (window.MivisNotify) window.MivisNotify('err', '할 일 추가 실패',
                        (r && r.reason) || '');
                });
            }
            return;
        }
        mine.unshift({ id: 't' + Date.now(), text: text.slice(0, 80), due: due || null, done: false });
        saveMine(); renderTasks();
    }

    function initTasks() {
        var strip = document.querySelector('.ttab');
        if (strip) strip.addEventListener('click', function (e) {
            var b = e.target.closest && e.target.closest('[data-tt]');
            if (b) { tab = b.getAttribute('data-tt'); renderTasks(); aiDot(); }
        });
        var add = $('task-add');
        if (add) add.addEventListener('click', function () { inlineAdd($('task-body'), addTask, '할 일'); });
        renderTasks();
    }

    /** 인라인 입력 한 줄. Enter 확정 / Esc 취소 / blur 확정 — 전부 조합 방어. */
    function inlineAdd(host, commit, ph) {
        if (!host || host.querySelector('.inline-add')) return;
        var wrap = el('div', 'inline-add');
        var inp = document.createElement('input');
        inp.type = 'text'; inp.placeholder = ph + ' 입력 후 Enter (Esc 취소)';
        inp.maxLength = 80;
        wrap.appendChild(inp);
        host.insertBefore(wrap, host.firstChild);
        inp.focus();

        var closed = false;
        function done(save) {
            if (closed) return;
            closed = true;
            var v = inp.value;
            wrap.remove();
            if (save) commit(v);
            if (host.__renderLater) { host.__renderLater = false; if (host.id === 'task-body') renderTasks(); }
        }
        inp.addEventListener('keydown', function (e) {
            if (composing(e)) return;               // 한글 조합 중에는 확정하지 않는다
            if (e.key === 'Enter') { e.preventDefault(); done(true); }
            else if (e.key === 'Escape') { e.preventDefault(); done(false); }
        });
        // blur 는 한 틱 뒤에 — 조합 중에 칸을 벗어나면 조합이 확정(compositionend)되기 전 값이 저장됐다.
        inp.addEventListener('blur', function () { setTimeout(function () { done(true); }, 0); });
    }

    // ════════════════════ MEMORY (§3.10 FR-MEM) ════════════════════
    //
    // 여기는 **기억 그래프의 노드를 목록으로 보는 창**이다. 세션 목록을 그대로
    // 복사해 두면 바로 위 세션 선택기와 같은 것이 두 번 뜨고, '새 대화' 가 열 줄
    // 늘어서 정보량이 0 이 된다(처음에 그렇게 만들었다가 되돌렸다).
    //
    // ── 카드를 누르면 무슨 일이 일어나는가 ──
    // 예전에는 곧장 지식 탭(3D 그래프)으로 화면을 통째로 옮겼다. 그건 **가장 안 물어보는
    // 질문에 답하는 동작**이었다 — "뭐랑 이어져 있지?" 가 궁금했으면 지식 탭을 직접 열었을
    // 것이다. 대화 옆 좁은 패널에서 카드를 누르는 사람은 거의 항상 셋 중 하나를 묻는다:
    //   ① 뭐였더라(전문)  ② 언제 한 얘기지(출처)  ③ 이거 관련해서 이어서 얘기하자
    // 그래서 **화면을 옮기지 않고 제자리에서 펼쳐** 전문과 행선지 버튼을 보여 준다.
    // 클릭 한 번이 화면 전체를 바꾸면 되돌리기가 비싸고, 유형마다 갈 곳이 다른데 클릭
    // 하나에 다 태우면 '누를 때마다 뭐가 일어날지 모르는 버튼' 이 된다.
    // FR-MEM-03(그래프로 이동)은 없애지 않고 펼친 안의 버튼 하나로 내렸다.

    var MEM_TYPE = {
        conv:    { ko: '대화',     tone: '--mint'   },
        concept: { ko: '개념',     tone: '--sky'    },
        project: { ko: '프로젝트', tone: '--lav'    },
        doc:     { ko: '문서',     tone: '--butter' },
        person:  { ko: '인물',     tone: '--rose'   }
    };
    var memType = '';        // '' = 전체
    // 펼쳐 둔 카드. renderMemory 가 목록을 **전량 파괴·재생성** 하므로(검색어 한 글자마다
    // 돈다) 상태를 DOM 에 둘 수 없다. localStorage 에도 두지 않는다 — 노드 id 는 본문에서
    // 파생된 slug 라 문장이 조금만 바뀌어도 새 id 가 되고, 죽은 id 를 지울 곳이 없어 무한히
    // 쌓인다. 살릴 것은 '상태를 DOM 밖에 둔다' 는 원칙이지 localStorage 라는 수단이 아니다.
    var memOpen = {};

    /** 개념 → 출처 대화 색인. rel '언급' 은 conv → concept 방향으로만 생긴다.
     *  같은 문장이 여러 세션에 나오면 출처가 여럿이다 — **가장 최근 대화**를 고른다
     *  ('언제 한 얘기지?' 는 보통 마지막을 묻는다). 나머지는 개수로만 알린다.
     *  출처가 없는 개념도 정상이다: 대화가 최근 60개 밖이거나 노드 상한에 잘리면
     *  '나' 에 매달린다(rel='기억'). 그때는 버튼을 만들지 않는다. */
    function convIndex(g) {
        var ts = {}, title = {};
        g.nodes.forEach(function (x) {
            if (x.type === 'conv') { ts[x.id] = x.ts || 0; title[x.id] = x.name; }
        });
        var m = {};
        (g.edges || []).forEach(function (e) {
            if (e.rel !== '언급' || String(e.source).indexOf('conv:') !== 0) return;
            var cur = m[e.target];
            if (!cur) { cur = m[e.target] = { id: e.source, srcs: {} }; }
            cur.srcs[e.source] = 1;
            if ((ts[e.source] || 0) > (ts[cur.id] || 0)) cur.id = e.source;
        });
        Object.keys(m).forEach(function (k) {
            m[k].title = title[m[k].id] || '대화';
            m[k].n = Object.keys(m[k].srcs).length;
        });
        return m;
    }

    /** 대화 열기. openSessionById 는 세션 목록 캐시에 없으면 **조용히 아무 것도 안 한다** —
     *  기억 그래프에는 있는데 캐시엔 없는 대화가 실제로 있다(보관됨·목록 갱신 전).
     *  한 번 새로 받아 보고, 그래도 없으면 왜 안 열렸는지 말한다(무반응 금지). */
    function openConvSafe(cid) {
        if (!cid || !window.openSessionById) return;
        var has = function () {
            var L = ((window.MivisSessions || {}).list) || [];
            for (var i = 0; i < L.length; i++) if (L[i].id === cid) return true;
            return false;
        };
        if (has()) { window.openSessionById(cid); return; }
        var miss = function () {
            if (window.MivisNotify) {
                window.MivisNotify('warn', '대화를 열지 못했습니다', '목록에서 사라진 대화일 수 있습니다');
            }
        };
        if (!window.refreshSessionPanel) { miss(); return; }
        window.refreshSessionPanel().then(function () {
            if (has()) window.openSessionById(cid); else miss();
        }).catch(miss);
    }

    /** 절대 시각. 카드 머리의 '17분' 은 상대값이라 펼치면 정확한 때를 알려 준다. */
    function absTime(ts) {
        var v = Number(ts);
        if (!ts || !isFinite(v)) return '';
        var d = new Date(v > 1e12 ? v : v * 1000);
        var p = function (x) { return String(x).padStart(2, '0'); };
        return d.getFullYear() + '.' + p(d.getMonth() + 1) + '.' + p(d.getDate()) +
               ' ' + p(d.getHours()) + ':' + p(d.getMinutes());
    }

    /** 입력창에 넣을 문장. 반드시 원문(snippet)이다 — name 은 42자에서 잘린 라벨이라
     *  '…' 로 끝나는 반토막이 대화에 실려 간다. */
    function memText(node) {
        if (node.type === 'project' || node.type === 'doc') {
            return node.snippet ? (node.name + ' (' + node.snippet + ')') : node.name;
        }
        return node.snippet || node.name;
    }

    function renderMemFilter(all) {
        var box = $('mem-filter');
        if (!box) return;
        var counts = {};
        all.forEach(function (n) { counts[n.type] = (counts[n.type] || 0) + 1; });
        box.textContent = '';
        var mk = function (key, label) {
            var b = el('button', 'mchip' + (memType === key ? ' on' : ''), label);
            b.type = 'button';
            b.setAttribute('aria-pressed', String(memType === key));
            if (key) b.style.setProperty('--tone', 'var(' + MEM_TYPE[key].tone + ')');
            b.addEventListener('click', function () { memType = key; renderMemory(); });
            box.appendChild(b);
        };
        mk('', '전체 ' + all.length);
        Object.keys(MEM_TYPE).forEach(function (k) {
            if (counts[k]) mk(k, MEM_TYPE[k].ko + ' ' + counts[k]);
        });
    }

    /** 방금 펼친 본문을 목록 스크롤 안으로 들인다.
     *
     *  #mem-list 는 .bd(overflow-y:auto) 라 화면이 아니라 **좁은 박스 안에서** 잘린다.
     *  아래쪽 카드를 누르면 본문·버튼이 통째로 그 박스 밖에 생겨 "눌렸는데 아무 일도
     *  안 났다" 가 된다. 설정 아코디언의 revealAcc(settings_tab.js)와 같은 처리다.
     *  펼칠 때만 — 접을 때 스크롤을 건드리면 보던 자리가 튄다. */
    function revealCard(card, body) {
        var port = $('mem-list');
        if (!port) return;
        var pr = port.getBoundingClientRect(), br = body.getBoundingClientRect();
        if (br.top >= pr.top && br.bottom <= pr.bottom) return;      // 이미 다 보인다
        var cr = card.getBoundingClientRect();
        if (cr.height > pr.height) {
            port.scrollTop += (cr.top - pr.top) - 6;                 // 카드가 더 크면 위로 붙인다
        } else {
            port.scrollTop += (br.bottom - pr.bottom) + 10;
        }
    }

    /** 펼침 본문. **처음 펼칠 때 한 번만** 조립한다 — 카드 60개 × 버튼 3개를 검색어
     *  한 글자마다 만들면 입력이 무거워진다(기억 검색은 디바운스가 없다). */
    function buildMemBody(box, node, src) {
        var isApp = (node.type === 'doc' && node.meta === 'app');

        // ── 본문: 유형마다 '전문' 의 뜻이 다르다 ──
        if (node.type === 'conv') {
            // 대화 노드는 그래프가 제목·턴 수만 싣는다(본문 없음). 없는 걸 지어내지 않는다.
            box.appendChild(el('div', 'mem-full',
                (node.meta || '대화') + (absTime(node.ts) ? ' · ' + absTime(node.ts) : '')));
        } else if (node.type === 'project' || node.type === 'doc') {
            box.appendChild(el('div', 'mem-full mono', node.snippet || (isApp ? '앱' : node.name)));
        } else {
            box.appendChild(el('div', 'mem-full', node.snippet || node.name));   // 잘리지 않은 원문
        }

        if (src) {
            box.appendChild(el('div', 'memd-src',
                '출처 · ' + src.title + (src.n > 1 ? ' 외 ' + (src.n - 1) + '개 대화' : '')));
        }

        // ── 행선지 ──
        var acts = el('div', 'mem-acts');
        var add = function (label, tip, fn) {
            var b = el('button', 'mem-go', label);
            b.type = 'button';
            if (tip) b.title = tip;
            b.addEventListener('click', fn);
            acts.appendChild(b);
        };

        if (node.type === 'conv') {
            add('이어서 대화', '이 대화를 탭으로 엽니다', function () {
                openConvSafe(String(node.id).slice(5));
            });
        } else if (src) {
            add('이 대화 열기', src.title, function () {
                openConvSafe(String(src.id).slice(5));
            });
        }

        if (!isApp && (node.type === 'project' || node.type === 'doc') && node.snippet) {
            add('파일 패널에서 열기', node.snippet, function () {
                if (!window.mivisFsOpen) return;
                window.mivisFsOpen(node.snippet);
                // 하단 독이 접혀 있으면 이동해도 화면에 아무 일이 없다 — 펴 준다.
                // (setDock 은 비공개라 실제 버튼을 누른다. 접힘 설정도 같이 갱신돼야 맞다.)
                if (document.body.dataset.dock !== '1') {
                    var fold = $('btn-dock-fold');
                    if (fold) fold.click();
                }
                if (window.MivisNotify) window.MivisNotify('ok', '파일 패널로 이동했습니다', node.snippet);
            });
        }

        // 이 패널의 진짜 값어치. 기억을 지금 대화로 끌어온다 — 보내지는 않는다.
        // 사용자가 문장을 눈으로 보고 고쳐 보내야 무엇을 같이 보냈는지 알 수 있다.
        if (node.type !== 'conv') {
            add('대화에 넣기', '입력창에 넣습니다 (바로 보내지 않습니다)', function () {
                var ok = window.insertIntoChatInput && window.insertIntoChatInput(memText(node));
                if (!ok && window.MivisNotify) {
                    window.MivisNotify('warn', '입력창에 넣지 못했습니다', '대화 화면에서 다시 시도하세요');
                }
            });
        }

        add('그래프에서 보기', '지식 탭에서 이 노드를 강조합니다', function () {
            if (window.MivisGraph) window.MivisGraph.focus(node.id);   // FR-MEM-03
        });

        box.appendChild(acts);
    }

    function renderMemory() {
        var box = $('mem-list'), cnt = $('mem-count');
        if (!box) return;

        var g = window.MivisGraph && window.MivisGraph.data();
        if (!g) {
            box.textContent = '';
            box.appendChild(el('div', 'empty', '기억을 불러오는 중…'));
            if (cnt) cnt.textContent = '—';
            return;
        }

        // 인물은 목록에서 뺀다 — '나'와 캐릭터는 기억이 아니라 화자다.
        var all = g.nodes.filter(function (n) { return n.type !== 'person'; });
        renderMemFilter(all);

        // 그래프를 새로 받으면 없어진 노드가 생긴다 — 펼침 기록이 영영 남지 않게 턴다.
        var live = {};
        all.forEach(function (n) { live[n.id] = 1; });
        Object.keys(memOpen).forEach(function (k) { if (!live[k]) delete memOpen[k]; });

        var q = (($('mem-q') || {}).value || '').trim().toLowerCase();
        var hits = all.filter(function (n) {
            if (memType && n.type !== memType) return false;
            if (!q) return true;
            return (n.name + ' ' + (n.meta || '') + ' ' + (n.snippet || '')).toLowerCase().indexOf(q) !== -1;
        });
        // 최근 것 먼저, 시각이 없으면 연결 많은 순
        hits.sort(function (a, b) { return (b.ts || 0) - (a.ts || 0) || (b.degree - a.degree); });

        if (cnt) cnt.textContent = hits.length + ' / ' + all.length;
        box.textContent = '';
        if (!all.length) { box.appendChild(el('div', 'empty', '대화를 나누면 기억이 여기에 쌓입니다')); return; }
        if (!hits.length) { box.appendChild(el('div', 'empty', '검색 결과가 없습니다')); return; }

        var srcIdx = convIndex(g);          // 루프 밖에서 한 번. 카드마다 엣지를 훑지 않는다.

        hits.slice(0, 60).forEach(function (n) {
            var t = MEM_TYPE[n.type] || MEM_TYPE.concept;

            // 카드 전체가 <button> 이면 안에 행선지 버튼을 넣을 수 없다(중첩 금지).
            // 할 일 행(.tk)과 같은 구조로 간다 — div 껍데기 + 요약 버튼 + 진짜 버튼들.
            // --tone 은 반드시 이 껍데기에 심는다: 안쪽 .mem-tag(color-mix)와 hover 테두리가
            // 여기서 상속받는다.
            var card = el('div', 'mem');
            card.style.setProperty('--tone', 'var(' + t.tone + ')');

            var hit = el('button', 'mem-hit');
            hit.type = 'button';

            var h = el('div', 'mem-h');
            h.appendChild(el('span', 'mem-i'));                       // 유형 색 점
            h.appendChild(el('span', 'mem-t', n.name));
            h.appendChild(el('span', 'mem-m mono', ago(n.ts)));       // 경과시간
            hit.appendChild(h);

            var f = el('div', 'mem-f');
            f.appendChild(el('span', 'mem-tag', t.ko));               // 유형 태그
            if (n.meta) f.appendChild(el('span', 'mem-cat', n.meta)); // 분류(사실/목표/턴 수…)
            f.appendChild(el('span', 'mem-deg mono', '연결 ' + (n.degree || 0)));
            hit.appendChild(f);

            // 발췌 2줄. 펼치면 본문에 전문이 나오므로 CSS 가 이 줄을 숨긴다(중복 방지).
            if (n.snippet && n.snippet !== n.name) hit.appendChild(el('div', 'mem-s', n.snippet));
            hit.title = n.snippet || n.name;

            var body = el('div', 'mem-d');
            var open = !!memOpen[n.id];
            hit.setAttribute('aria-expanded', String(open));
            body.hidden = !open;
            if (open) { card.classList.add('open'); buildMemBody(body, n, srcIdx[n.id]); }

            hit.addEventListener('click', function () {
                var was = !body.hidden;
                if (was) { delete memOpen[n.id]; } else { memOpen[n.id] = true; }
                hit.setAttribute('aria-expanded', String(!was));
                body.hidden = was;
                card.classList.toggle('open', !was);
                if (!was && !body.firstChild) buildMemBody(body, n, srcIdx[n.id]);
                if (!was) revealCard(card, body);
            });

            card.appendChild(hit);
            card.appendChild(body);
            box.appendChild(card);
        });
    }

    /** epoch 초/밀리초 → '방금 · N분 · N시간 · N일'. 값이 없으면 '—'.
     *  백엔드가 ts 를 epoch 로 통일해 준다 — 여기서 ISO 문자열을 만나면 NaN 이 샌다. */
    function ago(ts) {
        var n = Number(ts);
        if (!ts || !isFinite(n)) return '—';
        var ms = Date.now() - (n > 1e12 ? n : n * 1000);
        if (ms < 0) return '방금';
        var m = Math.floor(ms / 60000);
        if (m < 1) return '방금';
        if (m < 60) return m + '분';
        var h = Math.floor(m / 60);
        return h < 24 ? h + '시간' : Math.floor(h / 24) + '일';
    }

    // ════════════════════ WIDGETS (§3.11) ════════════════════

    // ── 달력 ──
    function renderCal(marks) {
        var box = $('cal-grid');
        if (!box) return;
        box.textContent = '';
        var now = new Date();
        var y = now.getFullYear(), mo = now.getMonth(), today = now.getDate();
        var first = new Date(y, mo, 1).getDay();
        var days = new Date(y, mo + 1, 0).getDate();

        ['일', '월', '화', '수', '목', '금', '토'].forEach(function (d) {
            box.appendChild(el('span', 'cal-w', d));
        });
        for (var i = 0; i < first; i++) box.appendChild(el('span', 'cal-d pad'));
        for (var d2 = 1; d2 <= days; d2++) {
            var c = el('span', 'cal-d' + (d2 === today ? ' tdy' : ''), String(d2));
            if (marks && marks[d2]) c.classList.add('has');
            box.appendChild(c);
        }
    }

    var _calRetry = null;
    function loadCalendar() {
        // 재시도 타이머는 하나만 — 예전엔 '동기화 중' 3초 재시도가 5분 주기·인증 완료 때마다 하나씩 더 생겨
        // 동기화가 안 끝나는 동안 폴링이 계속 불었다(감사).
        if (_calRetry) { clearTimeout(_calRetry); _calRetry = null; }
        var st = $('cal-state'), list = $('agenda-list'), cnt = $('agenda-count');
        var a = api();
        if (!a || typeof a.calendar_today !== 'function') {
            if (st) st.textContent = '미연동';
            renderCal(null);
            return;
        }
        if (st) st.textContent = '동기화 중';     // FR-WDG-03 3상태
        a.calendar_today().then(function (r) {
            r = r || {};
            if (r.syncing) {
                // 백엔드가 아직 첫 조회를 못 끝냈다. '0건' 으로 굳히지 말고 곧 다시 묻는다
                // (다음 정기 폴링은 5분 뒤라 그때까지 틀린 값이 남는다).
                if (st) st.textContent = '동기화 중';
                if (cnt) cnt.textContent = '—';
                if (list) { list.textContent = ''; list.appendChild(el('div', 'empty', '캘린더 동기화 중…')); }
                _calRetry = setTimeout(loadCalendar, 3000);
                return;
            }
            if (!r.ok) {
                // 사유를 반드시 **목록에** 쓴다. 상태 칩만 '오류' 로 바꾸면 목록에는
                // 직전의 '오늘 일정이 없습니다' 가 그대로 남아, 사용자는 일정이 없는 줄 안다
                // (실제로 Calendar API 가 꺼져 있는데 그렇게 보였다).
                if (st) st.textContent = '오류';
                if (cnt) cnt.textContent = '—';
                if (list) {
                    list.textContent = '';
                    list.appendChild(el('div', 'empty', r.reason || '캘린더를 읽지 못했습니다'));
                }
                _upcoming = [];
                renderCal(null);
                refreshStatus();
                return;
            }
            if (!r.connected) {
                if (st) st.textContent = '미연동';
                if (list) { list.textContent = ''; list.appendChild(el('div', 'empty', r.reason || '캘린더가 연결되지 않았습니다')); }
                if (cnt) cnt.textContent = '—';
                renderCal(null);
                return;
            }
            if (st) st.textContent = '연동됨';
            var ev = r.today || [];
            if (cnt) cnt.textContent = ev.length + '건';
            if (list) {
                list.textContent = '';
                if (!ev.length) list.appendChild(el('div', 'empty', '오늘 일정이 없습니다'));
                ev.forEach(function (e) {
                    var row = el('div', 'ev');
                    row.appendChild(el('span', 'ev-t mono', e.all_day ? '종일' : hhmm(e.start)));
                    row.appendChild(el('span', 'ev-n', e.title));
                    list.appendChild(row);
                });
            }
            _upcoming = (r.upcoming || []).map(function (e) {
                return { title: e.title, at: e.all_day ? null : Date.parse(e.start) };
            }).filter(function (e) { return e.at; });
            renderCal(null);
            refreshStatus();
        }).catch(function () { if (st) st.textContent = '오류'; renderCal(null); });
    }
    function hhmm(iso) {
        var d = new Date(iso);
        if (isNaN(d)) return '—';
        return String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0');
    }

    var _upcoming = [];
    /** 상단 상태 2순위(30분 내 일정)가 읽는다. 없으면 null. */
    window.MivisNextEvent = function () {
        var now = Date.now(), best = null;
        _upcoming.forEach(function (e) {
            var min = Math.round((e.at - now) / 60000);
            if (min >= 0 && (!best || min < best.min)) best = { title: e.title, min: min };
        });
        return best;
    };

    // ── 날씨 (FR-WDG-01) ──
    // 지역·기온·상태·최고/최저·습도·미세먼지. 미세먼지는 등급명을 함께 쓴다(P-3 색 단독 금지).

    // ── 날씨 아이콘 ────────────────────────────────────────────────────────
    // 라인아트 SVG — apps.js / shell.js 와 같은 계열(stroke 1.7, 24 그리드).
    // 이모지를 쓰지 않는다: 폰트마다 모양·색이 제각각이라 다른 아이콘과 안 어울린다
    // (설계서 NFR-VIS-03).
    var WX_ICONS = {
        sun:     '<circle cx="12" cy="12" r="4.2"/>'
               + '<path d="M12 2.5v2.2M12 19.3v2.2M2.5 12h2.2M19.3 12h2.2'
               + 'M5.3 5.3l1.6 1.6M17.1 17.1l1.6 1.6M18.7 5.3l-1.6 1.6M6.9 17.1l-1.6 1.6"/>',
        // 해 + 구름(대체로 맑음 / 구름 조금)
        suncloud: '<circle cx="8.5" cy="8" r="3.1"/>'
               + '<path d="M8.5 2.4v1.6M3 8H1.4M4.6 4.1 3.5 3M12.4 4.1 13.5 3"/>'
               + '<path d="M17.5 20H8.6a3.6 3.6 0 0 1-.3-7.2 5 5 0 0 1 9.4 1.3 2.9 2.9 0 0 1-.2 5.9Z"/>',
        cloud:   '<path d="M17.5 19H7.8a4 4 0 0 1-.4-8 5.5 5.5 0 0 1 10.4 1.4A3.2 3.2 0 0 1 17.5 19Z"/>',
        fog:     '<path d="M17 13.5H7.6a3.6 3.6 0 0 1-.3-7.2 5 5 0 0 1 9.4 1.3 2.9 2.9 0 0 1 .3 5.9Z"/>'
               + '<path d="M4 17.5h16M6.5 21h11"/>',
        rain:    '<path d="M17 13.5H7.6a3.6 3.6 0 0 1-.3-7.2 5 5 0 0 1 9.4 1.3 2.9 2.9 0 0 1 .3 5.9Z"/>'
               + '<path d="M8.5 17l-1 3.2M12.5 17l-1 3.2M16.5 17l-1 3.2"/>',
        snow:    '<path d="M17 13.5H7.6a3.6 3.6 0 0 1-.3-7.2 5 5 0 0 1 9.4 1.3 2.9 2.9 0 0 1 .3 5.9Z"/>'
               + '<path d="M8 18.4h1.6M8.8 17.6v1.6M14.4 18.4H16M15.2 17.6v1.6M11.2 21h1.6M12 20.2v1.6"/>',
        thunder: '<path d="M17 12.5H7.6a3.6 3.6 0 0 1-.3-7.2 5 5 0 0 1 9.4 1.3 2.9 2.9 0 0 1 .3 5.9Z"/>'
               + '<path d="m12.6 15-3 4.2h3l-1.2 3.3"/>',
    };

    // WMO 코드 → 아이콘 키. weather_client.py 의 WMO 표와 짝이다 —
    // 거기 코드를 추가하면 여기도 함께 봐야 한다(안 그러면 조용히 구름으로 떨어진다).
    function wxIconKey(code) {
        if (code == null) return null;
        var c = Number(code);
        if (c === 0) return 'sun';
        if (c === 1 || c === 2) return 'suncloud';
        if (c === 3) return 'cloud';
        if (c === 45 || c === 48) return 'fog';
        if (c >= 51 && c <= 67) return 'rain';      // 이슬비·비·언 비
        if (c >= 71 && c <= 77) return 'snow';      // 눈·싸락눈
        if (c >= 80 && c <= 82) return 'rain';      // 소나기
        if (c === 85 || c === 86) return 'snow';    // 소낙눈
        // ⚠ 위끝을 막는다. `c >= 95` 로 열어 두면 표에 없는 미래 코드(100 등)가
        //   전부 뇌우가 된다 — 모르는 날씨를 번개로 그리는 건 거짓말에 가깝다.
        if (c >= 95 && c <= 99) return 'thunder';   // 뇌우
        return 'cloud';                             // 모르는 코드는 무난한 쪽으로
    }

    function wxIconEl(code) {
        var key = wxIconKey(code);
        if (!key) return null;
        var span = el('div', 'wx-ico wx-ico-' + key);
        span.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" '
            + 'stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">'
            + WX_ICONS[key] + '</svg>';   // 신뢰된 정적 SVG (위 상수)
        span.setAttribute('aria-hidden', 'true');
        return span;
    }

    function renderWeather(w) {
        var box = $('wx-body'), place = $('wx-place');
        if (!box) return;
        box.textContent = '';
        if (!w || !w.ok) {
            if (place) place.textContent = '—';
            box.appendChild(el('div', 'empty', (w && w.reason) || '날씨를 가져오지 못했습니다'));
            return;
        }
        if (place) place.textContent = w.place || '';

        var top = el('div', 'wx-top');
        // 아이콘 → 온도 → 상태 순. 아이콘이 없으면(코드 미제공) 그 자리를 비우고
        // 나머지는 예전 그대로 흐른다.
        var ico = wxIconEl(w.code);
        if (ico) top.appendChild(ico);
        top.appendChild(el('span', 'wx-t', w.temp != null ? Math.round(w.temp) + '°' : '—'));
        var side = el('div', 'wx-side');
        side.appendChild(el('span', 'wx-c', w.condition || '—'));
        if (w.tmax != null && w.tmin != null) {
            side.appendChild(el('span', 'wx-mm mono',
                '최고 ' + Math.round(w.tmax) + '° · 최저 ' + Math.round(w.tmin) + '°'));
        }
        top.appendChild(side);
        box.appendChild(top);

        var rows = el('div', 'wx-rows');
        var add = function (k, v, grade) {
            if (v == null) return;
            var r = el('div', 'wx-r');
            r.appendChild(el('span', 'wx-k', k));
            r.appendChild(el('span', 'wx-v mono', v));
            if (grade) r.appendChild(el('span', 'wx-g ' + gradeCls(grade), grade));
            rows.appendChild(r);
        };
        add('체감', w.feels != null ? Math.round(w.feels) + '°' : null);
        add('습도', w.humidity != null ? w.humidity + '%' : null);
        add('미세먼지', w.pm10 != null ? Math.round(w.pm10) + ' ㎍/㎥' : null, w.pm10_grade);
        add('초미세', w.pm25 != null ? Math.round(w.pm25) + ' ㎍/㎥' : null, w.pm25_grade);
        box.appendChild(rows);
    }
    function gradeCls(g) {
        return g === '좋음' ? 'g-ok' : g === '보통' ? 'g-mid' : g === '나쁨' ? 'g-bad' : 'g-worst';
    }

    function loadWeather() {
        var a = api();
        if (!a || typeof a.weather !== 'function') {
            renderWeather({ ok: false, reason: '날씨를 아직 불러올 수 없습니다' });
            return;
        }
        a.weather().then(renderWeather).catch(function () {
            renderWeather({ ok: false, reason: '날씨를 가져오지 못했습니다' });
        });
    }

    // ── 오늘의 목표 (FR-WDG-04~07) ──
    var GOAL_KEY = 'mivis.ui.goals';
    var goals = { day: todayKey(), items: [] };

    function loadGoals() {
        var g = lsGet(GOAL_KEY, null);
        // FR-WDG-05 — 자정에 전체 초기화. 이월하지 않는다(실패 목표가 쌓이면 역효과).
        if (g && g.day === todayKey()) goals = g;
        else {
            var had = g && g.items && g.items.length;
            goals = { day: todayKey(), items: [] };
            lsSet(GOAL_KEY, goals);
            if (had && window.MivisNotify) window.MivisNotify('info', '오늘의 목표가 초기화됐습니다', '이월하지 않습니다');
        }
    }
    function saveGoals() { lsSet(GOAL_KEY, goals); }

    function renderGoals() {
        var box = $('goal-list'), stat = $('goal-stat'), fill = $('goal-fill'), add = $('goal-add');
        if (!box) return;
        box.textContent = '';
        var done = goals.items.filter(function (g) { return g.done; }).length;
        var n = goals.items.length;
        if (stat) stat.textContent = n ? (done + ' / ' + n + ' 달성 · ' + Math.round(done / n * 100) + '%') : '0 / 0';
        if (fill) fill.style.width = n ? (done / n * 100) + '%' : '0%';
        if (add) add.hidden = n >= 5;         // FR-WDG-04 5개 넘으면 추가 버튼을 감춘다

        if (!n) { box.appendChild(el('div', 'empty', '오늘 이루고 싶은 것을 적어 두세요')); return; }
        goals.items.forEach(function (g) {
            var row = el('div', 'gi' + (g.done ? ' done' : ''));
            var ck = document.createElement('input');
            ck.type = 'checkbox'; ck.checked = !!g.done;
            ck.setAttribute('aria-label', g.text);
            ck.addEventListener('change', function () { g.done = ck.checked; saveGoals(); renderGoals(); });
            row.appendChild(ck);
            row.appendChild(el('span', 'gi-t', g.text));
            var x = el('button', 'gi-x', '✕');
            x.type = 'button'; x.setAttribute('aria-label', '삭제');
            x.addEventListener('click', function () {
                goals.items = goals.items.filter(function (o) { return o !== g; });
                saveGoals(); renderGoals();
            });
            row.appendChild(x);
            box.appendChild(row);
        });
    }

    function initGoals() {
        loadGoals(); renderGoals();
        var add = $('goal-add');
        if (add) add.addEventListener('click', function () {
            if (goals.items.length >= 5) return;
            inlineAdd($('goal-list'), function (v) {
                v = String(v || '').trim();
                if (!v) return;
                goals.items.push({ text: v.slice(0, 40), done: false });
                saveGoals(); renderGoals();
            }, '목표');
        });
        // 날짜가 넘어가면 초기화 — 상주 앱이라 자정을 반드시 넘긴다.
        setInterval(function () { if (goals.day !== todayKey()) { loadGoals(); renderGoals(); } }, 60000);
    }

    // ── 프로필 (FR-WDG-08) ──
    //
    // 이 카드는 오랫동안 죽어 있었다 — get_config 라는 브리지 메서드를 불렀는데
    // 그런 건 어디에도 정의된 적이 없어서 가드에 걸려 항상 조용히 빠져나갔다.
    // 정본은 settings_get_config 이고 {ok, config} 를 돌려준다.
    function loadProfile() {
        var a = api();
        if (!a || typeof a.settings_get_config !== 'function') return;
        a.settings_get_config().then(function (res) {
            var u = ((res && res.config && res.config.user) || {});
            var nm = $('profile-name'), r = $('profile-role');
            if (nm) nm.textContent = u.name || '사용자';
            if (r) r.textContent = u.job || '—';
            paintProfileAvatar(u.name || '');
        }).catch(function () { /* 설정을 못 읽으면 기본값 유지 */ });
    }

    /** 프로필 카드 아바타. 이미지는 chat.js 가 들고 있는 푸시 값에서 온다. */
    function paintProfileAvatar(name) {
        var av = $('profile-av');
        if (!av) return;
        var u = window.mivisUser || {};
        av.textContent = '';
        if (u.avatarUrl) {
            var im = document.createElement('img');
            im.alt = '';
            im.onerror = function () { av.textContent = (name || u.name || '나').slice(0, 1); };
            im.setAttribute('src', u.avatarUrl);
            av.appendChild(im);
        } else {
            av.textContent = (name || u.name || '나').slice(0, 1);
        }
    }

    // 백엔드가 프로필을 푸시하면 chat.js 가 이걸 불러 카드도 함께 갱신한다.
    window.MivisRefreshProfileCard = function () {
        var u = window.mivisUser || {};
        var nm = $('profile-name'), r = $('profile-role');
        if (nm && u.name) nm.textContent = u.name;
        if (r && u.job) r.textContent = u.job;
        paintProfileAvatar(u.name || '');
    };

    // ════════════════════ 오디오 (§3.12 FR-AUD) ════════════════════
    //
    // 렌더러는 TTS 오디오를 **캡처할 수 없다**(Python 프로세스의 mixer 가 재생한다).
    // 대신 voice.py 가 재생 중 창 단위 RMS 를 계산해 밀어 준다. 그래서 여기 뜨는 값은
    // 지어낸 파형이 아니라 **실제로 나가고 있는 소리의 크기**다.
    //
    // 웹 콘텐츠도 지금은 실측이다 — audio_sources.js 가 웹뷰 **안에서** captureStream +
    // AnalyserNode 를 돌려 RMS 를 얻고, 덕킹도 페이지 안 volume 을 직접 낮춰 실제 감쇠다.
    // (이 주석은 한동안 '웹은 레벨을 얻을 수 없다' 라고 적혀 있었는데, 그 뒤 방법이 생겼다.)
    // 화면을 그리는 쪽은 audio_panel.js 다. 여기서는 아래 세 id 만 만진다.

    var audioIdleTimer = 0;
    var DUCK_KEY = 'mivis.ui.duck';
    var duckEnabled = lsGet(DUCK_KEY, true);   // 기본 켬 — 말할 때 음악이 겹치면 둘 다 안 들린다

    // ── 덕킹은 레벨을 그대로 따라가면 안 된다 (실제로 출렁였다) ──
    // 들어오는 값은 **순간 RMS** 다. 말에는 낱말 사이 공백이 있어 말하는 중에도 수시로
    // 0 근처로 떨어지고, 게다가 voice.py 는 프래그먼트가 끝날 때마다 0 을 강제로 보낸다
    // (문장 하나가 여러 프래그먼트다). 그걸 그대로 duck(false) 로 옮기면 음악이 문장마다,
    // 낱말마다 올라갔다 내려간다 — 켜 둔 것만 못하다.
    //
    // 그래서 압축기와 같은 방식으로 나눈다: **켜기는 즉시**(말이 시작되면 바로 비켜야 한다),
    // **끄기는 유예 뒤에**. 늦게 푸는 것은 안 들리지만 일찍 푸는 것은 바로 들린다.
    var DUCK_RELEASE_MS = 1200;
    var duckRelease = 0;

    function driveDuck(lvl) {
        if (!window.MivisAudio) return;
        if (!duckEnabled) return;
        if (lvl > 0.02) {
            if (duckRelease) { clearTimeout(duckRelease); duckRelease = 0; }
            try { window.MivisAudio.duck(true); } catch (e) { /* noop */ }
            return;
        }
        if (duckRelease) return;                  // 이미 푸는 중 — 타이머를 새로 걸지 않는다
        duckRelease = setTimeout(function () {
            duckRelease = 0;
            try { window.MivisAudio.duck(false); } catch (e) { /* noop */ }
        }, DUCK_RELEASE_MS);
    }

    /** 덕킹을 끌 때는 유예를 기다리지 않고 즉시 되돌린다. */
    function duckOffNow() {
        if (duckRelease) { clearTimeout(duckRelease); duckRelease = 0; }
        if (window.MivisAudio) { try { window.MivisAudio.duck(false); } catch (e) { /* noop */ } }
    }

    /** Py→JS 푸시 수신(app.py _tts_level_event). 0~1. */
    window.mivisAudioLevel = function (v) {
        var lvl = Math.max(0, Math.min(1, Number(v) || 0));

        // 1) 오디오 패널 — 재생 상태 + 레벨 바
        var row = $('src-tts'), st = $('src-tts-state'), bar = $('src-tts-bar');
        if (row) row.classList.toggle('on', lvl > 0.02);
        if (st) st.textContent = lvl > 0.02 ? '재생 중' : '대기';
        if (bar) bar.style.transform = 'scaleX(' + lvl.toFixed(3) + ')';

        // 2) 립싱크 — Live2D 가 올라와 있을 때만(Core 부재 시 MivisLive2D 자체가 없다)
        if (window.MivisLive2D && typeof window.MivisLive2D.setMouth === 'function') {
            try { window.MivisLive2D.setMouth(lvl); } catch (e) { /* noop */ }
        }

        // 3) 덕킹(FR-AUD-04) — 말하는 동안 웹 소리를 낮춘다.
        driveDuck(lvl);

        // 4) 푸시가 끊겨도 '재생 중'으로 굳지 않게 — 마지막 값 뒤 400ms 면 대기로 되돌린다.
        if (audioIdleTimer) clearTimeout(audioIdleTimer);
        if (lvl > 0.02) {
            audioIdleTimer = setTimeout(function () { window.mivisAudioLevel(0); }, 400);
        }
    };

    // ════════════════════ CONSOLE 2탭 (FR-BOT-03~06) ════════════════════

    var ctab = 'console';
    function setConsoleTab(name) {
        ctab = name;
        Array.prototype.forEach.call(document.querySelectorAll('.dtab [data-ct]'), function (b) {
            b.setAttribute('aria-selected', String(b.getAttribute('data-ct') === name));
        });
        var c = $('cons-console'), e = $('cons-event');
        if (c) c.hidden = (name !== 'console');
        if (e) e.hidden = (name !== 'event');
        var dot = $('ev-dot');
        if (dot && name === 'event') dot.hidden = true;
    }

    function initConsole() {
        var strip = document.querySelector('.dtab');
        if (strip) strip.addEventListener('click', function (ev) {
            var b = ev.target.closest && ev.target.closest('[data-ct]');
            if (b) setConsoleTab(b.getAttribute('data-ct'));
        });
        var clr = $('console-clear');
        if (clr) clr.addEventListener('click', function () {
            // FR-BOT-04 — Clear 는 활성 탭에만 적용한다
            if (ctab === 'console') {
                var out = $('term-output');
                if (out) out.textContent = '';
            } else if (window.__mivisClearLiveLog) {
                window.__mivisClearLiveLog();
            }
        });

        // FR-BOT-05 — 비활성 탭에 이벤트가 오면 라벨을 점등한다
        var prev = window.__mivisLiveLog;
        window.__mivisLiveLog = function () {
            if (typeof prev === 'function') { try { prev.apply(null, arguments); } catch (e) { /* noop */ } }
            var dot = $('ev-dot');
            if (dot && ctab !== 'event') dot.hidden = false;
        };
    }

    // ════════════════════ 외부 신호 ════════════════════

    function wrap(name, after) {
        var orig = window[name];
        window[name] = function () {
            var r;
            if (typeof orig === 'function') r = orig.apply(this, arguments);
            try { after.apply(null, arguments); } catch (e) { /* noop */ }
            return r;
        };
    }

    function bindSignals() {
        // TTS 학습 = 총량을 아는 유일한 AI 작업 (FR-TSK-05)
        // 기억 그래프가 준비되면 카드 목록을 채운다. 그래프를 아직 안 봤어도
        // 패널은 보여야 하므로 여기서 로드를 촉발한다(백엔드 호출은 그래프 모듈 한 곳).
        if (window.MivisGraph) {
            window.MivisGraph.onLoad(renderMemory);
            window.MivisGraph.ensure();
        }
    }

    document.addEventListener('DOMContentLoaded', function () {
        initTasks();
        initGoals();
        initConsole();
        renderCal(null);
        renderMemory();

        var mq = $('mem-q');
        if (mq) mq.addEventListener('input', renderMemory);
        if (mq) mq.addEventListener('keydown', function (e) {
            if (composing(e)) return;
            if (e.key === 'Escape') { mq.value = ''; renderMemory(); }
        });

        var duckBtn = $('btn-duck');
        if (duckBtn) {
            var paintDuck = function () {
                duckBtn.setAttribute('aria-pressed', String(duckEnabled));
                duckBtn.classList.toggle('on', duckEnabled);
            };
            paintDuck();
            duckBtn.addEventListener('click', function () {
                duckEnabled = !duckEnabled;
                lsSet(DUCK_KEY, duckEnabled);
                paintDuck();
                // 끄면 우리가 낮춰 둔 소리를 즉시 되돌린다(유예 타이머도 취소).
                if (!duckEnabled) duckOffNow();
            });
        }

        var pe = $('profile-edit');
        if (pe) pe.addEventListener('click', function () {
            if (typeof window.handleSettings === 'function') window.handleSettings();
        });

        setTimeout(bindSignals, 160);
        // 백엔드가 준비된 **뒤에** 부른다. 예전엔 1800ms 를 찍어 두고 기다렸는데, 실측상
        // 서비스 초기화는 그보다 8.6초 늦게 끝나서 첫 조회가 대체로 헛방이었다.
        // boot_screen.js 가 window.bootDone() 을 받으면 'mivis:boot-done' 을 던진다.
        var loaded = false;
        var firstLoad = function () {
            if (loaded) return;
            loaded = true;
            loadCalendar(); loadProfile(); loadWeather(); loadTasks(false);
        };
        if (window.__mivisBootDone) firstLoad();
        else document.addEventListener('mivis:boot-done', firstLoad, { once: true });
        // 안전망: 부팅이 끝났다는 신호가 영영 안 오더라도(백엔드 사망 등) 위젯은 시도한다.
        // 이게 없으면 예전의 무조건 1800ms 보다 오히려 나빠진다 — 아무것도 안 뜬다.
        setTimeout(firstLoad, 60000);
        setInterval(loadCalendar, 5 * 60 * 1000);   // 폴링 5분 (§5.4 — 데스크톱은 푸시 불가)
        setInterval(loadWeather, 15 * 60 * 1000);   // 백엔드 캐시와 같은 주기
        setInterval(function () { loadTasks(false); }, 5 * 60 * 1000);   // §5.4 폴링 5분
    });
})();
