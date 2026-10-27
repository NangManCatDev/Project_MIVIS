/**
 * MIVIS — 파일 탭. 하단 파일 패널(fs_browser.js)과 같은 파일을 **창 하나 크기로** 다룬다.
 *
 * 왜 따로 있나 — 빅픽처 모드(덱의 기본 화면)는 하단 독을 걷는다. 그러면 파일 패널이 없어져 덱에서
 * 파일을 만질 곳이 사라진다. 이 탭은 앱 타일('파일')로 열리고, 빅픽처에선 창 전체를 쓴다.
 *
 * 열기는 fs_browser.js 의 것을 그대로 쓴다(텍스트 편집기 · 이미지/음악/영상 뷰어 · PDF 학습).
 * 이름 바꾸기 · 새 폴더 · 새 메모 · 복사/잘라내기/붙여넣기 · 휴지통 — 사람이 누르는 동작이고
 * Electron 메인의 fs_ops.js 가 한다(AI 도구가 아니다. 지우기는 휴지통으로만).
 * 하단 파일 패널의 우클릭 메뉴도 같은 동작을 쓴다(window.MivisFsOps).
 */
'use strict';

(function () {
    var PID = 'pane-files';
    var state = { path: '', parent: null, home: '', entries: [], q: '', error: '' };
    var clip = null;             // { op: 'copy'|'cut', path, name }

    function $(id) { return document.getElementById(id); }
    function api() { return (window.pywebview && window.pywebview.api) || null; }
    function ui() { return window.MivisFsUi || null; }
    function el(tag, cls, text) {
        var e = document.createElement(tag);
        if (cls) e.className = cls;
        if (text != null) e.textContent = text;
        return e;
    }
    function svg(d, sw) {
        return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="' + (sw || 1.7) +
               '" stroke-linecap="round" stroke-linejoin="round">' + d + '</svg>';
    }
    var IC = {
        home: svg('<path d="M3 10.5 12 3l9 7.5"/><path d="M5 9.5V20h14V9.5"/>'),
        up: svg('<path d="M12 19V5"/><path d="m5 12 7-7 7 7"/>'),
        refresh: svg('<path d="M21 12a9 9 0 1 1-3-6.7"/><path d="M21 4v5h-5"/>'),
        newdir: svg('<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"/><path d="M12 11v6M9 14h6"/>'),
        newfile: svg('<path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8Z"/><path d="M14 3v5h5M12 12v6M9 15h6"/>'),
        paste: svg('<rect x="6" y="4" width="12" height="17" rx="2"/><path d="M9 4V3h6v1M9 11h6M9 15h4"/>'),
        drive: svg('<rect x="3" y="13" width="18" height="7" rx="2"/><path d="M5 13 7 5h10l2 8M7 16.5h.01"/>'),
        star: svg('<path d="m12 3 2.6 5.6 6.1.8-4.5 4.2 1.2 6-5.4-3-5.4 3 1.2-6L3.3 9.4l6.1-.8Z"/>'),
        folder: svg('<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"/>')
    };

    // ════════════════════ 대화상자 (이름 입력 · 확인) ════════════════════
    // window.prompt 는 Electron 에 없다. 한글 조합 중의 Enter/Esc 는 가로채지 않는다 — 가로채면
    // 마지막 글자가 씹히거나 조합 중간 글자가 이름이 된다(hangul-ime-input-handling).
    function dialog(o) {
        return new Promise(function (resolve) {
            var scrim = el('div', 'fxd-scrim');
            var box = el('div', 'fxd' + (o.danger ? ' danger' : ''));
            box.setAttribute('role', 'dialog');
            box.setAttribute('aria-modal', 'true');
            box.appendChild(el('h3', null, o.title));
            if (o.text) box.appendChild(el('p', null, o.text));
            var input = null;
            if (o.input) {
                input = el('input', 'fxd-in');
                input.type = 'text';
                input.value = o.value || '';
                input.spellcheck = false;
                input.setAttribute('aria-label', o.title);
                box.appendChild(input);
            }
            var err = el('div', 'fxd-err');
            box.appendChild(err);
            var acts = el('div', 'fxd-acts');
            var no = el('button', 'fxd-b', '취소');
            no.type = 'button';
            var yes = el('button', 'fxd-b ok', o.ok || '확인');
            yes.type = 'button';
            acts.appendChild(no);
            acts.appendChild(yes);
            box.appendChild(acts);
            scrim.appendChild(box);
            document.body.appendChild(scrim);

            var done = false, busy = false;
            function finish(v) {
                if (done) return;
                done = true;
                scrim.remove();
                resolve(v);
            }
            // submit 이 있으면 백엔드가 받아들일 때까지 닫지 않는다 — 거절 사유(쓸 수 없는 글자·같은 이름)를
            // 이 상자 안에 보이고 고치게 한다. 알림 종에만 넣으면 사용자는 왜 안 됐는지 못 본다.
            function accept() {
                if (busy) return;
                var v = input ? input.value.trim() : true;
                if (input && !v) { err.textContent = '이름을 적어 주세요'; input.focus(); return; }
                if (!o.submit) { finish(v); return; }
                busy = true;
                yes.disabled = true;
                err.textContent = '';
                Promise.resolve(o.submit(v)).then(function (r) {
                    busy = false;
                    yes.disabled = false;
                    if (r && r.ok) { finish(r); return; }
                    err.textContent = (r && r.error) || '하지 못했습니다';
                    if (input) input.focus();
                });
            }
            yes.addEventListener('click', accept);
            no.addEventListener('click', function () { finish(null); });
            scrim.addEventListener('mousedown', function (e) { if (e.target === scrim) finish(null); });
            box.addEventListener('keydown', function (e) {
                if (e.isComposing || e.keyCode === 229) return;
                // Enter 는 **이름 칸에서만** 확인이다. 단추에 포커스가 있으면 그 단추가 눌리게 둔다 — 예전엔 상자 어디서든
                // Enter 가 accept 였고 preventDefault 로 단추 클릭까지 막아서, '취소'에 포커스를 두고 Enter 를 쳐도
                // 전원이 꺼지고 휴지통으로 갔다(감사 실측).
                if (e.key === 'Enter' && e.target === input) { e.preventDefault(); accept(); }
                else if (e.key === 'Escape') { e.preventDefault(); finish(null); }
            });
            setTimeout(function () {
                // 위험한 확인(전원·휴지통)은 처음 포커스를 '취소'에 둔다 — 무심코 친 Enter 가 실행이 되지 않게.
                if (!input) { (o.danger ? no : yes).focus(); return; }
                input.focus();
                // 이름 바꾸기는 확장자 앞까지만 고른다(탐색기와 같다) — 확장자를 실수로 지우지 않게.
                var dot = o.selectStem ? input.value.lastIndexOf('.') : -1;
                input.setSelectionRange(0, dot > 0 ? dot : input.value.length);
            }, 0);
        });
    }
    /** 이름 입력. submit(name) → {ok,…}|{ok:false,error} — 거절되면 상자 안에 사유를 보이고 기다린다. */
    function ask(title, value, ok, opts) {
        return dialog({ title: title, input: true, value: value, ok: ok, selectStem: !!(opts && opts.stem),
                        submit: opts && opts.submit });
    }
    function confirmBox(title, text, ok, danger) {
        return dialog({ title: title, text: text, ok: ok, danger: danger }).then(function (v) { return v === true; });
    }

    // ════════════════════ 동작 ════════════════════
    // 결과는 화면 아래 잠깐 뜨는 글로 알린다(파일 탭·하단 파일 패널 어디서 눌렀든 보이게).
    // 알림 종(MivisNotify)은 목록에만 쌓이고 화면에 뜨지 않아 실패를 놓친다 — 실패는 둘 다에 남긴다.
    var toastEl = null, toastTimer = 0;
    function toast(text, kind) {
        if (!toastEl) {
            toastEl = el('div', 'fx-toast');
            toastEl.setAttribute('role', 'status');
            toastEl.setAttribute('aria-live', 'polite');
            document.body.appendChild(toastEl);
        }
        toastEl.textContent = text;
        toastEl.className = 'fx-toast on' + (kind ? ' ' + kind : '');
        clearTimeout(toastTimer);
        toastTimer = setTimeout(function () { toastEl.className = 'fx-toast' + (kind ? ' ' + kind : ''); },
                                kind === 'err' ? 6000 : 2600);
    }
    function call(m, args) {
        var a = api();
        if (!a || typeof a[m] !== 'function') {
            return Promise.resolve({ ok: false, error: '이 화면에서는 파일을 다룰 수 없습니다' });
        }
        return Promise.resolve(a[m].apply(a, args)).catch(function (e) { return { ok: false, error: String(e) }; });
    }
    function refreshAll() {
        if (ui()) ui().refresh();
        if ($(PID)) load(state.path);
    }
    function result(r, okText) {
        if (r && r.ok) {
            if (r.warning) toast(r.warning, 'warn');
            else if (okText) toast(okText);
        } else {
            var why = (r && r.error) || '알 수 없는 이유';
            toast('하지 못했습니다 — ' + why, 'err');
            if (window.MivisNotify) window.MivisNotify('err', '파일 작업을 못 했습니다', why);
        }
        refreshAll();
        return r;
    }
    function sepOf(p) { return String(p).indexOf('\\') >= 0 ? '\\' : '/'; }
    function under(p, base) {
        if (p === base) return true;
        var s = sepOf(base);
        return p.indexOf(base.charAt(base.length - 1) === s ? base : base + s) === 0;
    }
    /** 그 경로(폴더면 그 안까지)의 열린 탭을 닫는다. 저장 안 한 편집 탭이 있으면 닫지 않고 사유를 돌려준다. */
    var DIRTY = '저장하지 않은 편집 탭이 열려 있습니다 — 먼저 저장하거나 닫아 주세요';
    function release(path) {
        var u = ui();
        if (!u) return '';
        var open = u.openTabs().filter(function (t) { return under(t.path, path); });
        if (open.some(function (t) { return t.dirty; })) return DIRTY;
        open.forEach(function (t) { u.closeTab(t.path); });
        return '';
    }

    function doRename(entry) {
        return ask('이름 바꾸기', entry.name, '바꾸기', { stem: !entry.is_dir, submit: function (n) {
            if (n === entry.name) return { ok: true, same: true };
            var why = release(entry.path);
            return why ? { ok: false, error: why } : call('fs_rename', [entry.path, n]);
        } }).then(function (r) { if (r && r.ok && !r.same) result(r, '이름을 바꿨습니다'); return r; });
    }
    function doMkdir(dir) {
        return ask('새 폴더', '새 폴더', '만들기', { submit: function (n) { return call('fs_mkdir', [dir, n]); } })
            .then(function (r) { if (r && r.ok) result(r, '폴더를 만들었습니다'); return r; });
    }
    function doNewFile(dir) {
        return ask('새 메모', '새 메모.txt', '만들기', { stem: true, submit: function (n) { return call('fs_new_file', [dir, n]); } })
            .then(function (r) {
                if (r && r.ok) {
                    result(r, '메모를 만들었습니다');
                    if (ui()) ui().open(r.path);                   // 만들고 바로 편집기로
                }
                return r;
            });
    }
    function doTrash(entry) {
        var what = entry.is_dir ? "'" + entry.name + "' 폴더와 그 안의 모든 것" : "'" + entry.name + "'";
        return confirmBox('휴지통으로 보낼까요?', what + ' — 휴지통에서 되살릴 수 있습니다.', '휴지통으로', true)
            .then(function (ok) {
                if (!ok) return null;
                var why = release(entry.path);
                if (why) return result({ ok: false, error: why });
                if (clip && under(clip.path, entry.path)) { clip = null; syncPaste(); }
                return call('fs_trash', [entry.path]).then(function (r) { return result(r, '휴지통으로 보냈습니다'); });
            });
    }
    function setClip(op, entry) {
        clip = { op: op, path: entry.path, name: entry.name };
        syncPaste();
        renderGrid();                                          // 잘라낸 것은 흐리게
        toast((op === 'cut' ? '잘라냈습니다' : '복사했습니다') + " — '" + entry.name + "' · 넣을 폴더에서 붙여넣기");
    }
    function doPaste(dir) {
        if (!clip) return Promise.resolve(null);
        var c = clip;
        var why = c.op === 'cut' ? release(c.path) : '';
        if (why) return Promise.resolve(result({ ok: false, error: why }));
        return call(c.op === 'cut' ? 'fs_move' : 'fs_copy', [c.path, dir]).then(function (r) {
            if (r && r.ok && c.op === 'cut') { clip = null; syncPaste(); }
            return result(r, c.op === 'cut' ? '옮겼습니다' : '붙여 넣었습니다');
        });
    }

    window.MivisFsOps = {
        /** 파일·폴더 하나의 우클릭 메뉴 (fs_browser.js showContextMenu 형식). */
        itemMenu: function (entry, dir) {
            var items = [
                { label: '열기', onClick: function () {
                    if (entry.is_dir) { openFilesTab(entry.path); } else if (ui()) ui().open(entry.path);
                } },
                { sep: true },
                { label: '이름 바꾸기', onClick: function () { doRename(entry); } },
                { label: '복사', onClick: function () { setClip('copy', entry); } },
                { label: '잘라내기', onClick: function () { setClip('cut', entry); } }
            ];
            if (entry.is_dir && ui()) {
                items.push({ label: '즐겨찾기에 추가', onClick: function () { ui().addFavorite(entry.path, entry.name); renderSide(); } });
            }
            if (entry.is_dir && clip) items.push({ label: "이 폴더에 붙여넣기 — '" + clip.name + "'", onClick: function () { doPaste(entry.path); } });
            items.push({ sep: true });
            items.push({ label: '휴지통으로 보내기', danger: true, onClick: function () { doTrash(entry); } });
            return items;
        },
        /** 빈 자리 우클릭 메뉴. */
        blankMenu: function (dir) {
            var items = [
                { label: '새 폴더', onClick: function () { doMkdir(dir); } },
                { label: '새 메모', onClick: function () { doNewFile(dir); } }
            ];
            if (clip) items.push({ label: "붙여넣기 — '" + clip.name + "'" + (clip.op === 'cut' ? ' (옮기기)' : ''), onClick: function () { doPaste(dir); } });
            items.push({ sep: true });
            items.push({ label: '새로고침', onClick: refreshAll });
            return items;
        },
        clip: function () { return clip; },
        ask: ask,
        confirm: confirmBox
    };
    // 다른 화면(기기 패널 등)도 같은 확인 상자·결과 알림을 쓴다 — 모양과 한글 조합 방어를 한 벌로.
    window.MivisConfirm = confirmBox;
    window.MivisToast = toast;

    // ════════════════════ 파일 탭 ════════════════════
    function status(text) {
        var s = document.querySelector('#' + PID + ' .fx-status');
        if (s) s.textContent = text || '';
    }
    function syncPaste() {
        var b = document.querySelector('#' + PID + ' [data-act="paste"]');
        if (!b) return;
        b.hidden = !clip;
        var t = b.querySelector('span');
        if (t && clip) t.textContent = (clip.op === 'cut' ? '옮겨 넣기' : '붙여넣기') + ' · ' + clip.name;
    }

    function fmtSize(n) {
        if (n == null) return '';
        if (n < 1024) return n + ' B';
        if (n < 1048576) return (n / 1024).toFixed(n < 10240 ? 1 : 0) + ' KB';
        if (n < 1073741824) return (n / 1048576).toFixed(1) + ' MB';
        return (n / 1073741824).toFixed(2) + ' GB';
    }
    function fmtDate(ms) {
        if (!ms) return '';
        var d = new Date(ms), now = new Date();
        var p2 = function (x) { return String(x).padStart(2, '0'); };
        if (d.toDateString() === now.toDateString()) return '오늘 ' + p2(d.getHours()) + ':' + p2(d.getMinutes());
        return (d.getFullYear() === now.getFullYear() ? '' : d.getFullYear() + '.') + (d.getMonth() + 1) + '.' + d.getDate();
    }

    /** 경로 → 빵부스러기 [{name, path}]. 윈도우(C:\…)·리눅스(/…) 둘 다. */
    function crumbs(p) {
        var win = /^[A-Za-z]:/.test(p);
        var sep = win ? '\\' : '/';
        var parts = String(p).split(/[\\/]+/).filter(Boolean);
        var out = [], acc = '';
        if (!win) out.push({ name: '/', path: '/' });
        parts.forEach(function (seg, i) {
            if (win && i === 0) acc = seg + '\\';
            else acc = (acc === '' ? '/' : (/[\\/]$/.test(acc) ? acc : acc + sep)) + seg;
            out.push({ name: seg, path: acc });
        });
        return out;
    }

    function build() {
        var pane = el('div', 'pane files-pane');
        pane.id = PID;
        pane.innerHTML =
            '<div class="fx-bar">' +
              '<button type="button" class="fx-b" data-act="home" title="홈">' + IC.home + '</button>' +
              '<button type="button" class="fx-b" data-act="up" title="위 폴더">' + IC.up + '</button>' +
              '<div class="fx-crumbs" aria-label="경로"></div>' +
              '<input class="fx-q" type="text" placeholder="이 폴더에서 찾기" spellcheck="false" aria-label="이 폴더에서 찾기">' +
              '<button type="button" class="fx-b wide" data-act="mkdir" title="새 폴더">' + IC.newdir + '<span>새 폴더</span></button>' +
              '<button type="button" class="fx-b wide" data-act="newfile" title="새 메모">' + IC.newfile + '<span>새 메모</span></button>' +
              '<button type="button" class="fx-b wide hot" data-act="paste" hidden>' + IC.paste + '<span>붙여넣기</span></button>' +
              '<button type="button" class="fx-b" data-act="refresh" title="새로고침">' + IC.refresh + '</button>' +
            '</div>' +
            '<div class="fx-body">' +
              '<nav class="fx-side" aria-label="자리"></nav>' +
              '<div class="fx-grid" role="list"></div>' +
            '</div>' +
            '<div class="fx-status" aria-live="polite"></div>';
        $('panes').appendChild(pane);

        var tab = el('button', 'shell-tab');
        tab.type = 'button';
        tab.dataset.pane = PID;
        tab.title = '파일';
        tab.appendChild(el('span', 'tab-label', '파일'));
        var close = el('span', 'tab-close', '×');
        tab.appendChild(close);
        $('shell-tabs').appendChild(tab);
        tab.addEventListener('click', function (ev) {
            if (ev.target === close) return;
            if (typeof window.activatePane === 'function') window.activatePane(PID);
        });
        close.addEventListener('click', function (ev) {
            ev.stopPropagation();
            var was = tab.classList.contains('active');
            tab.remove();
            pane.remove();
            if (was && typeof window.activatePane === 'function') window.activatePane('pane-shell');
        });

        pane.querySelector('.fx-bar').addEventListener('click', function (e) {
            var b = e.target.closest && e.target.closest('[data-act]');
            if (!b) return;
            var act = b.getAttribute('data-act');
            if (act === 'home') load(state.home || '');
            else if (act === 'up' && state.parent) load(state.parent);
            else if (act === 'refresh') load(state.path);
            else if (act === 'mkdir') doMkdir(state.path);
            else if (act === 'newfile') doNewFile(state.path);
            else if (act === 'paste') doPaste(state.path);
        });
        var q = pane.querySelector('.fx-q');
        q.addEventListener('input', function () { state.q = q.value; renderGrid(); });
        var grid = pane.querySelector('.fx-grid');
        grid.addEventListener('contextmenu', function (e) {
            if (!state.path || !ui()) return;
            e.preventDefault();
            ui().menu(e.clientX, e.clientY, window.MivisFsOps.blankMenu(state.path));
        });
        syncPaste();
    }

    function load(path) {
        var a = api();
        if (!a || typeof a.fs_list !== 'function') { state.error = '파일 목록을 읽을 수 없습니다'; renderGrid(); return; }
        Promise.resolve(a.fs_list(path || '')).then(function (r) {
            if (!r || !r.ok) {
                state.error = (r && r.error) || '폴더를 열 수 없습니다';
                renderGrid();
                return;
            }
            var moved = r.path !== state.path;
            state.path = r.path; state.parent = r.parent; state.home = r.home || state.home;
            state.entries = r.entries || []; state.error = ''; state.truncated = !!r.truncated;
            if (moved) {
                state.q = '';
                var q = document.querySelector('#' + PID + ' .fx-q');
                if (q) q.value = '';
                if (window.mivisNoteUsage) window.mivisNoteUsage('folder', r.path, r.path.split(/[\\/]/).filter(Boolean).pop() || r.path);
            }
            renderCrumbs();
            renderGrid();
            renderSide();
        }).catch(function (e) { state.error = String(e); renderGrid(); });
    }

    function renderCrumbs() {
        var box = document.querySelector('#' + PID + ' .fx-crumbs');
        if (!box) return;
        box.textContent = '';
        var list = crumbs(state.path);
        list.forEach(function (c, i) {
            if (i) box.appendChild(el('i', 'fx-sep', '›'));
            var b = el('button', 'fx-crumb' + (i === list.length - 1 ? ' cur' : ''), c.name);
            b.type = 'button';
            b.title = c.path;
            b.addEventListener('click', function () { load(c.path); });
            box.appendChild(b);
        });
        box.scrollLeft = box.scrollWidth;
        var up = document.querySelector('#' + PID + ' [data-act="up"]');
        if (up) up.disabled = !state.parent;
    }

    function renderGrid() {
        var grid = document.querySelector('#' + PID + ' .fx-grid');
        if (!grid) return;
        grid.textContent = '';
        if (state.error) { grid.appendChild(el('div', 'fx-empty', state.error)); status(''); return; }
        var q = state.q.trim().toLowerCase();
        var list = q ? state.entries.filter(function (e) { return e.name.toLowerCase().indexOf(q) >= 0; }) : state.entries;
        if (!list.length) {
            grid.appendChild(el('div', 'fx-empty', q ? "'" + state.q.trim() + "' 와 맞는 것이 없습니다"
                                                     : '빈 폴더입니다 — 빈 자리를 오른쪽 클릭하면 새 폴더·새 메모'));
        }
        list.forEach(function (e) {
            var t = el('button', 'fx-t' + (e.is_dir ? ' dir' : ''));
            t.type = 'button';
            t.setAttribute('role', 'listitem');
            t.title = e.name;
            var ic = el('span', 'ic');
            ic.setAttribute('data-k', ui() ? ui().kind(e.name, e.is_dir) : (e.is_dir ? 'folder' : 'file'));
            ic.innerHTML = ui() ? ui().icon(e.name, e.is_dir) : IC.folder;     // 정적 SVG
            t.appendChild(ic);
            t.appendChild(el('span', 'nm', e.name));
            t.appendChild(el('span', 'mt', (e.is_dir ? '폴더' : fmtSize(e.size)) + (e.mtime ? ' · ' + fmtDate(e.mtime) : '')));
            if (clip && clip.op === 'cut' && clip.path === e.path) t.classList.add('cut');
            t.addEventListener('click', function () {
                if (e.is_dir) load(e.path);
                else if (ui()) ui().open(e.path);
            });
            t.addEventListener('contextmenu', function (ev) {
                ev.preventDefault();
                ev.stopPropagation();
                if (ui()) ui().menu(ev.clientX, ev.clientY, window.MivisFsOps.itemMenu(e, state.path));
            });
            grid.appendChild(t);
        });
        var dirs = state.entries.filter(function (e) { return e.is_dir; }).length;
        status((q ? list.length + '개 맞음 · ' : '') + '폴더 ' + dirs + ' · 파일 ' + (state.entries.length - dirs) +
               (state.truncated ? ' · 앞의 ' + state.entries.length + '개만 보입니다' : '') +
               (clip ? " · 붙여넣기 대기: '" + clip.name + "'" + (clip.op === 'cut' ? '(옮기기)' : '') : ''));
    }

    var placesCache = null;
    function renderSide() {
        var side = document.querySelector('#' + PID + ' .fx-side');
        if (!side) return;
        side.textContent = '';
        function group(title, items, icon) {
            if (!items.length) return;
            side.appendChild(el('div', 'fx-cap', title));
            items.forEach(function (it) {
                var b = el('button', 'fx-pl' + (it.path === state.path ? ' on' : ''));
                b.type = 'button';
                b.title = it.path;
                b.innerHTML = icon;                                           // 정적 SVG
                b.appendChild(el('span', null, it.name));
                b.addEventListener('click', function () { load(it.path); });
                side.appendChild(b);
            });
        }
        var pl = placesCache || {};
        group('자리', pl.places || [], IC.folder);
        group('드라이브', pl.drives || [], IC.drive);
        group('즐겨찾기', ui() ? ui().favorites() : [], IC.star);
    }
    function loadPlaces() {
        var a = api();
        if (!a || typeof a.fs_places !== 'function') { renderSide(); return; }
        Promise.resolve(a.fs_places()).then(function (r) { if (r && r.ok) placesCache = r; renderSide(); })
            .catch(function () { renderSide(); });
    }

    /** 앱 타일 '파일'·홈 화면·AI 리모컨이 부른다. path 를 주면 그 폴더로. */
    function openFilesTab(path) {
        if (!$(PID)) build();
        if (typeof window.activatePane === 'function') window.activatePane(PID);
        load(path || state.path || '');
        loadPlaces();
    }
    window.openFilesTab = openFilesTab;
})();
