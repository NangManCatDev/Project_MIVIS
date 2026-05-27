/**
 * JARVIS — 하단 FILESYSTEM 패널 + 중앙 터미널 탭 편집기
 *
 * 파일 클릭 → 중앙 셸 영역에 탭이 추가되고 그 자리(인라인)에서 편집·저장한다.
 * (별도 창/오버레이가 아니라 MAIN SHELL 옆에 탭으로 열린다.)
 * Python(JsApi.fs_list / fs_read / fs_save)을 호출하며 반환은 Promise.
 */
'use strict';

(function () {
    var fs = { path: '', parent: null, home: '', entries: [], truncated: false };
    var filterText = '';   // FILESYSTEM 검색어 (현재 폴더 내 이름 필터)
    var favorites = [];    // 즐겨찾는 폴더 [{ path, name }] — localStorage 영속
    var FAV_KEY = 'jarvis.fs.favorites';
    var tabs = {};       // path → { id, tab, pane, ta, status, dirty }
    var mediaTabs = {};  // 미디어(이미지/오디오/비디오) 탭: path → { id, tab, pane }
    var paneSeq = 0;

    // 확장자 → 미디어 종류 / 아이콘
    var MEDIA_EXT = {
        png: 'image', jpg: 'image', jpeg: 'image', gif: 'image', webp: 'image', bmp: 'image', svg: 'image', ico: 'image',
        wav: 'audio', mp3: 'audio', ogg: 'audio', flac: 'audio', m4a: 'audio', aac: 'audio',
        mp4: 'video', webm: 'video', mov: 'video', mkv: 'video', avi: 'video', m4v: 'video',
    };
    // 확장자 → 그리드 아이콘 (표시용 — 기능 유무와 별개)
    var FILE_ICONS = {
        // 미디어
        png: '🖼', jpg: '🖼', jpeg: '🖼', gif: '🖼', webp: '🖼', bmp: '🖼', svg: '🖼', ico: '🖼',
        wav: '🎵', mp3: '🎵', ogg: '🎵', flac: '🎵', m4a: '🎵', aac: '🎵',
        mp4: '🎬', webm: '🎬', mov: '🎬', mkv: '🎬', avi: '🎬', m4v: '🎬',
        // 문서
        pdf: '📕', md: '📝', markdown: '📝', txt: '📄', log: '📄',
        // 압축 (아이콘만 — 전용 기능 없음)
        zip: '🗜', rar: '🗜', '7z': '🗜', tar: '🗜', gz: '🗜', tgz: '🗜', bz2: '🗜', xz: '🗜',
        // 코드
        py: '🐍', pyw: '🐍',
        js: '📜', mjs: '📜', cjs: '📜', ts: '📜', jsx: '📜', tsx: '📜', vue: '📜',
        c: '📜', h: '📜', cpp: '📜', hpp: '📜', cc: '📜', cs: '📜', java: '📜', go: '📜',
        rs: '📜', rb: '📜', php: '📜', lua: '📜', kt: '📜', swift: '📜', dart: '📜', sql: '📜', r: '📜',
        sh: '📜', bash: '📜', zsh: '📜', ps1: '📜', bat: '📜', cmd: '📜',
        html: '🌐', htm: '🌐',
        css: '🎨', scss: '🎨', sass: '🎨', less: '🎨',
        json: '⚙', yaml: '⚙', yml: '⚙', toml: '⚙', ini: '⚙', cfg: '⚙', conf: '⚙', xml: '⚙', env: '⚙',
    };

    function extOf(name) {
        var m = /\.([^.\\/]+)$/.exec(String(name || ''));
        return m ? m[1].toLowerCase() : '';
    }
    function mediaKind(name) { return MEDIA_EXT[extOf(name)] || ''; }
    function isPdf(name) { return extOf(name) === 'pdf'; }
    function iconForFile(name) { return FILE_ICONS[extOf(name)] || '📄'; }
    // 로컬 경로 → file:// URL (Electron 렌더러는 file:// 페이지라 file:// 미디어를 직접 로드)
    function fileUrl(p) {
        var s = String(p).replace(/\\/g, '/');
        if (s[0] !== '/') s = '/' + s;                       // C:/... → /C:/...
        return 'file://' + encodeURI(s).replace(/#/g, '%23').replace(/\?/g, '%3F');
    }

    function api() { return (window.pywebview && window.pywebview.api) || null; }
    // 풀스크린 등 느린 초기화에서 api 객체는 떴지만 메서드가 아직 안 붙는 순간이 있다.
    // 단순히 api() 만 보면 fs_list 가 undefined 인 채 호출돼 조용히 실패하므로,
    // 필요한 메서드(fs_list)가 "함수로" 준비될 때까지 기다린다.
    function waitApi(cb) {
        var a = api();
        if (a && typeof a.fs_list === 'function') { cb(); return; }
        setTimeout(function () { waitApi(cb); }, 60);
    }
    function $(id) { return document.getElementById(id); }

    // ─── 파일 패널 ───────────────────────────────────────────────────────────
    function fsLoad(path) {
        var a = api();
        if (!a || !a.fs_list) return;
        a.fs_list(path || '').then(function (res) {
            if (!res || !res.ok) {
                var el = $('fs-path');
                if (el) el.textContent = (res && res.error) || '목록을 불러올 수 없습니다.';
                return;
            }
            fs.path = res.path;
            fs.parent = res.parent;
            fs.home = res.home;
            fs.entries = res.entries || [];
            fs.truncated = !!res.truncated;
            filterText = '';                       // 새 폴더로 이동하면 검색어 초기화
            var sEl = $('fs-search'); if (sEl) sEl.value = '';
            renderGrid();
        }).catch(function (e) {
            var el = $('fs-path');
            if (el) el.textContent = '오류: ' + e;
            if (window.console) console.error('[fs] fs_list 실패', e);
        });
    }

    function makeTile(opts) {
        var t = document.createElement('button');
        t.className = 'fs-tile' + (opts.cls ? ' ' + opts.cls : '');
        if (opts.tip) { attachTip(t, opts.tip); }       // 호버 → 전체 이름 (커스텀 툴팁)
        else { t.title = opts.title || opts.label; }

        var ico = document.createElement('div');
        ico.className = 'fs-ico';
        ico.textContent = opts.icon;

        var label = document.createElement('div');
        label.className = 'fs-label';
        label.textContent = opts.label;

        t.appendChild(ico);
        t.appendChild(label);
        t.addEventListener('click', opts.onClick);
        if (opts.onContext) t.addEventListener('contextmenu', opts.onContext);
        return t;
    }

    function renderGrid() {
        var grid = $('fs-grid');
        var pathEl = $('fs-path');
        if (!grid) return;
        if (pathEl) pathEl.textContent = fs.path;
        grid.innerHTML = '';
        hideTip();   // 재렌더로 타일이 사라지면 떠 있던 툴팁 정리

        // 네비게이션 타일(홈/상위)은 검색 중에도 항상 표시
        grid.appendChild(makeTile({
            icon: '⌂', label: '홈', cls: 'nav', title: fs.home,
            onClick: function () { fsLoad(fs.home); }
        }));
        if (fs.parent) {
            grid.appendChild(makeTile({
                icon: '⬆', label: '상위', cls: 'nav', title: fs.parent,
                onClick: function () { fsLoad(fs.parent); }
            }));
        }

        // 현재 폴더 엔트리에 이름 필터 적용 (대소문자 무시 부분일치)
        var q = filterText.trim().toLowerCase();
        var entries = q
            ? fs.entries.filter(function (e) { return e.name.toLowerCase().indexOf(q) !== -1; })
            : fs.entries;

        entries.forEach(function (e) {
            var tileOpts = {
                icon: e.is_dir ? '📁' : iconForFile(e.name),
                label: e.name,
                cls: e.is_dir ? 'dir' : 'file',
                tip: e.name,                 // 호버 시 잘리지 않은 전체 이름 표시
                onClick: e.is_dir
                    ? function () { fsLoad(e.path); }
                    : function () { fsOpenFile(e.path); }
            };
            // 폴더만 우클릭 → '즐겨찾기에 추가' (다른 항목은 추가하지 않음)
            if (e.is_dir) {
                tileOpts.onContext = function (ev) {
                    ev.preventDefault();
                    showContextMenu(ev.clientX, ev.clientY, [
                        { label: '즐겨찾기에 추가', onClick: function () { addFavorite(e.path, e.name); } }
                    ]);
                };
            }
            grid.appendChild(makeTile(tileOpts));
        });

        // 하단 힌트: 검색 중이면 결과 수/없음, 아니면 truncated 안내
        var hint = '';
        if (q) {
            hint = entries.length
                ? (entries.length + '개 일치')
                : ('“' + filterText.trim() + '” 일치 없음');
        } else if (fs.truncated) {
            hint = '… 일부만 표시됨 (' + fs.entries.length + '개)';
        }
        if (hint) {
            var more = document.createElement('div');
            more.className = 'fs-more';
            more.textContent = hint;
            grid.appendChild(more);
        }
    }

    // ─── 탭 전환 ───────────────────────────────────────────────────────────────
    function activatePane(pid) {
        var panes = $('panes'), tabbar = $('shell-tabs');
        if (!panes || !tabbar) return;
        Array.prototype.forEach.call(panes.querySelectorAll('.pane'), function (p) {
            p.classList.toggle('active', p.id === pid);
        });
        Array.prototype.forEach.call(tabbar.querySelectorAll('.shell-tab'), function (t) {
            t.classList.toggle('active', t.dataset.pane === pid);
        });
        // 파일 탭이면 편집창에 포커스
        var entry = entryByPane(pid);
        if (entry) { entry.ta.focus(); }

        // 탭 변경 훅 — browser.js 가 브라우저 탭 활성/비활성 시 Qt 뷰를 보이/숨김.
        if (window.__onPaneChange) { try { window.__onPaneChange(pid); } catch (e) { /* noop */ } }
    }
    window.activatePane = activatePane;   // browser.js 등에서 탭 전환에 재사용

    function entryByPane(pid) {
        for (var k in tabs) { if (tabs[k].id === pid) return tabs[k]; }
        return null;
    }

    function setStatus(el, msg, kind) {
        if (!el) return;
        el.textContent = msg || '';
        el.className = 'ed-status' + (kind ? ' ' + kind : '');
    }

    function markDirty(entry, dirty) {
        entry.dirty = dirty;
        entry.tab.classList.toggle('dirty', dirty);
    }

    // ─── 파일 열기 (탭 추가) ─────────────────────────────────────────────────
    function fsOpenFile(path) {
        var name = path.split(/[\\/]/).pop();
        var kind = mediaKind(name);
        if (kind) { openMediaTab(path, name, kind); return; }   // 미디어 → 전용 뷰어/플레이어 탭
        if (isPdf(name)) { openPdfTab(path, name); return; }    // PDF → Chromium 뷰어 탭
        if (tabs[path]) { activatePane(tabs[path].id); return; }   // 이미 열림 → 활성화
        var a = api();
        if (!a || !a.fs_read) return;
        a.fs_read(path).then(function (res) {
            if (!res || !res.ok) { alert((res && res.error) || '파일을 열 수 없습니다.'); return; }
            createFileTab(res);
        }).catch(function () { /* noop */ });
    }

    // 미디어(이미지/오디오/비디오) — 텍스트로 읽지 않고 file:// 로 직접 표시/재생.
    function openMediaTab(path, name, kind) {
        if (mediaTabs[path]) { activatePane(mediaTabs[path].id); return; }   // 이미 열림 → 활성화
        paneSeq += 1;
        var pid = 'pane-media-' + paneSeq;

        // ── 페인: 경로 헤더 + 미디어 스테이지 ──
        var pane = document.createElement('div');
        pane.className = 'pane media-pane';
        pane.id = pid;

        var bar = document.createElement('div');
        bar.className = 'editor-bar';
        var pathEl = document.createElement('span');
        pathEl.className = 'ed-path';
        pathEl.textContent = path;
        pathEl.title = path;
        bar.appendChild(pathEl);

        var stage = document.createElement('div');
        stage.className = 'media-stage';

        var url = fileUrl(path);
        var media;
        if (kind === 'image') {
            media = document.createElement('img');
            media.className = 'media-img';
            media.alt = name;
        } else if (kind === 'audio') {
            media = document.createElement('audio');
            media.className = 'media-audio';
            media.controls = true;
        } else {
            media = document.createElement('video');
            media.className = 'media-video';
            media.controls = true;
        }
        media.addEventListener('error', function () {
            stage.innerHTML = '';
            var err = document.createElement('div');
            err.className = 'media-err';
            err.textContent = '미디어를 불러올 수 없습니다:\n' + path;
            stage.appendChild(err);
        });
        media.src = url;
        stage.appendChild(media);

        pane.appendChild(bar);
        pane.appendChild(stage);
        $('panes').appendChild(pane);

        // ── 탭 ──
        var tab = document.createElement('button');
        tab.className = 'shell-tab';
        tab.dataset.pane = pid;
        tab.title = path;
        var label = document.createElement('span');
        label.className = 'tab-label';
        label.textContent = name;
        var close = document.createElement('span');
        close.className = 'tab-close';
        close.textContent = '×';
        tab.appendChild(label);
        tab.appendChild(close);
        $('shell-tabs').appendChild(tab);

        mediaTabs[path] = { id: pid, tab: tab, pane: pane };

        tab.addEventListener('click', function (ev) {
            if (ev.target === close) return;
            activatePane(pid);
        });
        close.addEventListener('click', function (ev) {
            ev.stopPropagation();
            var wasActive = tab.classList.contains('active');
            try { if (media.pause) media.pause(); media.removeAttribute('src'); if (media.load) media.load(); } catch (e) {}
            tab.remove();
            pane.remove();
            delete mediaTabs[path];
            if (wasActive) activatePane('pane-shell');
        });

        activatePane(pid);
    }

    // PDF — Chromium 내장 뷰어(<webview plugins>)로 표시 (다운로드 X, 줌/페이지 이동 지원).
    function openPdfTab(path, name) {
        if (mediaTabs[path]) { activatePane(mediaTabs[path].id); return; }
        paneSeq += 1;
        var pid = 'pane-pdf-' + paneSeq;

        var pane = document.createElement('div');
        pane.className = 'pane pdf-pane';
        pane.id = pid;

        var bar = document.createElement('div');
        bar.className = 'editor-bar';
        var pathEl = document.createElement('span');
        pathEl.className = 'ed-path';
        pathEl.textContent = path;
        pathEl.title = path;
        bar.appendChild(pathEl);

        var wv = document.createElement('webview');
        wv.className = 'pdf-webview';
        wv.setAttribute('plugins', '');                 // Chromium PDF 뷰어 활성화
        wv.setAttribute('src', fileUrl(path));

        pane.appendChild(bar);
        pane.appendChild(wv);
        $('panes').appendChild(pane);

        var tab = document.createElement('button');
        tab.className = 'shell-tab';
        tab.dataset.pane = pid;
        tab.title = path;
        var label = document.createElement('span');
        label.className = 'tab-label';
        label.textContent = name;
        var close = document.createElement('span');
        close.className = 'tab-close';
        close.textContent = '×';
        tab.appendChild(label);
        tab.appendChild(close);
        $('shell-tabs').appendChild(tab);

        mediaTabs[path] = { id: pid, tab: tab, pane: pane };

        tab.addEventListener('click', function (ev) {
            if (ev.target === close) return;
            activatePane(pid);
        });
        close.addEventListener('click', function (ev) {
            ev.stopPropagation();
            var wasActive = tab.classList.contains('active');
            tab.remove();
            pane.remove();
            delete mediaTabs[path];
            if (wasActive) activatePane('pane-shell');
        });

        activatePane(pid);
    }

    function createFileTab(res) {
        paneSeq += 1;
        var pid = 'pane-file-' + paneSeq;
        var isMd = /\.(md|markdown)$/i.test(res.name || res.path || '');

        // ── 페인 ──
        var pane = document.createElement('div');
        pane.className = 'pane editor-pane';
        pane.id = pid;

        var bar = document.createElement('div');
        bar.className = 'editor-bar';
        var pathEl = document.createElement('span');
        pathEl.className = 'ed-path';
        pathEl.textContent = res.path;
        pathEl.title = res.path;
        var spacer = document.createElement('span');
        spacer.className = 'ed-spacer';
        var status = document.createElement('span');
        status.className = 'ed-status';
        var saveBtn = document.createElement('button');
        saveBtn.className = 'toolbar-btn';
        saveBtn.textContent = '💾 저장';
        saveBtn.title = '저장 (Ctrl+S)';
        var viewBtn = null;        // .md 전용 편집/읽기 토글 (라벨은 setMdMode 에서)
        if (isMd) {
            viewBtn = document.createElement('button');
            viewBtn.className = 'toolbar-btn';
        }
        bar.appendChild(pathEl);
        bar.appendChild(spacer);
        bar.appendChild(status);
        if (viewBtn) bar.appendChild(viewBtn);
        bar.appendChild(saveBtn);

        var ta = document.createElement('textarea');
        ta.className = 'editor-textarea';
        ta.spellcheck = false;
        ta.setAttribute('wrap', 'off');
        ta.value = res.content;

        var preview = null;        // .md 읽기 모드 렌더 영역
        if (isMd) {
            preview = document.createElement('div');
            preview.className = 'editor-preview';
            preview.style.display = 'none';
        }

        pane.appendChild(bar);
        pane.appendChild(ta);
        if (preview) pane.appendChild(preview);
        $('panes').appendChild(pane);

        // ── 탭 ──
        var tab = document.createElement('button');
        tab.className = 'shell-tab';
        tab.setAttribute('role', 'tab');
        tab.dataset.pane = pid;
        tab.title = res.path;
        var label = document.createElement('span');
        label.className = 'tab-label';
        label.textContent = res.name;
        var close = document.createElement('span');
        close.className = 'tab-close';
        close.textContent = '×';
        close.title = '닫기';
        tab.appendChild(label);
        tab.appendChild(close);
        $('shell-tabs').appendChild(tab);

        var entry = { id: pid, tab: tab, pane: pane, ta: ta, status: status, dirty: false, path: res.path };
        tabs[res.path] = entry;

        // ── 이벤트 ──
        ta.addEventListener('input', function () { markDirty(entry, true); setStatus(status, '', ''); });
        ta.addEventListener('keydown', function (ev) {
            if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === 's') {
                ev.preventDefault();
                saveEntry(entry);
            }
        });
        saveBtn.addEventListener('click', function () { saveEntry(entry); });
        tab.addEventListener('click', function (ev) {
            if (ev.target === close) return;
            activatePane(pid);
        });
        close.addEventListener('click', function (ev) { ev.stopPropagation(); closeEntry(entry); });

        // ── .md 편집/읽기 모드 토글 ──
        if (isMd) {
            var mdMode = 'edit';
            var renderMd = function () {
                var html = '';
                try { if (window.marked) html = marked.parse(ta.value || ''); } catch (e) { html = ''; }
                preview.innerHTML = window.DOMPurify ? DOMPurify.sanitize(html) : html;
            };
            var setMdMode = function (m) {
                mdMode = m;
                if (m === 'read') {
                    renderMd();
                    ta.style.display = 'none';
                    preview.style.display = 'block';
                    preview.scrollTop = 0;
                    viewBtn.textContent = '✏ 편집';
                    viewBtn.title = '편집 모드 (소스 보기)';
                } else {
                    preview.style.display = 'none';
                    ta.style.display = '';
                    viewBtn.textContent = '👁 읽기';
                    viewBtn.title = '읽기 모드 (마크다운 미리보기)';
                }
            };
            viewBtn.addEventListener('click', function () {
                setMdMode(mdMode === 'edit' ? 'read' : 'edit');
            });
            setMdMode('read');   // .md 는 기본 읽기 모드로 연다
        }

        activatePane(pid);
    }

    function saveEntry(entry) {
        var a = api();
        if (!a || !a.fs_save) return;
        setStatus(entry.status, '저장 중…', '');
        a.fs_save(entry.path, entry.ta.value).then(function (res) {
            if (res && res.ok) {
                markDirty(entry, false);
                setStatus(entry.status, '저장됨 ✓', 'ok');
            } else {
                setStatus(entry.status, (res && res.error) || '저장 실패', 'err');
            }
        }).catch(function () { setStatus(entry.status, '저장 실패', 'err'); });
    }

    function closeEntry(entry) {
        if (entry.dirty && !confirm('저장하지 않은 변경사항이 있습니다. 닫으시겠습니까?')) return;
        var wasActive = entry.tab.classList.contains('active');
        entry.tab.remove();
        entry.pane.remove();
        delete tabs[entry.path];
        if (wasActive) activatePane('pane-shell');   // 활성 탭이었으면 채팅으로 복귀
        fsLoad(fs.path || '');                        // 크기 등 갱신
    }

    // 외부에서 패널 새로고침이 필요할 때 (선택)
    window.fsRefresh = function () { fsLoad(fs.path || ''); };

    // ─── 즐겨찾기 (좌측 사이드바) ───────────────────────────────────────────────
    function loadFavorites() {
        try {
            var v = JSON.parse(localStorage.getItem(FAV_KEY) || '[]');
            return Array.isArray(v) ? v : [];
        } catch (e) { return []; }
    }
    function saveFavorites() {
        try { localStorage.setItem(FAV_KEY, JSON.stringify(favorites)); } catch (e) { /* noop */ }
    }
    function addFavorite(path, name) {
        if (!path) return;
        for (var i = 0; i < favorites.length; i++) {
            if (favorites[i].path === path) return;   // 중복 방지
        }
        favorites.push({ path: path, name: name || path });
        saveFavorites();
        renderFavorites();
    }
    function renderFavorites() {
        var el = $('fs-fav');
        if (!el) return;
        el.innerHTML = '';
        var head = document.createElement('div');
        head.className = 'fs-fav-head';
        head.textContent = '★ 즐겨찾기';
        el.appendChild(head);
        if (!favorites.length) {
            var empty = document.createElement('div');
            empty.className = 'fs-fav-empty';
            empty.textContent = '폴더 우클릭 → 추가';
            el.appendChild(empty);
            return;
        }
        favorites.forEach(function (f) {
            var b = document.createElement('button');
            b.className = 'fs-fav-item';
            b.title = f.path;
            var ico = document.createElement('span');
            ico.className = 'fav-ico';
            ico.textContent = '📁';
            var lbl = document.createElement('span');
            lbl.className = 'fav-label';
            lbl.textContent = f.name || f.path;
            b.appendChild(ico);
            b.appendChild(lbl);
            b.addEventListener('click', function () { fsLoad(f.path); });
            el.appendChild(b);
        });
    }

    // ─── 컨텍스트 메뉴 (현재는 '즐겨찾기에 추가' 항목만) ──────────────────────────
    var ctxMenuEl = null;
    function closeContextMenu() {
        if (ctxMenuEl) { ctxMenuEl.remove(); ctxMenuEl = null; }
        document.removeEventListener('mousedown', onCtxDocDown, true);
        document.removeEventListener('keydown', onCtxDocKey, true);
        window.removeEventListener('blur', closeContextMenu);
    }
    function onCtxDocDown(ev) { if (ctxMenuEl && !ctxMenuEl.contains(ev.target)) closeContextMenu(); }
    function onCtxDocKey(ev) { if (ev.key === 'Escape') closeContextMenu(); }
    function showContextMenu(x, y, items) {
        closeContextMenu();
        var m = document.createElement('div');
        m.className = 'fs-ctxmenu';
        items.forEach(function (it) {
            var b = document.createElement('button');
            b.className = 'fs-ctxmenu-item';
            b.textContent = it.label;
            b.addEventListener('click', function () { closeContextMenu(); it.onClick(); });
            m.appendChild(b);
        });
        document.body.appendChild(m);
        // 화면 밖으로 나가지 않게 위치 보정
        var r = m.getBoundingClientRect();
        var px = Math.min(x, window.innerWidth - r.width - 6);
        var py = Math.min(y, window.innerHeight - r.height - 6);
        m.style.left = Math.max(6, px) + 'px';
        m.style.top = Math.max(6, py) + 'px';
        ctxMenuEl = m;
        // 메뉴를 연 그 클릭/우클릭이 곧바로 닫지 않도록 다음 틱에 닫기 리스너 등록
        setTimeout(function () {
            document.addEventListener('mousedown', onCtxDocDown, true);
            document.addEventListener('keydown', onCtxDocKey, true);
            window.addEventListener('blur', closeContextMenu);
        }, 0);
    }

    // ─── 초기화 ─────────────────────────────────────────────────────────────────
    // ─── 커스텀 툴팁 (파일/폴더 호버 시 잘리지 않은 전체 이름) ──────────────────
    var tipEl = null, tipTimer = null, tipX = 0, tipY = 0;
    function ensureTip() {
        if (!tipEl) {
            tipEl = document.createElement('div');
            tipEl.className = 'fs-tip';
            document.body.appendChild(tipEl);
        }
        return tipEl;
    }
    function moveTip(x, y) {
        if (!tipEl || tipEl.style.display !== 'block') return;
        var pad = 14, r = tipEl.getBoundingClientRect();
        var px = x + pad, py = y + pad;
        if (px + r.width > window.innerWidth - 6) px = x - r.width - pad;
        if (py + r.height > window.innerHeight - 6) py = y - r.height - pad;
        tipEl.style.left = Math.max(4, px) + 'px';
        tipEl.style.top = Math.max(4, py) + 'px';
    }
    function showTip(text, x, y) {
        var el = ensureTip();
        el.textContent = text;
        el.style.display = 'block';
        moveTip(x, y);
    }
    function hideTip() { clearTimeout(tipTimer); if (tipEl) tipEl.style.display = 'none'; }
    function attachTip(el, text) {
        el.addEventListener('mouseenter', function (ev) {
            tipX = ev.clientX; tipY = ev.clientY;
            clearTimeout(tipTimer);
            tipTimer = setTimeout(function () { showTip(text, tipX, tipY); }, 200);
        });
        el.addEventListener('mousemove', function (ev) {
            tipX = ev.clientX; tipY = ev.clientY;
            moveTip(tipX, tipY);
        });
        el.addEventListener('mouseleave', hideTip);
    }

    document.addEventListener('DOMContentLoaded', function () {
        // MAIN SHELL 탭 클릭 → 채팅 페인으로 전환
        var shellTab = document.querySelector('.shell-tab[data-pane="pane-shell"]');
        if (shellTab) shellTab.addEventListener('click', function () { activatePane('pane-shell'); });

        // 그리드 스크롤 시 떠 있는 툴팁 숨김
        var fsGrid = $('fs-grid');
        if (fsGrid) fsGrid.addEventListener('scroll', hideTip);

        // 즐겨찾기 사이드바 초기 렌더 (localStorage 에서 로드)
        favorites = loadFavorites();
        renderFavorites();

        // FILESYSTEM 검색 — 현재 폴더 내 이름 필터 (즉시, 백엔드 호출 없음)
        var searchEl = $('fs-search');
        if (searchEl) {
            searchEl.addEventListener('input', function () {
                filterText = searchEl.value;
                renderGrid();
            });
            searchEl.addEventListener('keydown', function (ev) {
                if (ev.key === 'Escape') {
                    searchEl.value = '';
                    filterText = '';
                    renderGrid();
                    searchEl.blur();
                }
            });
        }

        // pywebview 준비되면 홈 디렉터리 로드
        waitApi(function () { fsLoad(''); });
    });
})();
