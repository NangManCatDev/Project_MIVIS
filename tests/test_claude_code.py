# -*- coding: utf-8 -*-
"""provider "claude_code" — ClaudeCodeLLMClient 단위. **실제 claude.exe 를 띄우지 않는다.**

SDK 를 가짜로 바꿔 끼우고 클라이언트가 SDK 에 무엇을 넘기는지만 본다. 구독 한도를 쓰지
않으므로 언제든 돌려도 된다. 실구독 통합 확인은 PR 설명에 기록했다(세션·resume·도구 스레드).

여기서 지키는 것 중 둘은 **돈과 안전**이다 — 깨지면 조용히 깨진다:
  · API 키로 과금되지 않는다(하위 프로세스 키 비움 + 연결 직후 구독 확인)
  · MIVIS 가 등록한 도구 말고는 존재하지 않는다(내장 도구 제거 + 계정 커넥터 차단)
"""
import asyncio
import os
import sys
import threading
from types import SimpleNamespace

sys.path.insert(0, ".")
from _appsrc import app_source  # main/app.py + main/app_parts/*.py
from main.llm import llm_claude_code as cc
from main.llm.llm_client import create_llm_client

ok = True


def check(label, cond, extra=""):
    global ok
    print(("  OK   " if cond else "  FAIL ") + label + ((" | " + str(extra)) if extra else ""))
    if not cond:
        ok = False


# ─── 가짜 SDK ───────────────────────────────────────────────────────────────
class StreamEvent:
    def __init__(self, event):
        self.event = event


class TextBlock:
    def __init__(self, text):
        self.text = text


class ToolUseBlock:
    def __init__(self, name):
        self.name = name


class AssistantMessage:
    def __init__(self, content):
        self.content = content


class RateLimitEvent:
    def __init__(self, info):
        self.rate_limit_info = info


class ResultMessage:
    def __init__(self, session_id="sid-1", is_error=False, api_error_status=None):
        self.session_id = session_id
        self.is_error = is_error
        self.api_error_status = api_error_status
        self.subtype = "error" if is_error else "success"
        self.errors = []
        self.result = ""


class FakeClient:
    instances = []
    account = {}
    script = []          # query 마다 하나씩 꺼내 쓰는 단계 목록

    def __init__(self, options):
        self.options = options
        self.queries, self.toggles, self.tool_results = [], [], []
        self.disconnected = False
        FakeClient.instances.append(self)

    async def connect(self):
        pass

    async def get_server_info(self):
        return {"account": dict(FakeClient.account), "pid": 1}

    async def disconnect(self):
        self.disconnected = True

    async def toggle_mcp_server(self, name, enabled):
        self.toggles.append((name, enabled))

    async def set_model(self, model):
        pass

    async def interrupt(self):
        pass

    async def query(self, prompt):
        self.queries.append(prompt)

    async def receive_response(self):
        steps = FakeClient.script.pop(0) if FakeClient.script else [("text", "ok")]
        err = None
        for st in steps:
            if st[0] == "delta":
                yield StreamEvent({"type": "content_block_delta",
                                   "delta": {"type": "text_delta", "text": st[1]}})
            elif st[0] == "text":
                yield AssistantMessage([TextBlock(st[1])])
            elif st[0] == "tool":
                yield AssistantMessage([ToolUseBlock(st[1])])
                for srv in self.options["mcp_servers"].values():
                    for t in srv["tools"]:
                        if t.name == st[1]:
                            self.tool_results.append(await t.handler(st[2]))
            elif st[0] == "rate":
                yield RateLimitEvent(SimpleNamespace(status="rejected", resets_at=None))
                err = 429
        yield ResultMessage(is_error=err is not None, api_error_status=err)


def _tool(name, desc, schema):
    return lambda h: SimpleNamespace(name=name, handler=h, schema=schema)


FAKE_SDK = SimpleNamespace(
    ClaudeAgentOptions=lambda **kw: kw,
    ClaudeSDKClient=FakeClient,
    PermissionResultDeny=lambda message: ("deny", message),
    create_sdk_mcp_server=lambda name, tools: {"name": name, "tools": tools},
    tool=_tool,
    StreamEvent=StreamEvent, AssistantMessage=AssistantMessage, TextBlock=TextBlock,
    ToolUseBlock=ToolUseBlock, RateLimitEvent=RateLimitEvent, ResultMessage=ResultMessage,
)
SUBSCRIBED = {"subscriptionType": "Claude Max", "apiProvider": "firstParty"}


def new_client():
    c = create_llm_client("claude_code", "", "claude-opus-5-5")
    c._sdk, c._loop, c._cwd = FAKE_SDK, cc._Loop(), os.getcwd()
    c.system_prompt = "너는 일레이나다."
    return c


MAIN = threading.get_ident()
ran_in = []


def get_secret_word():
    ran_in.append(threading.get_ident())
    return "은하수고양이"


def get_time():
    return "12:00"


# ═══ 1) 팩토리 ═══════════════════════════════════════════════════════════
print("=== 1) 팩토리 ===")
c0 = create_llm_client("claude_code", "sk-openai-key", "gpt-4o", aux_model="gpt-4o-mini")
check("모델 칸에 남은 gpt-4o 는 Claude 기본 모델로 바꾼다", c0.model == "claude-opus-5-5", c0.model)
check("보조 모델도 haiku 로 바꾼다", c0.aux_model == "claude-haiku-5-5", c0.aux_model)
check("OpenAI 키를 들고 있지 않는다(임베딩용으로 config 에만 남는다)", c0.api_key is None)
check("별칭은 그대로 둔다", create_llm_client("claude_code", "", "sonnet").model == "sonnet")

# ═══ 2) 구독 전용 — API 키로 과금되지 않는다 ═══════════════════════════════
print("=== 2) 구독 전용 ===")
for label, acct in (("API 키로 잡힌 경우", {"apiKeySource": "ANTHROPIC_API_KEY", "tokenSource": "claude.ai"}),
                    ("로그인이 없는 경우", {})):
    FakeClient.instances.clear()
    FakeClient.account = acct
    c = new_client()
    out = c.chat_stream("안녕", history=[])
    fc = FakeClient.instances[-1]
    check("%s: 실패로 끝난다" % label, out is None)
    check("%s: **질문을 보내기 전에** 끊는다" % label, fc.queries == [] and fc.disconnected)
    check("%s: 사유가 사람 말로 나간다" % label,
          c.last_error == "auth" and "로그인" in (c.last_error_message or ""), c.last_error_message)

FakeClient.account = SUBSCRIBED
FakeClient.instances.clear()
c = new_client()
c.register_function("get_time", "시각", {"type": "object", "properties": {}}, get_time, group="core")
c.register_function("get_secret_word", "암호", {"type": "object", "properties": {}},
                    get_secret_word, group="intention_active")
h = []
FakeClient.script = [[("delta", "안"), ("delta", "녕"), ("text", "안녕")]]
chunks = []
out = c.chat_stream("안녕", history=h, on_chunk=chunks.append)
opts = FakeClient.instances[-1].options
check("하위 프로세스에 ANTHROPIC_API_KEY 를 **빈 값으로** 넘긴다(상속 차단)",
      opts["env"].get("ANTHROPIC_API_KEY") == "" and opts["env"].get("ANTHROPIC_AUTH_TOKEN") == "",
      opts["env"])
from main.app import MivisApp
check("도구 한 번 상한(MCP_TOOL_TIMEOUT)이 사람 승인 대기보다 길다"
      "(짧으면 사람이 눌러도 이미 끊겨 있다 — 실구독에서 70초 승인 대기 통과 확인)",
      int(opts["env"].get("MCP_TOOL_TIMEOUT", "0")) > MivisApp.APPROVAL_TIMEOUT * 1000,
      opts["env"].get("MCP_TOOL_TIMEOUT"))

# ═══ 3) 도구는 MIVIS 것만 ═════════════════════════════════════════════════
print("=== 3) 도구 화이트리스트 ===")
check("내장 도구(Bash·Write·Edit…)를 전부 뺀다", opts["tools"] == [], opts["tools"])
check("계정의 claude.ai 커넥터를 막는다(strict_mcp_config)", opts["strict_mcp_config"] is True)
check("~/.claude 설정·CLAUDE.md 를 안 읽는다", opts["setting_sources"] == [])
check("자동 승인은 MIVIS 서버 도구뿐",
      opts["allowed_tools"] and all(t.startswith("mcp__mivis_") for t in opts["allowed_tools"]),
      opts["allowed_tools"])
check("그룹마다 서버를 따로 둔다(턴별 노출 전환용)",
      set(opts["mcp_servers"]) == {"mivis_core", "mivis_intention_active"}, list(opts["mcp_servers"]))
deny = asyncio.run(opts["can_use_tool"]("Bash", {}, None))
check("정체불명 도구 요청은 거부한다(안전망)", deny[0] == "deny", deny)

# ═══ 4) 기본 턴 ═══════════════════════════════════════════════════════════
print("=== 4) 기본 턴 ===")
check("스트리밍 조각을 on_chunk 로 흘린다", chunks == ["안", "녕"], chunks)
check("최종 답을 돌려준다", out == "안녕", out)
check("history 사본에 user/assistant 가 남는다",
      [m["role"] for m in h] == ["user", "assistant"] and h[1]["content"] == "안녕")

# ═══ 5) 도구 다리 — 실행은 호출한 스레드에서 ══════════════════════════════
print("=== 5) 도구 실행 ===")
fc = FakeClient.instances[-1]
starts, calls = [], []
FakeClient.script = [[("text", "확인해 볼게요"), ("tool", "get_secret_word", {}),
                      ("text", "은하수고양이예요")]]
out = c.chat_stream("암호?", history=h, on_tool_start=lambda n, a: starts.append(n),
                    on_tool_call=lambda n, a, r, ms, okk: calls.append((n, r, okk)))
check("도구가 chat_stream 을 부른 스레드에서 돈다(OpenAI 경로와 같은 스레드 계약)",
      ran_in and all(t == MAIN for t in ran_in), ran_in)
check("on_tool_start / on_tool_call 이 접두어 없는 이름으로 불린다",
      starts == ["get_secret_word"] and calls == [("get_secret_word", "은하수고양이", True)], (starts, calls))
check("도구 결과가 SDK 로 되돌아간다",
      fc.tool_results and fc.tool_results[0]["content"][0]["text"] == "은하수고양이")
check("최종 답 = 마지막 도구 호출 **이후** 텍스트", out == "은하수고양이예요", out)

# ═══ 6) 턴별 노출 범위 ═══════════════════════════════════════════════════
from main.llm.llm_client import ToolImage
c.register_function("look", "화면", {"type": "object", "properties": {}},
                    lambda: ToolImage("화면 이미지 640×400", "QUJD"), group="core")
FakeClient.script = [[("tool", "look", {}), ("text", "봤어요")]]
c.chat_stream("화면 봐", history=h)
img_res = FakeClient.instances[-1].tool_results[-1]
check("화면 이미지(ToolImage)는 claude_code 에 **이미지 블록**으로 간다",
      img_res["content"][0] == {"type": "image", "data": "QUJD", "mimeType": "image/jpeg"}
      and img_res["content"][1]["type"] == "text", img_res)
fc = FakeClient.instances[-1]

print("=== 6) 노출 범위 ===")
fc.toggles.clear()
c.chat_stream("잡담", history=h, tool_exclude=("intention_active",))
check("뺀 그룹의 서버를 끈다", fc.toggles == [("mivis_intention_active", False)], fc.toggles)
c.chat_stream("잡담2", history=h, tool_exclude=("intention_active",))
check("상태가 같으면 다시 토글하지 않는다(캐시 보존)", fc.toggles == [("mivis_intention_active", False)])
c.chat_stream("잡담3", history=h)
check("다시 노출할 때 켠다", fc.toggles[-1] == ("mivis_intention_active", True), fc.toggles)
# 노출을 꺼도 실행 검사는 따로 막는다(이중 잠금)
r = c._execute_function("get_secret_word", {}, allowed=c._allowed_names(None, ("intention_active",)))
check("노출과 별개로 실행도 allowed 가 막는다", "사용할 수 없는" in r, r)

# ═══ 7) <context> ════════════════════════════════════════════════════════
print("=== 7) <context> ===")
c.chat_stream("내 상태?", history=h, system_suffix="\n[Belief] 사용자는 배가 고프다.")
q = fc.queries[-1]
check("system_suffix 는 사용자 메시지 앞 <context> 로 간다",
      q.startswith("<context>") and "배가 고프다" in q and q.endswith("내 상태?"), q[:80])
check("<context> 는 history 사본에 새지 않는다", all("<context>" not in m["content"] for m in h))
c._remember_into(h, "assistant", "내일 10시에 치과 예약 있어요.")
c.chat_stream("뭐라고?", history=h)
check("세션 밖에서 끼운 능동발화를 다음 턴에 이월한다",
      "치과 예약" in fc.queries[-1] and "먼저 건넨 말" in fc.queries[-1], fc.queries[-1][:120])
c.chat_stream("그렇구나", history=h)
check("이월은 한 번만(다음 턴엔 다시 싣지 않는다)", "치과" not in fc.queries[-1])

h2 = [{"role": "user", "content": "내 이름은 철수야"}, {"role": "assistant", "content": "반가워요"}]
c.chat_stream("내 이름?", history=h2)
check("새 세션 + 기존 history → 복원 기록으로 재시드",
      "이전 대화" in FakeClient.instances[-1].queries[-1] and "철수" in FakeClient.instances[-1].queries[-1])
check("history 리스트마다 세션이 따로다", FakeClient.instances[-1] is not fc)

# ═══ 8) 재구성 — 도구가 바뀌면 resume 으로 다시 띄운다 ══════════════════════
print("=== 8) 재구성 ===")
n_before = len(FakeClient.instances)
c.register_function("get_weather", "날씨", {"type": "object", "properties": {}}, get_time, group="web")
c.chat_stream("날씨?", history=h)
fresh = FakeClient.instances[-1]
check("도구 등록이 바뀌면 다시 연결한다", len(FakeClient.instances) == n_before + 1 and fc.disconnected)
check("다시 연결할 때 resume 으로 기억을 잇는다", fresh.options["resume"] == "sid-1", fresh.options["resume"])
check("새 도구가 실린다", "mcp__mivis_web__get_weather" in fresh.options["allowed_tools"])

# ═══ 9) 한도 ════════════════════════════════════════════════════════════
print("=== 9) 구독 한도 ===")
FakeClient.script = [[("rate",)]]
out = c.chat_stream("또?", history=h)
check("한도에 걸리면 실패로 끝난다", out is None)
check("last_error=rate_limit + 사람 말 사유",
      c.last_error == "rate_limit" and "한도" in (c.last_error_message or ""), c.last_error_message)
check("깨진 턴의 세션은 끊어 둔다(다음 턴이 resume 으로 다시 붙는다)",
      next(s for s in c._sessions if s.hist is h).client is None)
c.chat_stream("이제 돼?", history=h)
check("다음 턴은 사유를 지운다", c.last_error is None and c.last_error_message is None)

# ═══ 10) 1회성 호출 · 백그라운드 ═══════════════════════════════════════════
print("=== 10) complete · Agent ===")
FakeClient.script = [[("text", '{"food": "김치찌개"}')]]
raw = c.complete("JSON 추출기", "김치찌개 먹었어", model=c.aux_model)
oneshot = FakeClient.instances[-1]
check("complete 가 답을 돌려준다", raw == '{"food": "김치찌개"}', raw)
check("complete 는 도구 없이·보조 모델로·한 턴만",
      oneshot.options["mcp_servers"] == {} and oneshot.options["model"] == "claude-haiku-5-5"
      and oneshot.options["max_turns"] == 1)
check("complete 세션은 끝나면 닫는다", oneshot.disconnected)
c.chat_stream("조사해", history=[], system_override="너는 작업 실행기다.",
              tool_groups=["core"], background=True, max_rounds=12)
ag = FakeClient.instances[-1]
check("Agent 는 system_override 를 system 으로 쓴다(캐릭터와 섞지 않는다)",
      ag.options["system_prompt"] == "너는 작업 실행기다.")
check("Agent 는 허용 그룹 밖 서버를 끈다",
      ("mivis_intention_active", False) in ag.toggles and ("mivis_core", False) not in ag.toggles,
      ag.toggles)
check("Agent 세션은 끝나면 닫는다", ag.disconnected)

c.close()
check("close() 가 살아 있는 세션을 모두 끊는다", all(s.client is None for s in c._sessions))

# retire — 설정 저장으로 바꿔 끼운 옛 클라이언트. 진행 중인 호출이 끝난 뒤에 닫고 루프도 멈춘다.
import threading as _th
r = new_client()
_gate = _th.Event()
_done = _th.Event()
with r._call():                                   # 흐르던 답변 하나를 흉내 낸다
    _t = _th.Thread(target=lambda: (r.retire(timeout=10), _done.set()), daemon=True)
    _t.start()
    _gate.wait(0.3)
    check("retire 는 진행 중인 호출을 끊지 않고 기다린다", not _done.is_set())
_done.wait(5)
check("호출이 끝나면 retire 가 마친다", _done.is_set())
_gate.wait(0.2)
check("retire 뒤 이벤트 루프가 멈춘다(설정 저장마다 루프 스레드가 쌓이지 않게)",
      not r._loop.loop.is_running())

# ═══ 11) 배선 ═══════════════════════════════════════════════════════════
print("=== 11) 배선 ===")
app = app_source()
check("claude_code 는 API 키 없이도 초기화된다", 'needs_key = llm_config.get("provider", "openai") != "claude_code"' in app)
check("설정 저장 때 옛 클라이언트를 정리한다(claude.exe 누수 방지)", "self._retire_llm_client(_old)" in app)
check("새 클라이언트는 initialize() 가 성공했을 때만 바꿔 끼운다",
      app.index("if new_client.initialize():") < app.index("self.llm_client = new_client"))
check("클라이언트가 준 실패 사유를 화면에 쓴다", 'getattr(self.llm_client, "last_error_message", None)' in app)
html = open("main/static/index.html", encoding="utf-8").read()
check("설정 드롭다운에 claude_code 가 있다", 'value="claude_code"' in html)

print()
print("결과:", "전부 통과" if ok else "*** 실패 있음 ***")
sys.exit(0 if ok else 1)
