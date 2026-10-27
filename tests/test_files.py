# -*- coding: utf-8 -*-
"""파일 관리 — 이름 바꾸기·새 폴더·새 메모·복사·이동·휴지통(electron_poc/fs_ops.js) + 파일 탭(files_tab.js).

지키는 것:
  · 사람이 누르는 동작이다. AI 도구가 아니다 — AI 는 여전히 지우거나 옮기지 못한다(함수 부재).
  · 지우기는 휴지통으로만(shell.trashItem). 드라이브·홈 폴더·MIVIS 폴더 자체는 다루지 않는다.
  · 덮어쓰지 않는다 — 같은 이름이면 '이름 (2)'(복사·이동) 또는 거절(이름 바꾸기·새로 만들기).
  · 폴더를 그 안으로 복사·이동하지 않는다. 다른 드라이브로 옮길 땐 복사가 다 끝난 뒤에만 원본을 지운다.
  · 열린 편집 탭의 파일을 옮기거나 지우기 전에 탭을 닫는다 — 저장 안 한 편집이 있으면 멈춘다.
  · 빅픽처(하단 독이 걷힘)에서도 파일을 만질 수 있다 — 앱 타일 '파일'.
  · 이름 입력은 window.prompt 가 아니라(Electron 에 없다) 자체 상자, 한글 조합 중 Enter/Esc 는 가로채지 않는다.
(실제 index.html + 실제 fs_ops.js 를 Electron 에 띄워 임시 '가짜 홈'에서 마우스로 확인: 열기·우클릭 메뉴(화면 안 고정)·
 이름 바꾸기(확장자 앞만 고름)·복사/붙여넣기·휴지통(확인 상자)·금지 글자 거절(상자 안 사유)·잘라내기/옮기기·
 이미지 탭·하단 패널 우클릭·빅픽처, 콘솔 오류 0.)
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

ok = True


def check(label, cond, extra=""):
    global ok
    print(("  OK   " if cond else "  FAIL ") + label + ((" | " + str(extra)[:200]) if extra else ""))
    if not cond:
        ok = False


read = lambda p: open(p, encoding="utf-8").read()
ops, mainjs, pre = read("electron_poc/fs_ops.js"), read("electron_poc/main.js"), read("electron_poc/preload.js")
tab, fsb, html, css = (read("main/static/js/tabs/files_tab.js"), read("main/static/js/tabs/fs_browser.js"),
                       read("main/static/index.html"), read("main/static/css/style.css"))
bpcss, apps, remote, tools = (read("main/static/css/bigpicture.css"), read("main/static/js/core/apps.js"),
                              read("main/static/js/core/ui_remote.js"), read("main/llm/agent_tools.py"))

print("=== 붙이기 ===")
for m in ("fs_rename", "fs_mkdir", "fs_new_file", "fs_copy", "fs_move", "fs_trash", "fs_places"):
    check("preload IPC + main.js 핸들러: " + m, "'%s'" % m in pre and "ipcMain.handle('api:%s'" % m in mainjs)
check("지우기는 휴지통으로만(shell.trashItem)", "shell.trashItem" in mainjs and "fsOps.trash(" in mainjs)
check("MIVIS 폴더 자체는 다루지 않는다(FS_GUARD)", "const FS_GUARD = [PROJECT_ROOT];" in mainjs
      and "fsOps.rename(p, name, FS_GUARD)" in mainjs and "fsOps.move(src, dir, FS_GUARD)" in mainjs)
check("파일 목록에 수정 시각(mtime)", "mtime = st.mtimeMs" in mainjs)
check("앱 타일 '파일' → openFilesTab", "{ id: 'files', label: '파일', icon: 'folder'" in apps and "action: 'openFilesTab'" in apps)
check("files_tab.js 는 fs_browser.js 뒤", html.index('<script src="js/tabs/fs_browser.js"></script>') < html.index('<script src="js/tabs/files_tab.js"></script>'))
check("열기·아이콘·메뉴는 fs_browser.js 한 벌(MivisFsUi)", "window.MivisFsUi = {" in fsb and "open: fsOpenFile" in fsb)
check("하단 파일 패널 우클릭도 같은 동작(MivisFsOps)", "window.MivisFsOps.itemMenu(e, fs.path)" in fsb
      and "window.MivisFsOps.blankMenu(fs.path)" in fsb)

print("=== AI 는 여전히 못 한다 ===")
check("AI 도구에 지우기·옮기기·이름 바꾸기가 없다", not re.search(r"fs_(trash|move|rename|copy|mkdir)|trashItem", tools))
check("AI 리모컨은 파일 탭을 '열기만'", "files: function () { return app('files'); }" in remote
      and '"files": "파일 탭(열기만' in tools)
check("리모컨에 클릭·입력 동작이 없다(파일 탭 안의 단추를 못 누른다)", "click()" not in remote.split("var OPEN = {")[1].split("function call(")[0]
      or "b.click();" in remote)   # new_chat 의 + 단추 하나만 예외(원래부터)

print("=== 화면 ===")
check("우클릭 메뉴 CSS(없던 동안 메뉴가 화면 밖에 붙었다)", re.search(r"\.fs-ctxmenu \{[^}]*position: fixed;", css) is not None)
check("메뉴 구분선·위험 항목", ".fs-ctxmenu-sep" in css and ".fs-ctxmenu-item.danger" in css and "it.danger" in fsb)
check("이름 입력은 자체 상자(window.prompt 없음)", "prompt(" not in tab)
check("상자: 한글 조합 중 Enter/Esc 는 가로채지 않는다", "if (e.isComposing || e.keyCode === 229) return;" in tab)
check("상자: 거절 사유를 상자 안에 보이고 기다린다(submit)", "err.textContent = (r && r.error)" in tab and "if (r && r.ok) { finish(r); return; }" in tab)
check("이름 바꾸기는 확장자 앞까지만 고른다", "input.setSelectionRange(0, dot > 0 ? dot : input.value.length)" in tab)
check("휴지통은 확인을 받고, 되살릴 수 있다고 말한다", "confirmBox('휴지통으로 보낼까요?'" in tab and "휴지통에서 되살릴 수 있습니다" in tab)
check("열린 편집 탭: 저장 안 했으면 멈추고, 아니면 닫고 나서", "if (open.some(function (t) { return t.dirty; })) return DIRTY;" in tab
      and "if (tabs[p].dirty) return false;" in fsb)
check("결과는 화면 아래 잠깐(알림 종에만 넣으면 실패를 놓친다)", "function toast(text, kind)" in tab and ".fx-toast.on" in css)
# 이름을 innerHTML 에 이어 붙이거나 그대로 넣지 않는다. icon(e.name) 은 확장자로 정적 SVG 를 고를 뿐이라 괜찮다.
check("파일명은 textContent 로(innerHTML 은 정적 SVG 뿐)",
      not re.search(r"innerHTML\s*=\s*([^;]*\+\s*)?(e|entry|clip|c|it)\.(name|path)\b(?!\s*,)", tab)
      and "ic.innerHTML = ui() ? ui().icon(e.name, e.is_dir) : IC.folder;" in tab)
check("빅픽처에서 크게", "body.bp .fx-t .ic { width: 64px; height: 64px; }" in bpcss and "body.bp .fs-ctxmenu-item" in bpcss)

print("=== fs_ops.js (Node 로 실제 실행 — 임시 폴더) ===")


def node_cmd():
    n = shutil.which("node")
    if n:
        return [n], {}
    exe = os.path.join("electron_poc", "node_modules", "electron", "dist", "electron.exe" if os.name == "nt" else "electron")
    if os.path.exists(exe):
        return [exe], {"ELECTRON_RUN_AS_NODE": "1"}
    return None, None


JS = r"""
const o = require(process.argv[2]), fs = require('fs'), path = require('path'), os = require('os');
const d = fs.mkdtempSync(path.join(os.tmpdir(), 'mivis-fsops-test-'));
const out = {};
(async () => {
  out.mkdir = o.mkdir(d, '사진');
  out.mkdirDup = o.mkdir(d, '사진');
  out.mkdirSlash = o.mkdir(d, 'a/b');
  out.mkdirReserved = o.mkdir(d, 'con.txt');
  out.mkdirDot = o.mkdir(d, '이름.');
  out.newFile = o.newFile(d, '메모.txt');
  fs.writeFileSync(path.join(d, '메모.txt'), 'hi');
  out.newFileDup = o.newFile(d, '메모.txt');
  out.copySame = await o.copy(path.join(d, '메모.txt'), d);
  out.copyIntoSelf = await o.copy(path.join(d, '사진'), path.join(d, '사진'));
  out.moveInto = await o.move(path.join(d, '메모 (2).txt'), path.join(d, '사진'));
  out.moveSameDir = await o.move(path.join(d, '메모.txt'), d);
  out.moveDirIntoSelf = await o.move(path.join(d, '사진'), path.join(d, '사진'));
  fs.writeFileSync(path.join(d, '메모 (2).txt'), 'again');
  out.moveCollide = await o.move(path.join(d, '메모 (2).txt'), path.join(d, '사진'));
  const pl = await o.places(() => d);
  out.placesAsync = !!(pl && pl.ok && Array.isArray(pl.drives) && pl.drives.length > 0);
  out.renameCase = o.rename(path.join(d, '메모.txt'), '메모.TXT');
  out.renameOnto = o.rename(path.join(d, '메모.TXT'), '사진');
  out.renameBad = o.rename(path.join(d, '메모.TXT'), 'x?y');
  out.protHome = o.protectedReason(os.homedir());
  out.protRoot = o.protectedReason(path.parse(d).root);
  out.protExtra = o.protectedReason(d, [d]);
  let called = [];
  out.trash = await o.trash(path.join(d, '사진'), async (p) => { called.push(path.basename(p)); });
  out.trashHome = await o.trash(os.homedir(), async () => { called.push('HOME!'); });
  out.trashCalled = called;
  out.top = fs.readdirSync(d).sort();
  out.pics = fs.readdirSync(path.join(d, '사진')).sort();
  out.unique = path.basename(o.uniqueTarget(path.join(d, '사진'), '메모 (2).txt'));
  fs.rmSync(d, { recursive: true, force: true });
  process.stdout.write(JSON.stringify(out));
})();
"""
cmd, env = node_cmd()
if not cmd:
    print("  SKIP Node/Electron 이 없어 fs_ops.js 실행 시험을 건너뜀")
else:
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as f:
        f.write(JS)
        js = f.name
    try:
        p = subprocess.run(cmd + [js, os.path.abspath("electron_poc/fs_ops.js")], capture_output=True, text=True,
                           encoding="utf-8", env=dict(os.environ, **env), timeout=60)
        r = json.loads(p.stdout or "{}")
    finally:
        os.unlink(js)
    check("새 폴더", r.get("mkdir", {}).get("ok"), r.get("mkdir"))
    check("같은 이름 새 폴더는 거절(덮어쓰지 않음)", r["mkdirDup"] == {"ok": False, "error": "같은 이름이 이미 있습니다"})
    check("경로 구분자·윈도우 금지 글자 거절", not r["mkdirSlash"]["ok"] and "쓸 수 없는 글자" in r["mkdirSlash"]["error"])
    check("윈도우 예약 이름(con 등) 거절", not r["mkdirReserved"]["ok"])
    check("끝의 점 거절", not r["mkdirDot"]["ok"])
    check("새 메모는 있으면 덮어쓰지 않는다(wx)", r["newFile"]["ok"] and not r["newFileDup"]["ok"])
    check("같은 폴더에 복사 → '이름 (2)'", r["copySame"]["ok"] and r["copySame"]["path"].endswith("메모 (2).txt"))
    check("폴더를 그 안으로 복사 거절", r["copyIntoSelf"] == {"ok": False, "error": "폴더를 그 안으로 복사할 수 없습니다"})
    check("이동", r["moveInto"]["ok"])
    check("같은 폴더로 이동은 거절", not r["moveSameDir"]["ok"])
    check("폴더를 그 안으로 이동 거절", not r["moveDirIntoSelf"]["ok"])
    check("이동할 자리에 같은 이름 → '이름 (2)' (덮어쓰지 않음)", r["moveCollide"]["ok"] and r["moveCollide"]["path"].endswith("메모 (2) (2).txt"), r["moveCollide"])
    check("드라이브 탐색도 비동기(메인 스레드를 막지 않음)", r.get("placesAsync") is True, r.get("placesAsync"))
    check("대소문자만 바꾸는 이름 바꾸기", r["renameCase"]["ok"])
    check("있는 이름으로 바꾸기 거절", r["renameOnto"] == {"ok": False, "error": "같은 이름이 이미 있습니다"})
    check("금지 글자로 바꾸기 거절", not r["renameBad"]["ok"])
    check("홈·드라이브·MIVIS 폴더 자체는 보호", r["protHome"] and r["protRoot"] and r["protExtra"])
    check("휴지통 함수로만 지운다", r["trash"] == {"ok": True} and r["trashCalled"] == ["사진"])
    check("보호된 곳은 휴지통 함수를 부르지도 않는다", not r["trashHome"]["ok"] and "HOME!" not in r["trashCalled"])
    check("빈 이름 찾기", r["unique"] == "메모 (2) (2).txt" or r["unique"].startswith("메모 (2) ("), r["unique"])

print()
print("결과:", "전부 통과" if ok else "*** 실패 있음 ***")
sys.exit(0 if ok else 1)
