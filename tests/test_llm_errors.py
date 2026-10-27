# -*- coding: utf-8 -*-
"""LLM 실패를 사용자에게 **맞는 이유로** 말하는가.

실측(2026-10-27): OpenAI 크레딧이 다 떨어졌는데(insufficient_quota / credit_balance_exhausted)
화면엔 "분당 토큰 한도에 걸렸으니 잠시 뒤 다시" 가 떴다. OpenAI 는 크레딧 소진도 429 로 주고,
우리는 429 를 전부 '분당 한도' 로 읽었다. 기다려도 풀리지 않는 일을 기다리라고 한 셈이다.
진짜 SDK 예외 객체로 확인한다 — 문자열을 흉내 낸 가짜로는 SDK 가 code/type 을 어디에
싣는지가 바뀌었을 때 못 잡는다.
"""
import sys

import httpx
import openai

sys.path.insert(0, ".")
from _appsrc import app_source  # main/app.py + main/app_parts/*.py
from main.llm.llm_client import OpenAILLMClient, _is_quota_exhausted, _is_rate_limit

ok = True


def check(label, cond, extra=""):
    global ok
    print(("  OK   " if cond else "  FAIL ") + label + ((" | " + str(extra)) if extra else ""))
    if not cond:
        ok = False


def err429(body):
    resp = httpx.Response(429, request=httpx.Request("POST", "https://api.openai.com/v1/chat/completions"))
    return openai.RateLimitError(body["error"]["message"], response=resp, body=body["error"])


QUOTA = err429({"error": {"message": "You have no credits remaining. Add credits to continue using the API.",
                          "type": "insufficient_quota", "param": None,
                          "code": "credit_balance_exhausted"}})
TPM = err429({"error": {"message": "Rate limit reached for gpt-4o on tokens per min (TPM): Limit 30000.",
                        "type": "tokens", "param": None, "code": "rate_limit_exceeded"}})

print("=== 분류 ===")
check("크레딧 소진은 quota 로 본다", _is_quota_exhausted(QUOTA))
check("분당 한도는 quota 가 아니다", not _is_quota_exhausted(TPM))
check("분당 한도는 여전히 rate limit", _is_rate_limit(TPM))


class Boom:
    def __init__(self, exc):
        self.exc = exc
        self.chat = self
        self.completions = self

    def create(self, **kw):
        raise self.exc


def turn(exc):
    c = OpenAILLMClient(api_key="x", model="gpt-4o")
    c.client = Boom(exc)
    out = c.chat_stream("안녕", history=[])
    return c, out


print("=== 화면에 갈 사유 ===")
c, out = turn(QUOTA)
check("크레딧 소진: 실패로 끝난다", out is None)
check("크레딧 소진: last_error=quota", c.last_error == "quota", c.last_error)
msg = c.last_error_message or ""
check("크레딧 소진: '기다려도 안 풀린다' + 충전 + claude_code 로 바꾸기를 안내",
      "크레딧" in msg and "기다려도" in msg and "claude_code" in msg, msg)
c, out = turn(TPM)
check("분당 한도: last_error=rate_limit, 사람 말 사유는 비워 둔다(app 의 기존 문구를 쓴다)",
      c.last_error == "rate_limit" and c.last_error_message is None, (c.last_error, c.last_error_message))
c, out = turn(RuntimeError("boom"))
check("그 밖의 오류: error", c.last_error == "error" and c.last_error_message is None)

app = app_source()
i = app.index('getattr(self.llm_client, "last_error_message", None)')
j = app.index('getattr(self.llm_client, "last_error", None) == "rate_limit"')
check("app 은 클라이언트의 사유를 rate_limit 문구보다 먼저 쓴다", i < j)

print()
print("결과:", "전부 통과" if ok else "*** 실패 있음 ***")
sys.exit(0 if ok else 1)
