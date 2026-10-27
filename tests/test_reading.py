# -*- coding: utf-8 -*-
"""긴 문서 읽기 — 임베딩을 못 써도 '관련 부분'을 고른다 · 무거운 페이지도 시간 안에 읽는다.

배경(2026-10-27 실측):
  · 대화 AI 를 Claude 구독으로 바꾸자 임베딩 클라이언트가 없어 긴 문서는 늘 앞 6천 자만 읽혔다.
    OpenAI 크레딧이 바닥난 뒤로는 읽을 때마다 실패 왕복까지 했다.
  · 광고가 많은 뉴스 기사는 렌더러 47개를 띄우고 본문 읽기가 15초 안에 돌아오지 않았다.
지키는 것:
  · 임베딩 클라이언트는 대화 AI 와 따로 구한다(OpenAI 키가 있으면).
  · 크레딧·키 실패면 10분 쉬고, 그동안은 낱말 검색(한글 2글자 조각, 조사 떼기).
  · 질문과 겹치는 데가 없으면 앞부분(예전 동작).
  · 렌더러는 11초 마감에 그때까지 그려진 글자를 준다. AI 프로필은 광고·추적 요청을 막는다.
"""
import json
import sys

sys.path.insert(0, ".")
from main.llm import agent_rag as r

ok = True


def check(label, cond, extra=""):
    global ok
    print(("  OK   " if cond else "  FAIL ") + label + ((" | " + str(extra)[:300]) if extra else ""))
    if not cond:
        ok = False


print("=== 낱말 조각 ===")
check("조사를 떼고 2글자 조각", r._grams("노량에서의 최후") == ["노량", "최후"], r._grams("노량에서의 최후"))
check("임진왜란의 거북선을 → 임진·진왜·왜란·거북·북선", r._grams("임진왜란의 거북선을") == ["임진", "진왜", "왜란", "거북", "북선"])
check("영문은 낱말(3글자 이상), 불용어 제외", r._grams("What is the Transformer model") == ["transformer", "model"],
      r._grams("What is the Transformer model"))
check("'요약해줘' 류 보조어만 있으면 조각이 없다", r._grams("요약 정리") == [])

print("=== 낱말 검색 ===")
FILL = "이 문단은 주제와 상관없는 배경 설명으로 여러 문장이 이어진다. 날씨와 음식 이야기가 섞여 있다. " * 12
DOC = "\n\n".join([
    "이순신은 조선 중기의 무신이다. " + FILL,
    "젊은 시절 무과에 급제하여 여러 관직을 거쳤다. " + FILL,
] + [FILL] * 9 + [                                   # 관련 문단이 앞 6천 자(앞부분 절단 크기) 밖에 오게
    "1597년 명량 해전에서 13척의 배로 133척의 왜선을 물리쳤다. 명량 해전은 조류를 이용한 승리로 꼽힌다. " + FILL[:300],
    "말년의 이야기와 후대의 평가가 이어진다. " + FILL,
    "1598년 노량 해전에서 전사하였다. 노량에서 그는 '나의 죽음을 알리지 말라'고 했다. " + FILL[:300],
] + [FILL] * 10)
got = r.keyword_retrieve(DOC, "명량 해전 결과")
check("관련 문단(명량)을 고른다", got and "13척" in got, (got or "")[:120])
check("문서 앞부분 절단(6천 자)과 달리 뒤쪽 문단도 고른다", "명량" not in DOC[:6000] and "13척" in (got or ""),
      DOC.index("명량"))
got = r.keyword_retrieve(DOC, "노량에서의 최후")
check("조사가 붙은 질문도 맞춘다(노량에서의 → 노량)", got and "나의 죽음" in got, (got or "")[:120])
check("발췌는 예산 안(9천 자 남짓)", len(got or "") <= r._CTX_CHAR_BUDGET + 1200, len(got or ""))
check("겹치는 데가 없으면 None(→ 호출부가 앞부분)", r.keyword_retrieve(DOC, "양자 컴퓨터") is None)

print("=== retrieve: 임베딩 → 낱말 검색 ===")
r._embed_down.update(until=0, why="")
check("클라이언트가 없으면 낱말 검색", "13척" in (r.retrieve(None, "u", DOC, "명량 해전") or ""))


class Quota(Exception):
    code = "insufficient_quota"


class Emb:
    n = 0

    def create(self, **kw):
        Emb.n += 1
        raise Quota("Error code: 429 insufficient_quota")


c = type("C", (), {"embeddings": Emb()})()
a = r.retrieve(c, "u1", DOC, "명량 해전")
b = r.retrieve(c, "u2", DOC, "노량 해전")
check("크레딧 소진 → 이번엔 낱말 검색으로 답한다", a and "13척" in a)
check("…그리고 10분 쉰다 — 다음 읽기는 임베딩을 두드리지 않는다", Emb.n == 1 and r.embeddings_resting() == "크레딧 소진"
      and b and "노량" in b, (Emb.n, r.embeddings_resting()))
r._embed_down.update(until=0, why="")


class Flaky:
    n = 0

    def create(self, **kw):
        Flaky.n += 1
        raise TimeoutError("read timed out")


r.retrieve(type("C", (), {"embeddings": Flaky()})(), "u3", DOC, "명량")
check("일시 오류(타임아웃)는 쉬지 않는다 — 다음엔 다시 시도", r.embeddings_resting() == "")

print("=== 임베딩 클라이언트 ===")
import openai  # noqa: E402

made = []
_orig = openai.OpenAI


class FakeOpenAI:
    def __init__(self, **kw):
        made.append(kw)
        self.embeddings = object()


openai.OpenAI = FakeOpenAI
try:
    r._client_cache.clear()
    cc_app = type("A", (), {"llm_client": type("L", (), {})(), "config": {"llm": {"provider": "claude_code",
                                                                                  "api_key": "sk-proj-x"}}})()
    ec = r.embedding_client(cc_app)
    check("대화 AI 가 Claude 여도 OpenAI 키로 임베딩 클라이언트를 따로 만든다", isinstance(ec, FakeOpenAI)
          and made[-1]["api_key"] == "sk-proj-x" and made[-1]["max_retries"] == 0)
    check("같은 키면 다시 만들지 않는다", r.embedding_client(cc_app) is ec and len(made) == 1)
    ant = type("A", (), {"llm_client": None, "config": {"llm": {"api_key": "sk-ant-zzz"}}})()
    import os
    os.environ.pop("OPENAI_API_KEY", None)
    check("Anthropic 키는 쓰지 않는다(OpenAI 키가 없으면 None)", r.embedding_client(ant) is None)
    own = type("C", (), {"embeddings": object()})()
    oa = type("A", (), {"llm_client": type("L", (), {"client": own})(), "config": {}})()
    check("대화 AI 가 OpenAI 면 그 클라이언트를 그대로", r.embedding_client(oa) is own)
finally:
    openai.OpenAI = _orig
    r._client_cache.clear()

print("=== read_web_page: Claude 구독에서도 관련 부분 ===")
from main.llm import agent_tools as at  # noqa: E402
from main.llm.llm_client import LLMClient  # noqa: E402


class G:
    def _send(self, *a):
        pass

    def request(self, fn, *a, timeout=12.0):
        return DOC if fn == "readAgentWebPage" else None


class L(LLMClient):
    pass


app = type("A", (), {"gui": G(), "config": {"agent_fs": {}, "llm": {"provider": "claude_code", "api_key": ""}},
                     "llm_client": None})()
llm = L()
at.register_agent_tools(llm, app)
out = llm.functions["read_web_page"]("명량 해전 결과")
check("앞부분 절단이 아니라 관련 부분 발췌", out.startswith("[질문 '명량 해전 결과'") and "13척" in out, out[:160])

print("=== 렌더러·Electron ===")
ab = open("main/static/js/tabs/agent_browser.js", encoding="utf-8").read()
mj = open("electron_poc/main.js", encoding="utf-8").read()
check("본문 읽기 11초 마감 → 그려진 글자라도", "READ_DEADLINE_MS = 11000" in ab and "document.body.innerText" in ab)
check("8초 넘게 로딩 중이면 훑기 스크롤을 건너뛴다(지연 로딩을 더 깨우지 않게)",
      "if (loading) { extract(); return; }" in ab)
blk = mj[mj.index("function blockAgentAds()"):]
blk = blk[:blk.index("\n}\n")]
check("광고 차단은 AI 프로필에만(사용자 브라우저는 그대로)", "AGENT_PARTITIONS" in blk and "mivis-browser" not in blk)
check("기동 때 켠다", "app.whenReady().then(() => {\r\n  blockAgentAds();" in mj or "app.whenReady().then(() => {\n  blockAgentAds();" in mj)
hosts = mj[mj.index("const AGENT_AD_HOSTS = ["):mj.index("];", mj.index("const AGENT_AD_HOSTS = ["))]
check("대표 광고망은 막고, 로그인·동의 창에 쓰이는 것(페이스북 SDK·태그매니저)은 막지 않는다",
      "'doubleclick.net'" in hosts and "'taboola.com'" in hosts and "facebook" not in hosts and "googletagmanager" not in hosts)

print()
print("결과:", "전부 통과" if ok else "*** 실패 있음 ***")
sys.exit(0 if ok else 1)
