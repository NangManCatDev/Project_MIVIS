"""main/app_parts/service_check.py: 시작 점검(바깥 서비스)과 설정의 Claude 계정.

MivisApp 이 상속한다(app.py). 메서드 이름·동작은 app.py 에 있을 때와 같다."""
import json
import os
import time
from pathlib import Path

from ..core import state_paths


class ServiceCheckMixin:
    """시작 점검(바깥 서비스)과 설정의 Claude 계정."""

    SERVICE_CHECK_NOTICE = "service_check_notice.json"

    SERVICE_CHECK_DELAY = 3.0       # 기동 직후 숨 고르기(게이트웨이·스케줄러가 마저 선다)

    def _service_check(self, fresh: bool = True) -> dict:
        """설정 화면 '다시 점검'·AI 도구가 부른다. 비밀 값은 결과에 없다."""
        try:
            from ..features import service_check
            return dict(service_check.run_checks(self, use_cache=not fresh), ok=True)
        except Exception as e:
            self.logger.error("service_check 오류: %s", e, exc_info=True)
            return {"ok": False, "error": str(e), "items": []}

    def _startup_service_check(self):
        """기동 직후 한 번. **같은 문제는 한 번만** 알린다 — 일부러 비워 둔 OpenAI 크레딧 같은 것을
        켤 때마다 듣게 하면 결국 알림 자체를 안 읽게 된다. 문제가 바뀌거나 새로 생기면 다시 알린다."""
        if getattr(self, "_config_load_error", None) and self.gui:
            # 이것만은 매번 알린다 — 고칠 때까지 설정 저장이 막혀 있다(_write_config).
            try:
                self.gui.add_mivis_message(
                    "⚠ 설정 파일(config.json)을 읽지 못해 기본값으로 켰습니다. 원본은 그대로 두었고"
                    + (" 사본도 남겼습니다(%s)" % Path(self._config_load_backup).name if self._config_load_backup else "")
                    + ". 파일을 고칠 때까지 설정을 저장하지 않습니다.\n사유: %s" % self._config_load_error)
                fn = getattr(self.gui, "push_js", None)
                if fn:
                    fn("MivisNotify", "err", "설정 파일을 읽지 못했습니다", self._config_load_error)
            except Exception:
                pass
        try:
            vs = getattr(self, "voice_synthesis", None)
            ev = getattr(vs, "_ready_event", None)
            if ev is not None:
                ev.wait(90)              # TTS 서버가 아직 뜨는 중이면 '응답 없음' 으로 잘못 알린다
            time.sleep(self.SERVICE_CHECK_DELAY)
            from ..features import service_check
            res = service_check.run_checks(self, use_cache=False)
            sig = service_check.problem_signature(res)
            path = state_paths.state_dir() / self.SERVICE_CHECK_NOTICE
            last = ""
            try:
                last = json.loads(path.read_text(encoding="utf-8")).get("signature", "")
            except Exception:
                pass
            if sig != last:
                try:
                    tmp = path.with_suffix(".tmp")
                    tmp.write_text(json.dumps({"signature": sig, "at": res["at"]}, ensure_ascii=False),
                                   encoding="utf-8")
                    os.replace(tmp, path)
                except Exception as e:
                    self.logger.debug("점검 알림 기록 실패: %s", e)
                if res["problems"] and self.gui:
                    self.gui.add_mivis_message(
                        "🩺 시작 점검 — %d곳에 문제가 있습니다.\n%s\n(설정 → 상태 점검에서 다시 확인할 수 있어요. "
                        "같은 문제는 다시 알리지 않습니다.)" % (res["problems"], service_check.summary_text(res)))
        except Exception as e:
            self.logger.warning("시작 점검 실패: %s", e, exc_info=True)

    def _register_service_check_tool(self):
        if not self.llm_client:
            return
        from ..features import service_check

        def check_services() -> str:
            res = service_check.run_checks(self, use_cache=True)
            head = ("문제 없음 — 바깥 서비스가 모두 정상입니다." if not res["problems"]
                    else "문제 %d곳:" % res["problems"])
            return "%s (점검 %s)\n%s\n\n전체:\n%s" % (
                head, res["at"], service_check.summary_text(res, only_problems=True),
                service_check.summary_text(res, only_problems=False))

        self.llm_client.register_function(
            name="check_services",
            description=("MIVIS 가 기대는 바깥 서비스(대화 AI 구독·OpenAI·구글 캘린더·TTS 서버·음성 인식·날씨·"
                         "카카오 길찾기·폰 푸시·예약 작업)가 지금 되는지 점검한다. 사용자가 '뭐가 안 돼?', "
                         "'왜 일정이 안 떠?', '왜 소리가 안 나?' 처럼 묻거나 기능이 이상하다고 하면 먼저 부른다. "
                         "읽기만 한다(고치지 않는다) — 결과의 → 안내를 사용자에게 전한다."),
            parameters={"type": "object", "properties": {}, "required": []},
            func=check_services, group="core")

    def _claude_auth(self, action: str, arg: str = "") -> dict:
        """설정 → LLM → Claude 계정. 로그인 자체는 사람이 Anthropic 페이지에서 하고, MIVIS 는 주소를 열고
        코드를 넘길 뿐이다(claude_auth.py). 각자 자기 계정으로 — 구독 공유 금지(사용자 원칙)."""
        from ..llm import claude_auth
        try:
            flow = getattr(self, "_claude_login", None)
            if action == "status":
                return claude_auth.status()
            if action == "start":
                if flow is None:
                    flow = self._claude_login = claude_auth.LoginFlow()
                return flow.start()
            if action == "code":
                if flow is None:
                    return {"ok": False, "error": "진행 중인 로그인이 없습니다 — 로그인을 다시 눌러 주세요", "restart": True}
                r = flow.submit(arg)
                if r.get("ok"):
                    self._after_claude_account_change()
                return r
            if action == "cancel":
                return flow.cancel() if flow else {"ok": True, "cancelled": False}
            if action == "logout":
                r = claude_auth.logout()
                if r.get("ok"):
                    self._after_claude_account_change()
                return r
            return {"ok": False, "error": "모르는 동작: %s" % action}
        except Exception as e:
            self.logger.error("claude_auth(%s) 오류: %s", action, e, exc_info=True)
            return {"ok": False, "error": str(e)}

    def _after_claude_account_change(self):
        """계정이 바뀌었다 — 살아 있는 Claude 세션(claude.exe)은 옛 자격 증명으로 떠 있다. 끊어 두면 다음
        대화가 새 계정으로 연다. 상태 점검 캐시도 버린다(옛 '로그인 안 됨'을 1분간 보이지 않게)."""
        try:
            from ..llm.llm_claude_code import ClaudeCodeLLMClient
            llm = getattr(self, "llm_client", None)
            if isinstance(llm, ClaudeCodeLLMClient):
                llm.close()
        except Exception as e:
            self.logger.debug("Claude 세션 정리 실패(무시): %s", e)
        try:
            from ..features import service_check
            service_check._cache.update(at=0.0, result=None)
        except Exception:
            pass
