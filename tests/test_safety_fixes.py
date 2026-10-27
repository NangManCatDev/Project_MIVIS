# -*- coding: utf-8 -*-
"""전체 감사(2026-10-27)에서 나온 안전·데이터 손실 결함의 회귀 시험.

  · 설정 파일을 못 읽으면 기본값으로 켜되 config.json 을 쓰지 않는다(키가 기본값으로 덮이던 것). BOM 은 읽는다.
  · AI 파일 읽기: 키 파일의 사본·백업도 막고, 모델에게 주는 글에서 키 모양을 가린다.
  · 웹 조작 판정: href="#"·onclick 링크, 끼워진 창(iframe), alt 에만 있는 위험어.
  · 백그라운드(예약·BDI): 부작용 도구(side_effect)는 실행하지 않는다. BDI 작업은 백그라운드 문맥으로 돈다.
  · 지도 팝업은 글자 노드로(XSS), '진짜 Chrome 에서 열기'는 셸을 거치지 않는다(명령 주입).
  · 콘솔: 폴더·자동완성 줄은 환경변수로(’ 따옴표 주입), 표식은 줄바꿈 뒤.
  · 확인 상자: Enter 는 이름 칸에서만, 위험한 확인은 '취소'에 포커스.
  · 배포 목록 *.js, UTF-8 아닌 파일은 편집기로 열지 않음, 캐릭터 편집이 prompt·ttsModel 을 덮지 않음,
    BDI 기억 편집이 다른 대화에 저장되지 않음, 보호 경로(\\?\·8.3·상위 폴더), 두 번째 실행 막기.
"""
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, ".")
from _appsrc import app_source  # main/app.py + main/app_parts/*.py
ok = True


def check(label, cond, extra=""):
    global ok
    print(("  OK   " if cond else "  FAIL ") + label + ((" | " + str(extra)[:220]) if extra else ""))
    if not cond:
        ok = False


read = lambda p: open(p, encoding="utf-8").read()

print("=== 설정 파일 ===")
from main.app import MivisApp


class Cfg:
    _load_config = MivisApp._load_config
    _write_config = MivisApp._write_config

    def __init__(self, path):
        self.config_path = Path(path)
        self._config_load_error = None
        self._config_load_backup = None
        import threading
        self._config_write_lock = threading.Lock()


tmp = Path(tempfile.mkdtemp(prefix="mivis-cfg-test-"))
bom = tmp / "bom.json"
bom.write_bytes("\ufeff".encode("utf-8") + json.dumps({"llm": {"api_key": "sk-keep"}}).encode("utf-8"))
c = Cfg(bom)
conf = c._load_config()
check("BOM 붙은 config 도 읽는다(메모장·PowerShell 5.1)", conf["llm"]["api_key"] == "sk-keep" and c._config_load_error is None)
bad = tmp / "bad.json"
bad.write_text('{"llm": {"api_key": "sk-keep",}}', encoding="utf-8")
original = bad.read_bytes()
c2 = Cfg(bad)
conf2 = c2._load_config()
check("깨진 config → 기본값으로 켜되 사유를 남긴다", c2._config_load_error and conf2["llm"]["api_key"] == "")
check("깨진 원본의 사본을 남긴다", c2._config_load_backup and Path(c2._config_load_backup).read_bytes() == original)
c2.config = conf2
try:
    c2._write_config()
    refused = False
except RuntimeError as e:
    refused = "저장하지 않습니다" in str(e)
check("그 실행에서는 config.json 을 쓰지 않는다(원본 보존)", refused and bad.read_bytes() == original)
src_app = app_source()
check("시작 점검이 매번 화면에 알린다", "설정 파일(config.json)을 읽지 못해 기본값으로 켰습니다" in src_app)
check("로드 실패 때 logging.error(루트 자동설정 → mivis.log 누락)를 부르지 않는다",
      "logging.error(f\"설정 파일 로드 실패" not in src_app)
shutil.rmtree(tmp, ignore_errors=True)

print("=== AI 파일 읽기 ===")
from main.llm.agent_tools import _is_denied, _redact_secrets, _judge_web_action
for name, want in [("config.json.bak", True), ("config.json.bak-20260819-093918", True), ("config.json.corrupt-1", True),
                   (".mobile_token", True), ("token.json.disabled-leak", True), ("api_key.txt", True),
                   ("config.json5", False), ("tokenizer.py", False), ("README.md", False), ("id_rsa.pub", False), ("id_rsa", True),
                   ("tokens.css", False), ("design_tokens.css", False), ("tokens.py", False), ("passwords.txt", True),
                   ("token.json", True)]:
    check("deny %-34s → %s" % (name, want), _is_denied(Path("C:/x") / name) is want)
red = _redact_secrets('a sk-proj-' + 'x' * 30 + ' b AIza' + 'B' * 35 + ' "api_key": "0123456789abcdef", "max_tokens": 4096')
check("모델에게 주는 글에서 키 모양을 가린다(이름 붙은 값 포함, 짧은 숫자는 그대로)",
      "sk-proj" not in red and "AIza" not in red and "0123456789abcdef" not in red and '"max_tokens": 4096' in red, red)
code = ("tokenizer = AutoTokenizer.from_pretrained(name)\n    self.token_count = len(tokens)\n"
        "api_key = config['llm']['api_key']\n")
check("코드의 대입은 가리지 않는다(edit_file·write_file 이 깨지지 않게)", _redact_secrets(code) == code, _redact_secrets(code))
env = "OPENAI_API_KEY=abcdef0123456789abcdef\nKAKAO_SECRET: 0123456789abcdef01\nDEBUG=1\npassword = 'hunter2hunter2'\n"
re_env = _redact_secrets(env)
check(".env·yaml·따옴표 리터럴의 키 값은 가린다",
      "abcdef0123456789abcdef" not in re_env and "0123456789abcdef01" not in re_env and "hunter2hunter2" not in re_env
      and "DEBUG=1" in re_env, re_env)
check("가림은 모델에게 주는 글에만(화면은 원문)", "content = _redact_secrets(content)" in read("main/llm/agent_tools.py"))

print("=== 웹 조작 판정 ===")
J = lambda info, op="click", submit=False: _judge_web_action(info, op, submit)[0]
check("<a href=\"#none\" onclick> 바로구매 → 묻는다", J({"tag": "a", "href": "https://s/#none", "hrefAttr": "#none", "onclick": True, "text": "바로구매"}) == "ask")
check("<a href=\"#\"> 삭제 → 묻는다", J({"tag": "a", "href": "https://s/#", "hrefAttr": "#", "text": "삭제"}) == "ask")
check("javascript: 링크 → 묻는다", J({"tag": "a", "href": "https://s/", "hrefAttr": "javascript:buy()", "text": "결제"}) == "ask")
check("진짜 링크(기사 제목에 '구매')는 통과", J({"tag": "a", "href": "https://n/a/1", "hrefAttr": "/a/1", "text": "구매 가이드"}) == "ok")
check("끼워진 창(iframe) 누르기 → 묻는다", J({"tag": "iframe"}) == "ask")
check("끼워진 창에 입력 → 하지 않는다", J({"tag": "iframe"}, "type") == "block")
check("위험어가 alt 에만(이미지 버튼) → 묻는다", J({"tag": "button", "text": "", "words": "결제하기"}) == "ask")
ab = read("main/static/js/tabs/agent_browser.js")
check("렌더러가 hrefAttr·onclick·words 를 세 검사 모두에서 보낸다",
      ab.count("hrefAttr") >= 3 and ab.count("WORDS_JS +") == 2 and "words: words" in ab)

print("=== 백그라운드 부작용 ===")
from main.llm.llm_client import LLMClient


class FakeLLM:
    _execute_function = LLMClient._execute_function

    def __init__(self):
        self.functions = {"cancel_scheduled_task": lambda: "실행됨", "web_search": lambda: "검색됨"}
        self.function_meta = {"cancel_scheduled_task": {"group": "schedule", "side_effect": True},
                              "web_search": {"group": "web"}}


f = FakeLLM()
st = {}
r = f._execute_function("cancel_scheduled_task", {}, background=True, status=st)
check("백그라운드에선 부작용 도구를 실행하지 않는다", "실행됨" not in r and st.get("reason") == "background_side_effect", r)
check("사람이 시킨 턴에서는 그대로 실행", f._execute_function("cancel_scheduled_task", {}, background=False) == "실행됨")
check("읽기 도구는 백그라운드에서도 실행", f._execute_function("web_search", {}, background=True) == "검색됨")
want_side = {"set_morning_briefing", "cancel_scheduled_task", "run_scheduled_task_now",
             "ui_open", "ui_tab", "ui_music", "ui_mode", "play_youtube", "browser_ask_login",
             "start_intention", "resume_intention", "advance_intention", "finish_intention", "fail_intention", "update_intention"}
srcs = read("main/llm/agent_tools.py") + app_source() + read("main/bdi/tools.py")
marked = set(re.findall(r"func=([a-z_]+), group=[^)]*side_effect=True", srcs))
marked |= set(re.findall(r"\n\s+([a-z_]+), group=GROUP_[A-Z]+, side_effect=True", srcs))
if "func=play_youtube,\n        group=\"media\",\n        side_effect=True" in srcs:
    marked.add("play_youtube")
check("부작용 도구 15개에 표시", want_side <= marked, sorted(want_side - marked))
check("morning_briefing 은 글을 모아 돌려주기만 한다 — 부작용 표시 없음(예약·BDI 에서 막히지 않게)",
      "morning_briefing" not in marked)
check("BDI 작업 스레드는 백그라운드 문맥 + 읽기 위주 그룹",
      "self._turn_local.background = True\n                self._turn_local.cid = intention.conversation_id" in src_app
      and "or list(self._BDI_BACKGROUND_GROUPS)" in src_app)
check("의도 도구는 그 턴의 대화를 본다(앞 탭 아님)", "get_cid=self._turn_cid," in src_app)

print("=== 화면·Electron ===")
chat, mainjs, pre, pkg = read("main/static/js/chat/chat.js"), read("electron_poc/main.js"), read("electron_poc/preload.js"), read("electron_poc/package.json")
chat_code = re.sub(r"//[^\n]*", "", chat)        # 주석 속 설명('bindPopup(문자열)은 …')은 빼고 본다
check("지도 팝업은 글자 노드로(XSS)", "bindPopup(popupText(info.title))" in chat and "bindPopup(popupText('출발: '" in chat
      and not re.search(r"bindPopup\((?!popupText)", chat_code))
check("'진짜 Chrome 에서 열기'는 셸을 거치지 않는다", "spawn('cmd', ['/c', 'start'" not in mainjs
      and "shell.openExternal(parsed.href)" in mainjs and "/^https?:$/.test(parsed.protocol)" in mainjs)
check("콘솔: 폴더·자동완성 줄은 환경변수로, 명령은 EncodedCommand",
      "MIVIS_TERM_CWD: base" in mainjs and "MIVIS_TERM_LINE:" in mainjs and "replace(/'/g, \"''\")" not in mainjs
      and "'-EncodedCommand',\n    Buffer.from(ps, 'utf16le')" in mainjs)
check("콘솔: 표식은 줄을 바꿔(끝 # 주석에 먹히지 않게)", "String(command == null ? '' : command) + \"\\n\"" in mainjs)
check("콘솔: 시간 초과는 트리째 끄고 알린다", "'taskkill', ['/PID', String(cp.pid), '/T', '/F']" in mainjs and "초 안에 끝나지 않아 멈췄습니다" in mainjs)
check("배포 목록은 *.js(새 모듈이 빠지지 않게)", '"*.js"' in pkg)
check("UTF-8 아닌 파일은 편집기로 열지 않는다", "new TextDecoder('utf-8', { fatal: true })" in mainjs)
check("두 번째 실행 막기", "app.requestSingleInstanceLock()" in mainjs and "app.on('second-instance'" in mainjs)
ft = read("main/static/js/tabs/files_tab.js")
check("확인 상자: Enter 는 이름 칸에서만, 위험하면 '취소'에 포커스",
      "if (e.key === 'Enter' && e.target === input)" in ft and "(o.danger ? no : yes).focus()" in ft)
cc = read("main/static/js/tabs/char_create_tab.js")
check("캐릭터 편집은 prompt·ttsModel 을 보내지 않는다",
      re.search(r"if \(_mode !== 'edit'\) \{[\s\S]{0,400}fields\.prompt = '';\s*fields\.ttsModel = name;", cc) is not None)
bt = read("main/static/js/tabs/bdi_tab.js")
check("BDI 기억 편집은 그 대화에만(다른 대화 상태가 오면 버리고, 열 때 묻는다)",
      "nextCid !== _memCid" in bt and "저장하지 않은 기억 편집이 있습니다" in bt)
dc = read("electron_poc/device_control.js")
check("PowerShell 따옴표류(’ 등) 전부 이스케이프", "/['‘’‚‛]/g" in dc)

print("=== 보호 경로 (Node) ===")
node = shutil.which("node")
exe = os.path.join("electron_poc", "node_modules", "electron", "dist", "electron.exe" if os.name == "nt" else "electron")
cmd, env = ([node], {}) if node else (([exe], {"ELECTRON_RUN_AS_NODE": "1"}) if os.path.exists(exe) else (None, None))
if not cmd:
    print("  SKIP Node 없음")
else:
    js = r"""
const o = require(process.argv[2]), os = require('os'), path = require('path'), fs = require('fs');
const root = fs.mkdtempSync(path.join(os.tmpdir(), 'mivis-guard-'));
const inner = path.join(root, 'app'); fs.mkdirSync(inner);
const out = {
  same: o.protectedReason(inner, [inner]),
  trailing: o.protectedReason(inner + path.sep, [inner]),
  parent: o.protectedReason(root, [inner]),
  child: o.protectedReason(path.join(inner, 'x'), [inner]),
  homeParent: o.protectedReason(path.dirname(os.homedir()), []),
  unc: process.platform === 'win32' ? o.protectedReason('\\\\?\\' + inner, [inner]) : 'n/a',
};
fs.rmSync(root, { recursive: true, force: true });
process.stdout.write(JSON.stringify(out));
"""
    d = tempfile.mkdtemp()
    jp = os.path.join(d, "g.js")
    open(jp, "w", encoding="utf-8").write(js)
    p = subprocess.run(cmd + [jp, os.path.abspath("electron_poc/fs_ops.js")], capture_output=True, text=True,
                       encoding="utf-8", env=dict(os.environ, **env), timeout=60)
    shutil.rmtree(d, ignore_errors=True)
    g = json.loads(p.stdout or "{}")
    check("보호 폴더 자체·끝 구분자", "자체" in g.get("same", "") and "자체" in g.get("trailing", ""), g)
    check("보호 폴더를 품은 상위 폴더도 막는다", "품은" in g.get("parent", ""), g)
    check("보호 폴더 안쪽은 다룰 수 있다", g.get("child") == "", g)
    check("홈을 품은 폴더(C:\\Users)도 막는다", "품은" in g.get("homeParent", ""), g)
    check("\\\\?\\ 접두로 우회되지 않는다", g.get("unc") in ("n/a",) or "자체" in g.get("unc", ""), g)

print()
print("결과:", "전부 통과" if ok else "*** 실패 있음 ***")
sys.exit(0 if ok else 1)
