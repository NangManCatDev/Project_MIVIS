"""
Claude Code(구독 로그인) LLM 클라이언트 — provider "claude_code".

Claude Agent SDK 로 Claude Code 를 대화 엔진으로 쓴다. VSCode 확장과 같은 엔진이고,
요금은 API 가 아니라 **사용자 본인의 Claude 구독 한도**에서 나간다.

왜 OpenAI 경로처럼 매 턴 history 를 보내지 않는가
    SDK 세션은 대화 기록을 **스스로 쥐고** 캐시·자동 요약까지 한다(VSCode 확장 방식).
    매 턴 새 프로세스로 history 를 다시 보내면 기동 1초가 붙고 캐시도 안 먹어 구독 한도를
    3~4배 쓴다(PoC 실측). 그래서 history 리스트 하나에 SDK 세션 하나를 묶는다.
    `sess["history"]` 는 사본으로 계속 채운다 — 후속발화 분석·DB 기록이 그걸 읽는다.

OpenAI 경로와 달라지는 점 (호출부 계약은 그대로다)
    · system_suffix(BDI 블록 등)는 세션 system 이 고정이라 **사용자 메시지 앞 <context>** 로 싣는다.
    · 세션 밖에서 history 에 끼워 넣은 말(능동발화)도 다음 턴 <context> 로 이월한다.
    · 세션이 새로 열릴 때 history 에 이미 대화가 있으면(복원·탭 전환) 그것을 <context> 로 재시드.
    · 토큰 예산 트림(ORC-405)은 SDK 자동 요약이 대신한다. temperature·max_tokens 는 없다.

⚠ 구독 전용이다. API 키로 과금되는 일이 **절대** 없어야 한다.
    SDK 는 부모 환경변수를 물려준다 — PC 에 ANTHROPIC_API_KEY 가 있으면 조용히 API 로
    과금된다(실측: apiKeySource=ANTHROPIC_API_KEY). 그래서 ① 하위 프로세스엔 키를 빈 값으로
    넘기고 ② 연결 직후 구독 로그인인지 확인해 아니면 질문을 보내기 전에 끊는다.
    MIVIS 는 토큰을 읽지도 저장하지도 않는다 — 로그인은 Claude Code 자체 흐름의 몫이다.

⚠ 도구는 MIVIS 가 등록한 것만 존재해야 한다(agent_tools 화이트리스트 원칙).
    `tools=[]` 로 내장 Bash·Write 를 없애고, `strict_mcp_config=True` 로 계정에 연결된
    claude.ai 커넥터를 막는다. 후자가 없으면 setting_sources=[] 여도 Drive 의
    trash/share 같은 쓰기 도구가 따라 붙는다(PoC 1차 실행에서 캐릭터가 실제로 제안했다).
"""
import asyncio
import atexit
import collections
import concurrent.futures
import contextlib
import functools
import json
import logging
import os
import queue
import threading
import time
import warnings
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from .llm_client import LLMClient, ToolImage, _history_budget, _recent_within_budget

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "claude-opus-5-5"
DEFAULT_AUX_MODEL = "claude-haiku-5-5"
# Claude Code 가 받는 모델 별칭. 이 밖의 이름(예: 설정에 남은 'gpt-4o')은 기본값으로 바꾼다.
_ALIASES = {"opus", "sonnet", "haiku", "fable", "default"}

# 음성 대화는 첫 마디가 늦으면 안 된다. low 에서 TTFT 1.0~1.6초(PoC 실측).
_EFFORT = "low"
# 살려 둘 세션(=claude.exe 프로세스) 수. 1개 ≈190MB(P0 실측). 넘치면 오래된 것부터
# 끊고, 다시 필요하면 resume 한다(연결 0.84초, 기억·캐시 유지).
_MAX_LIVE = 3
# 끊긴 세션의 '이어 붙일 정보'를 들고 있는 상한. 리셋마다 history 리스트가 새로 생기므로
# 상한이 없으면 옛 리스트를 영원히 붙잡는다.
_MAX_DORMANT = 20
# 대화 한 턴의 도구 왕복 상한. 웹 작업(찾아 들어가 누르고 입력해 정리)은 한 턴에 수십 단계가 든다 —
# snapshot·click·snapshot·type… 8 이면 검색창에 입력하다 끝난다.
_CHAT_MAX_TURNS = 40
_TURN_TIMEOUT = 300               # 이벤트가 이만큼 끊기면 멈춘 것으로 본다(초)
_TOOL_TIMEOUT_MS = 600_000        # 도구 한 번 상한. 승인 대기(app.APPROVAL_TIMEOUT 120초)보다 길어야 한다

_CONTEXT_RULE = (
    "\n\n[앱 규칙] 사용자 메시지 앞의 <context>…</context> 는 앱이 이번 턴에 붙인 배경 정보와 "
    "지시다. 사용자가 쓴 말이 아니므로 그 존재를 언급하지 말고, 담긴 지시는 따르라.")


def _session_cwd() -> Path:
    """세션 전용 빈 작업 폴더. 프로젝트 CLAUDE.md·메모리가 섞이지 않게 저장소 밖에 둔다.
    세션 기록(jsonl)은 ~/.claude/projects/<이 경로>/ 에 쌓인다."""
    base = os.getenv("LOCALAPPDATA") or str(Path.home())
    p = Path(base) / "MIVIS" / "claude_code"
    p.mkdir(parents=True, exist_ok=True)
    return p


class ClaudeAuthError(RuntimeError):
    """구독 로그인이 아니다(로그인 안 됨, 또는 API 키로 잡힘)."""


class _Loop:
    """SDK 는 async, 앱은 스레드다. 이벤트 루프 하나를 전용 스레드에서 돌린다."""

    def __init__(self):
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, name="claude-code-loop",
                         daemon=True).start()

    def submit(self, coro) -> concurrent.futures.Future:
        return asyncio.run_coroutine_threadsafe(coro, self.loop)


def _counted(fn):
    """진행 중인 호출로 센다 — retire() 가 이게 끝나길 기다린 뒤 닫는다."""
    @functools.wraps(fn)
    def wrapper(self, *a, **kw):
        with self._call():
            return fn(self, *a, **kw)
    return wrapper


class _Session:
    """history 리스트 하나에 묶인 SDK 세션. 리스트는 **동일성(is)** 으로 찾는다 —
    리셋·탭 전환은 리스트를 새로 만들므로 자연히 새 세션이 된다."""

    def __init__(self, hist: Optional[list]):
        self.hist = hist
        self.client = None                # ClaudeSDKClient — 끊겨 있으면 None
        self.session_id: Optional[str] = None
        self.sig = None                   # (system prompt, 도구 정의) 서명 — 바뀌면 재연결
        self.model: Optional[str] = None
        self.enabled: Dict[str, bool] = {}
        self.last_seen = None             # 세션이 이미 본 마지막 history 항목(동일성)
        self.turns = 0
        self.turn_q: Optional[queue.Queue] = None
        self.lock = threading.Lock()
        self.used_at = time.monotonic()
        self.subscription = ""            # 연결 때 확인한 구독 종류(pro/max …) — 식별 정보는 담지 않는다


class ClaudeCodeLLMClient(LLMClient):
    """Claude Code(구독) 클라이언트. 호출부 계약은 OpenAILLMClient 와 같다."""

    def __init__(self, api_key: Optional[str] = None, model: str = DEFAULT_MODEL,
                 aux_model: Optional[str] = None):
        super().__init__(api_key=None, model=model, aux_model=aux_model)
        self._sdk = None
        self._loop: Optional[_Loop] = None
        self._cwd: Optional[Path] = None
        self._sessions: List[_Session] = []
        self._pool_lock = threading.Lock()
        self._stderr = collections.deque(maxlen=40)
        # 진행 중인 호출 수 — 바꿔 끼워진 클라이언트는 이게 0 이 된 뒤에 닫는다(retire).
        self._inflight = 0
        self._inflight_cv = threading.Condition()

    # ── 기동 ────────────────────────────────────────────────────────────────
    def initialize(self) -> bool:
        try:
            import claude_agent_sdk as sdk
        except ImportError:
            logger.error("claude-agent-sdk 가 설치되지 않았습니다. pip install claude-agent-sdk")
            return False
        # allowed_tools 로 자동 승인한 도구엔 can_use_tool 이 안 불린다는 안내 경고.
        # 의도한 구성이다(콜백은 '모르는 도구 거부' 안전망 전용).
        warnings.filterwarnings("ignore", category=sdk.CanUseToolShadowedWarning)
        self._sdk = sdk
        self._loop = _Loop()
        self._cwd = _session_cwd()
        atexit.register(self.close)
        logger.info("Claude Code 클라이언트 준비 (model=%s, aux=%s) — 로그인 확인은 첫 연결 때",
                    self.model, self.aux_model)
        return True

    def close(self):
        """살아 있는 세션을 모두 끊는다(claude.exe 정리)."""
        if not self._loop:
            return
        with self._pool_lock:
            live = [s for s in self._sessions if s.client is not None]
        for s in live:
            self._disconnect(s)

    def retire(self, timeout: float = 600):
        """설정 저장으로 바꿔 끼워진 클라이언트를 정리한다(app 이 뒤 스레드에서 부른다).

        예전엔 그 자리에서 close() 해 흐르던 답변(통화 중 답변 포함)이 잘렸고, 이벤트 루프
        스레드는 멈추지 않은 채 atexit 이 옛 인스턴스를 붙잡아 저장할 때마다 하나씩 쌓였다.
        진행 중인 호출이 끝나길 기다린 뒤 세션을 끊고, 루프를 멈추고, atexit 에서 뺀다.
        """
        with self._inflight_cv:
            self._inflight_cv.wait_for(lambda: self._inflight == 0, timeout=timeout)
        self.close()
        try:
            atexit.unregister(self.close)
        except Exception:
            pass
        if self._loop:
            self._loop.loop.call_soon_threadsafe(self._loop.loop.stop)

    @contextlib.contextmanager
    def _call(self):
        with self._inflight_cv:
            self._inflight += 1
        try:
            yield
        finally:
            with self._inflight_cv:
                self._inflight -= 1
                self._inflight_cv.notify_all()

    # ── 공개 API ────────────────────────────────────────────────────────────
    @_counted
    def chat_stream(self, message: str, on_chunk: Optional[Callable[[str], None]] = None,
                    system_suffix: Optional[str] = None,
                    history: Optional[list] = None,
                    tool_groups: Optional[Sequence[str]] = None,
                    tool_exclude: Optional[Sequence[str]] = None,
                    on_tool_call: Optional[Callable[..., None]] = None,
                    on_tool_start: Optional[Callable[[str, dict], None]] = None,
                    background: bool = False,
                    system_override: Optional[str] = None,
                    reserve_tokens: int = 0,
                    max_rounds: Optional[int] = None,
                    max_output_tokens: Optional[int] = None,
                    model: Optional[str] = None) -> Optional[str]:
        """인자 의미는 OpenAI 쪽과 같다. max_output_tokens 는 SDK 에 해당 설정이 없어 무시한다.

        system_override 가 있으면(백그라운드 Agent) 그 호출만을 위한 세션을 열고 닫는다 —
        캐릭터 세션에 작업 지시를 섞으면 Agent 가 일을 하는 대신 캐릭터로서 잡담한다.
        """
        hist = history if history is not None else self.conversation_history
        allowed = self._allowed_names(tool_groups, tool_exclude)
        self.last_error = self.last_error_message = None
        ephemeral = system_override is not None
        sess = None
        try:
            if ephemeral:
                sess = _Session(None)
                self._connect(sess, system_override, model or self.model,
                              max_turns=int(max_rounds or 6) + 1, partial=on_chunk is not None)
                lock = sess.lock
            else:
                sess = self._session_for(hist)
                lock = sess.lock
            with lock:
                try:
                    if not ephemeral:
                        self._ensure_ready(sess, model or self.model)
                    ctx = [] if ephemeral else self._carry_over(sess, hist, reserve_tokens)
                    if system_suffix and not ephemeral:
                        ctx.insert(0, system_suffix.strip())
                    self._remember_into(hist, "user", message)
                    self._apply_tool_scope(sess, tool_groups, tool_exclude)
                    prompt = self._with_context(message, ctx)
                    final = self._run_turn(sess, prompt, on_chunk=on_chunk, allowed=allowed,
                                           background=background, on_tool_start=on_tool_start,
                                           on_tool_call=on_tool_call)
                except Exception:
                    # 턴이 중간에 깨진 세션은 상태를 믿을 수 없다. 끊어 두면 다음 턴이
                    # resume 으로 깨끗하게 다시 붙는다(기억은 세션 파일에 남아 있다).
                    if not ephemeral:
                        self._disconnect(sess)
                    raise
                self._remember_into(hist, "assistant", final)
                if not ephemeral:
                    sess.last_seen = hist[-1] if hist else None
                    sess.turns += 1
            logger.info("Claude Code 응답 완료: %s...", final[:50])
            return final
        except Exception as e:
            self._record_failure(e)
            return None
        finally:
            if ephemeral and sess is not None:
                self._disconnect(sess)

    def chat(self, message: str) -> Optional[str]:
        """비스트리밍·도구 없는 1회성 대화(followup_analyzer 가 system_prompt 를 잠시 바꿔 부른다).
        캐릭터 세션을 건드리지 않으려고 별도 세션으로 처리한다."""
        self._remember("user", message)
        text = self.complete(self.system_prompt, message)
        if text:
            self._remember("assistant", text)
        return text or None

    def complete(self, system_prompt: str, user_content: str,
                 max_tokens: int = 300, temperature: float = 0.8,
                 model: Optional[str] = None) -> str:
        """대화 기록·도구 없는 1회성 호출. max_tokens·temperature 는 SDK 에 없어 무시한다."""
        return self.complete_stream(system_prompt, user_content, on_chunk=None,
                                    max_tokens=max_tokens, temperature=temperature, model=model)

    @_counted
    def complete_stream(self, system_prompt: str, user_content: str,
                        on_chunk=None, max_tokens: int = 300, temperature: float = 0.8,
                        model: Optional[str] = None) -> str:
        sess = _Session(None)
        try:
            self._connect(sess, system_prompt, model or self.model, max_turns=1,
                          partial=on_chunk is not None, with_tools=False)
            return self._run_turn(sess, user_content, on_chunk=on_chunk).strip()
        except Exception as e:
            self._record_failure(e, where="complete")
            return ""
        finally:
            self._disconnect(sess)

    @_counted
    def account_status(self) -> Dict[str, Any]:
        """구독 로그인을 **대화 없이** 확인한다(시작 점검). 도구 없는 세션을 열어 계정 정보만 보고
        닫는다 — 모델을 부르지 않으니 사용량을 쓰지 않는다. 이메일 같은 식별 정보는 돌려주지 않는다."""
        if not self._sdk:
            return {"ok": False, "error": "Claude Code 클라이언트가 초기화되지 않았습니다"}
        sess = _Session(None)
        try:
            self._connect(sess, "", self.model, max_turns=1, partial=False, with_tools=False)
            return {"ok": True, "subscription": sess.subscription}
        except ClaudeAuthError as e:
            return {"ok": False, "auth": True, "error": str(e)}
        except Exception as e:
            tail = " / ".join(list(self._stderr)[-2:])
            return {"ok": False, "error": (str(e) or type(e).__name__) + ((" — " + tail) if tail else "")}
        finally:
            self._disconnect(sess)

    def reset_conversation(self):
        """전역 history 를 비운다 — 거기 묶인 세션도 버린다(새 리스트 = 새 세션)."""
        old = self.conversation_history
        super().reset_conversation()
        with self._pool_lock:
            doomed = [s for s in self._sessions if s.hist is old]
            self._sessions = [s for s in self._sessions if s.hist is not old]
        for s in doomed:
            self._disconnect(s)

    # ── 세션 풀 ────────────────────────────────────────────────────────────
    def _session_for(self, hist: list) -> _Session:
        with self._pool_lock:
            for s in self._sessions:
                if s.hist is hist:
                    s.used_at = time.monotonic()
                    return s
            s = _Session(hist)
            self._sessions.append(s)
            return s

    def _evict(self, keep: _Session):
        """살아 있는 세션이 _MAX_LIVE 를 넘으면 오래 안 쓴 것부터 끊는다(턴 진행 중인 건 제외).
        끊긴 세션은 session_id 를 들고 있다가 다시 쓰이면 resume 한다."""
        with self._pool_lock:
            live = sorted((s for s in self._sessions if s.client is not None and s is not keep),
                          key=lambda s: s.used_at)
            victims = []
            while len(live) + 1 > _MAX_LIVE and live:
                s = live.pop(0)
                if s.lock.acquire(blocking=False):
                    victims.append(s)
            dormant = [s for s in self._sessions if s.client is None and s is not keep]
            for s in sorted(dormant, key=lambda s: s.used_at)[:max(0, len(dormant) - _MAX_DORMANT)]:
                self._sessions.remove(s)
        for s in victims:
            try:
                self._disconnect(s)
            finally:
                s.lock.release()

    def _signature(self):
        defs = [(d["name"], self.function_meta.get(d["name"], {}).get("group", "core"),
                 d.get("description", ""), json.dumps(d.get("parameters") or {}, sort_keys=True))
                for d in self.function_definitions]
        return (self._session_system(), tuple(sorted(defs)))

    def _ensure_ready(self, sess: _Session, model: str):
        """연결돼 있고 최신 프롬프트·도구로 떠 있게 한다. 바뀌었으면 resume 으로 다시 띄운다
        (설정 저장이 도구를 재등록하거나 캐릭터가 바뀐 경우)."""
        sig = self._signature()
        if sess.client is not None and sess.sig != sig:
            logger.info("Claude Code 세션 재구성(프롬프트·도구 변경) — resume 으로 기억 유지")
            self._disconnect(sess)
        if sess.client is None:
            self._evict(keep=sess)
            self._connect(sess, self._session_system(), model, max_turns=_CHAT_MAX_TURNS,
                          partial=True, resume=sess.session_id)
            sess.sig = sig
        elif sess.model != model:
            self._wait(self._loop.submit(sess.client.set_model(model)))
            sess.model = model
        sess.used_at = time.monotonic()

    def _session_system(self) -> str:
        """세션 system = 캐릭터 프롬프트 + 고정 few-shot + <context> 규칙.
        few-shot 은 messages 로 끼울 수 없어(세션이 기록을 쥔다) 말투 예시로 system 에 싣는다."""
        parts = [self.system_prompt or ""]
        shots = []
        for m in self.few_shot:
            who = "사용자" if m.get("role") == "user" else "나"
            shots.append("%s: %s" % (who, m.get("content", "")))
        if shots:
            parts.append("\n\n[말투 예시 — 이 말투를 그대로 유지]\n" + "\n".join(shots))
        parts.append(_CONTEXT_RULE)
        return "".join(parts)

    # ── 연결 ────────────────────────────────────────────────────────────────
    def _connect(self, sess: _Session, system: str, model: str, *, max_turns: int,
                 partial: bool, resume: Optional[str] = None, with_tools: bool = True):
        if not self._sdk:
            raise RuntimeError("Claude Code 클라이언트가 초기화되지 않았습니다")
        sdk = self._sdk
        servers, allowed, groups = ({}, [], {})
        if with_tools:
            servers, allowed, groups = self._build_servers(sess)

        async def _deny_unknown(name, _input, _ctx):
            # MIVIS 도구는 전부 allowed_tools 로 자동 승인된다. 여기 오는 건 정체불명뿐이다.
            logger.warning("Claude Code: 등록되지 않은 도구 요청 거부 — %s", name)
            return sdk.PermissionResultDeny(message="이 도구는 사용할 수 없습니다.")

        opts = sdk.ClaudeAgentOptions(
            system_prompt=system,
            tools=[],                              # 내장 Bash·Write·Edit 등 전부 제거
            mcp_servers=servers,
            strict_mcp_config=True,                # 계정의 claude.ai 커넥터 차단
            allowed_tools=allowed,
            can_use_tool=_deny_unknown,
            setting_sources=[],                    # ~/.claude 설정·CLAUDE.md·플러그인 안 읽음
            model=model,
            effort=_EFFORT,
            max_turns=max_turns,
            include_partial_messages=partial,
            cwd=str(self._cwd),
            # 상속된 API 키를 끊는다 — 남아 있으면 구독이 아니라 API 로 과금된다.
            # MCP_TOOL_TIMEOUT: 도구 한 번의 벽시계 상한. 쓰기 도구는 사람 승인(최대 120초)을
            # 기다리는 동안 반환하지 않으므로, 상한이 그보다 짧으면 사람이 눌러도 이미 끊겨 있다.
            env={"ANTHROPIC_API_KEY": "", "ANTHROPIC_AUTH_TOKEN": "",
                 "MCP_TOOL_TIMEOUT": str(_TOOL_TIMEOUT_MS)},
            resume=resume,
            stderr=self._stderr.append,
        )

        async def _go():
            client = sdk.ClaudeSDKClient(options=opts)
            await client.connect()
            try:
                info = await client.get_server_info() or {}
                acct = info.get("account") or {}
                if acct.get("apiKeySource"):
                    raise ClaudeAuthError("API 키(%s)로 잡혀 있어 구독으로 쓸 수 없습니다"
                                          % acct.get("apiKeySource"))
                if not acct.get("subscriptionType"):
                    raise ClaudeAuthError("Claude 구독 로그인이 확인되지 않습니다")
                sess.subscription = str(acct.get("subscriptionType") or "")
            except BaseException:
                await client.disconnect()
                raise
            return client

        t0 = time.monotonic()
        sess.client = self._wait(self._loop.submit(_go()))
        sess.model = model
        sess.enabled = dict(groups)
        logger.info("Claude Code 세션 연결 %.2fs (%s, 도구 %d개)",
                    time.monotonic() - t0, "resume" if resume else "new", len(allowed))

    def _disconnect(self, sess: _Session):
        client, sess.client = sess.client, None
        if client is None or not self._loop:
            return
        try:
            self._wait(self._loop.submit(client.disconnect()), timeout=10)
        except Exception as e:
            logger.debug("Claude Code 세션 종료 중 오류(무시): %s", e)

    @staticmethod
    def _wait(fut: concurrent.futures.Future, timeout: float = 60):
        return fut.result(timeout=timeout)

    # ── 도구 ────────────────────────────────────────────────────────────────
    def _build_servers(self, sess: _Session):
        """등록된 함수를 그룹별 SDK MCP 서버로 감싼다. 그룹마다 서버를 따로 두는 이유는
        턴마다 노출 범위를 toggle_mcp_server 로 바꾸기 위해서다(ORC-202, P0 확인)."""
        sdk = self._sdk
        by_group: Dict[str, list] = {}
        for d in self.function_definitions:
            g = self.function_meta.get(d["name"], {}).get("group", "core")
            by_group.setdefault(g, []).append(self._wrap_tool(sess, d))
        servers, allowed, groups = {}, [], {}
        for g, tools in by_group.items():
            srv = "mivis_" + g
            servers[srv] = sdk.create_sdk_mcp_server(srv, tools=tools)
            allowed += ["mcp__%s__%s" % (srv, t.name) for t in tools]
            groups[g] = True
        return servers, allowed, groups

    def _wrap_tool(self, sess: _Session, d: Dict[str, Any]):
        """SDK 쪽 핸들러는 실행 요청을 **턴 큐에 넣기만** 한다. 실제 실행은 chat_stream 을 부른
        스레드가 한다 — 그래야 on_tool_* 콜백과 _execute_function 이 OpenAI 경로와 같은
        스레드에서 돌고, allowed/background 검사가 그대로 적용된다."""
        name = d["name"]
        schema = d.get("parameters") or {"type": "object", "properties": {}}

        async def handler(args):
            q = sess.turn_q
            if q is None:
                text = "지금은 도구를 실행할 수 없습니다."
            else:
                cf = concurrent.futures.Future()
                q.put(("tool", name, dict(args or {}), cf))
                text = await asyncio.wrap_future(cf)
            content = [{"type": "text", "text": str(text)}]
            # 화면 이미지(browser_screenshot) — Claude 는 이미지 블록으로 **직접 본다**.
            if isinstance(text, ToolImage) and getattr(text, "image_b64", ""):
                content.insert(0, {"type": "image", "data": text.image_b64, "mimeType": text.mime})
            return {"content": content}

        return self._sdk.tool(name, d.get("description", ""), schema)(handler)

    def _apply_tool_scope(self, sess: _Session, tool_groups, tool_exclude):
        """이번 턴에 노출할 그룹만 켠다. 실행은 어차피 _execute_function 의 allowed 검사가
        막지만, 노출되지 않은 도구는 모델이 시도조차 하지 않게 한다."""
        if not sess.enabled:
            return
        allow = None if tool_groups is None else set(tool_groups)
        deny = set(tool_exclude or ())
        for g, on in list(sess.enabled.items()):
            want = (allow is None or g in allow) and g not in deny
            if want != on:
                self._wait(self._loop.submit(sess.client.toggle_mcp_server("mivis_" + g, want)))
                sess.enabled[g] = want

    # ── 턴 실행 ─────────────────────────────────────────────────────────────
    def _run_turn(self, sess: _Session, prompt: str, *, on_chunk=None,
                  allowed=None, background: bool = False,
                  on_tool_start=None, on_tool_call=None) -> str:
        q: queue.Queue = queue.Queue()
        sess.turn_q = q
        fut = self._loop.submit(self._turn(sess, prompt, q))
        try:
            while True:
                try:
                    item = q.get(timeout=_TURN_TIMEOUT)
                except queue.Empty:
                    self._loop.submit(sess.client.interrupt())
                    raise TimeoutError("Claude Code 응답이 %d초 동안 멈췄습니다" % _TURN_TIMEOUT)
                kind = item[0]
                if kind == "delta":
                    if on_chunk:
                        on_chunk(item[1])
                elif kind == "tool":
                    _, name, args, cf = item
                    cf.set_result(self._run_tool(name, args, allowed, background,
                                                 on_tool_start, on_tool_call))
                elif kind == "done":
                    return item[1]
                elif kind == "error":
                    raise item[1]
        finally:
            sess.turn_q = None
            try:
                fut.result(timeout=5)
            except Exception:
                pass

    def _run_tool(self, name, args, allowed, background, on_tool_start, on_tool_call) -> str:
        if on_tool_start:
            try:
                on_tool_start(name, args)
            except Exception as e:
                logger.debug("on_tool_start 훅 오류(무시): %s", e)
        t0 = time.monotonic()
        st: Dict[str, Any] = {}
        result = self._execute_function(name, args, allowed=allowed,
                                        background=background, status=st)
        if on_tool_call:
            try:
                on_tool_call(name, args, result, int((time.monotonic() - t0) * 1000),
                             st.get("ok", True))
            except Exception as e:
                logger.debug("on_tool_call 훅 오류(무시): %s", e)
        return result

    async def _turn(self, sess: _Session, prompt: str, q: queue.Queue):
        sdk = self._sdk
        try:
            await sess.client.query(prompt)
            parts: List[str] = []      # 마지막 도구 호출 이후의 텍스트 = 최종 답
            result = None
            rejected = None
            # 도중에 예외로 빠져나가지 않는다 — 응답을 덜 읽고 나가면 남은 메시지가
            # 다음 턴의 응답으로 읽힌다. 끝(ResultMessage)까지 받고 나서 판정한다.
            async for msg in sess.client.receive_response():
                if isinstance(msg, sdk.StreamEvent):
                    ev = msg.event or {}
                    if (ev.get("type") == "content_block_delta"
                            and (ev.get("delta") or {}).get("type") == "text_delta"):
                        q.put(("delta", ev["delta"].get("text", "")))
                elif isinstance(msg, sdk.AssistantMessage):
                    for b in msg.content:
                        if isinstance(b, sdk.ToolUseBlock):
                            parts = []
                        elif isinstance(b, sdk.TextBlock):
                            parts.append(b.text)
                elif isinstance(msg, sdk.RateLimitEvent):
                    info = msg.rate_limit_info
                    if getattr(info, "status", None) == "rejected":
                        rejected = info
                elif isinstance(msg, sdk.ResultMessage):
                    result = msg
            if rejected is not None and not parts:
                raise _RateLimited(rejected)
            if result is not None:
                sess.session_id = result.session_id
                if result.is_error and not parts:
                    if result.api_error_status == 429:
                        raise _RateLimited(None)
                    raise RuntimeError("Claude Code 오류(%s): %s" % (
                        result.subtype, "; ".join(map(str, result.errors or [])) or result.result))
            q.put(("done", "".join(parts) or (result.result if result and result.result else "")))
        except BaseException as e:
            q.put(("error", e))

    # ── <context> ─────────────────────────────────────────────────────────
    def _carry_over(self, sess: _Session, hist: list, reserve_tokens: int) -> List[str]:
        """세션이 아직 모르는 대화를 <context> 로 넘긴다(이번 user 메시지를 넣기 **전**에 부른다).

        · 새 세션인데 history 에 이미 대화가 있다 → 복원·탭 전환. 최근 것을 예산 안에서 재시드.
        · 세션이 본 마지막 항목 뒤에 무언가 붙었다 → 세션 밖에서 끼운 말(능동발화).
        """
        if not hist:
            return []
        if sess.turns == 0 and sess.session_id is None:
            seed = _recent_within_budget(hist, _history_budget(reserve_tokens))
            return ["[이전 대화 — 앱이 복원한 기록]\n" + self._transcript(seed)] if seed else []
        idx = next((i for i in range(len(hist) - 1, -1, -1) if hist[i] is sess.last_seen), None)
        extra = hist[idx + 1:] if idx is not None else []
        if not extra:
            return []
        said = [m for m in extra if m.get("role") == "assistant"]
        if said and len(said) == len(extra):
            return ["[직전에 네가 먼저 건넨 말 — 사용자는 이걸 보고 답하는 중이다]\n"
                    + "\n".join(str(m.get("content", "")) for m in said)]
        return ["[세션 밖에서 오간 대화]\n" + self._transcript(extra)]

    @staticmethod
    def _transcript(msgs) -> str:
        return "\n".join("%s: %s" % ("사용자" if m.get("role") == "user" else "나",
                                     m.get("content", "")) for m in msgs)

    @staticmethod
    def _with_context(message: str, ctx: List[str]) -> str:
        ctx = [c for c in ctx if c]
        if not ctx:
            return message
        return "<context>\n%s\n</context>\n\n%s" % ("\n\n".join(ctx), message)

    # ── 실패 ────────────────────────────────────────────────────────────────
    def _record_failure(self, e: Exception, where: str = "chat_stream"):
        if isinstance(e, _RateLimited):
            self.last_error = "rate_limit"
            self.last_error_message = e.user_message()
        elif isinstance(e, ClaudeAuthError):
            self.last_error = "auth"
            self.last_error_message = ("%s. Claude Code 에 본인 구독 계정으로 로그인한 뒤 "
                                       "다시 시도해 주세요." % e)
        else:
            self.last_error = "error"
        tail = " | ".join(list(self._stderr)[-3:])
        logger.error("Claude Code %s 실패(%s): %s%s", where, self.last_error, e,
                     (" — stderr: " + tail) if tail else "")


class _RateLimited(RuntimeError):
    """구독 사용량 한도에 걸렸다."""

    def __init__(self, info):
        super().__init__("Claude 구독 사용량 한도")
        self.info = info

    def user_message(self) -> str:
        when = ""
        resets = getattr(self.info, "resets_at", None)
        if resets:
            try:
                when = " %s 이후 다시 쓸 수 있습니다." % time.strftime(
                    "%H:%M", time.localtime(int(resets)))
            except Exception:
                pass
        return "Claude 구독 사용량 한도에 걸려 이번 답을 만들지 못했습니다." + (
            when or " 잠시 뒤 다시 물어봐 주세요.")
