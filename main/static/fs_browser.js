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
    var tabs = {};       // path → { id, tab, pane, ta, status, dirty }
    var paneSeq = 0;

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
        t.title = opts.title || opts.label;

        var ico = document.createElement('div');
        ico.className = 'fs-ico';
        ico.textContent = opts.icon;

        var label = document.createElement('div');
        label.className = 'fs-label';
        label.textContent = opts.label;

        t.appendChild(ico);
        t.appendChild(label);
        t.addEventListener('click', opts.onClick);
        return t;
    }

    function renderGrid() {
        var grid = $('fs-grid');
        var pathEl = $('fs-path');
        if (!grid) return;
        if (pathEl) pathEl.textContent = fs.path;
        grid.innerHTML = '';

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
            grid.appendChild(makeTile({
                icon: e.is_dir ? '📁' : '📄',
                label: e.name,
                cls: e.is_dir ? 'dir' : 'file',
                title: e.path,
                onClick: e.is_dir
                    ? function () { fsLoad(e.path); }
                    : function () { fsOpenFile(e.path); }
            }));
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
        if (tabs[path]) { activatePane(tabs[path].id); return; }   // 이미 열림 → 활성화
        var a = api();
        if (!a || !a.fs_read) return;
        a.fs_read(path).then(function (res) {
            if (!res || !res.ok) { alert((res && res.error) || '파일을 열 수 없습니다.'); return; }
            createFileTab(res);
        }).catch(function () { /* noop */ });
    }

    function createFileTab(res) {
        paneSeq += 1;
        var pid = 'pane-file-' + paneSeq;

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
        bar.appendChild(pathEl);
        bar.appendChild(spacer);
        bar.appendChild(status);
        bar.appendChild(saveBtn);

        var ta = document.createElement('textarea');
        ta.className = 'editor-textarea';
        ta.spellcheck = false;
        ta.setAttribute('wrap', 'off');
        ta.value = res.content;

        pane.appendChild(bar);
        pane.appendChild(ta);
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

    // ─── 초기화 ─────────────────────────────────────────────────────────────────
    document.addEventListener('DOMContentLoaded', function () {
        // MAIN SHELL 탭 클릭 → 채팅 페인으로 전환
        var shellTab = document.querySelector('.shell-tab[data-pane="pane-shell"]');
        if (shellTab) shellTab.addEventListener('click', function () { activatePane('pane-shell'); });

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
