"""Google 계정 인증 — 캘린더·할 일 공용 (설계서 §5.4)

한 곳에서만 인증한다
--------------------
캘린더와 Tasks 가 각자 로그인하면 사용자가 동의 화면을 두 번 본다. 스코프를 합쳐 **한 번**
받고, 같은 자격증명을 둘이 나눠 쓴다.

설계서 §5.4 대조
----------------
    시스템 브라우저 + 임베디드 웹뷰 금지 : run_local_server(open_browser=True) 가
                                          webbrowser 로 기본 브라우저를 연다 ✔
    PKCE                                : google-auth-oauthlib 1.2+ 가 기본으로 건다
                                          (autogenerate_code_verifier=True) ✔ — 끄지 않는다
    loopback                            : run_local_server 가 127.0.0.1 임시 포트 ✔
    토큰 암호화                          : secure_store(DPAPI) ✔ — 평문 token.json 은 이전 후 삭제
    스코프                              : tasks + calendar.readonly

스코프를 늘리면 기존 토큰은 무효다
----------------------------------
`tasks` 를 추가하는 순간 예전 토큰(캘린더 전용)으로는 Tasks 를 못 부른다. 그래서 저장된
토큰의 스코프가 부족하면 **다시 동의를 받는다**. 이건 피할 수 없고, 조용히 실패하는 것보다
낫다.

인증은 블로킹이다
-----------------
run_local_server 는 사용자가 브라우저에서 동의를 끝낼 때까지 돌아오지 않는다. 그래서 이
모듈은 **절대 자동으로 인증을 시작하지 않는다.** 저장된 토큰이 있으면 조용히 쓰고, 없으면
없다고 답한다. 실제 로그인은 사용자가 명시적으로 요청할 때(start_auth) 별도 스레드에서 한다.
"""
from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any, Dict, Optional

from ..core import secure_store, state_paths

logger = logging.getLogger(__name__)

# 캘린더는 읽기만, 할 일은 완료 처리를 위해 쓰기까지 필요하다(FR-TSK-03).
SCOPES = [
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/tasks",
]

TOKEN_NAME = "google_token.bin"          # 상태 폴더(%APPDATA%/MIVIS) 안. DPAPI 암호화.
AUTH_TIMEOUT = 150                       # 동의 화면을 이만큼 기다린다(초)


def token_path() -> Path:
    return state_paths.state_dir() / TOKEN_NAME


class GoogleAuth:
    """자격증명 보관·갱신·발급. 스레드 안전."""

    def __init__(self, credentials_file: str = "credentials.json",
                 legacy_token_file: Optional[str] = None):
        self.credentials_file = credentials_file
        self.legacy_token_file = legacy_token_file
        self._lock = threading.Lock()
        self._creds = None
        self._authorizing = False
        self._last_error = ""

        # 옛 평문 token.json 이 있으면 암호화해 옮긴다(원본 삭제).
        if legacy_token_file:
            try:
                secure_store.migrate_plaintext(legacy_token_file, token_path())
            except Exception as e:
                logger.debug("토큰 이전 건너뜀: %s", e)

    # ── 클라이언트 사전 점검 ────────────────────────────────────────────────
    #
    # 죽은 클라이언트(콘솔에서 삭제됨)로 로그인을 시작하면 Google 은 동의 화면 대신
    # '401 deleted_client' 페이지를 띄우고 **리다이렉트를 하지 않는다.** 그러면 우리 loopback
    # 서버는 아무것도 못 받고 타임아웃까지 몇 분을 조용히 기다린다 — 사용자는 앱이 멈춘 줄 안다.
    #
    # 토큰 엔드포인트를 일부러 잘못된 refresh_token 으로 한 번 두드리면 그 자리에서 구분된다:
    #     살아 있음  → 400 invalid_grant   (토큰만 틀림 = 클라이언트는 정상)
    #     삭제됨     → 401 deleted_client / invalid_client
    # 브라우저를 열기 **전에** 이걸 확인해 즉시 사유를 알린다.

    def client_info(self) -> Dict[str, Any]:
        """credentials.json 요약(비밀은 담지 않는다). 화면이 '어느 클라이언트인지' 를 보여 준다."""
        try:
            import json
            d = json.loads(Path(self.credentials_file).read_text(encoding="utf-8"))
            c = d.get("installed") or d.get("web") or {}
            cid = str(c.get("client_id") or "")
            return {"project": c.get("project_id") or "", "client_id_tail": cid[-30:], "raw": c}
        except Exception:
            return {"project": "", "client_id_tail": "", "raw": {}}

    def check_client(self, timeout: int = 8) -> Dict[str, Any]:
        """클라이언트가 아직 살아 있는가. 네트워크가 없으면 판단을 보류한다(막지 않는다)."""
        c = self.client_info().get("raw") or {}
        if not c.get("client_id") or not c.get("client_secret"):
            return {"alive": False, "reason": "credentials.json 형식이 올바르지 않습니다"}
        try:
            import requests
            r = requests.post(
                c.get("token_uri") or "https://oauth2.googleapis.com/token",
                data={"grant_type": "refresh_token", "refresh_token": "x-preflight-invalid",
                      "client_id": c["client_id"], "client_secret": c["client_secret"]},
                timeout=timeout)
            err = ""
            try:
                err = (r.json() or {}).get("error", "")
            except Exception:
                pass
            if err in ("deleted_client", "invalid_client", "unauthorized_client"):
                return {"alive": False, "code": err, "reason": (
                    "이 OAuth 클라이언트는 Google 쪽에서 삭제되었거나 사용할 수 없습니다"
                    " — Google Cloud 콘솔에서 새 '데스크톱 앱' 클라이언트를 만들어 "
                    + str(state_paths.state_dir()) + " 의 credentials.json 을 교체하세요")}
            # invalid_grant = 토큰만 틀림 → 클라이언트는 정상
            return {"alive": True, "code": err}
        except Exception as e:
            logger.debug("클라이언트 사전 점검 건너뜀(네트워크?): %s", e)
            return {"alive": True, "code": "unchecked"}

    # ── 상태 ────────────────────────────────────────────────────────────────

    def status(self) -> Dict[str, Any]:
        """화면이 쓸 상태. 인증을 **시작하지 않는다**."""
        creds = self.credentials(interactive=False)
        return {
            "connected": bool(creds and creds.valid),
            "has_client": Path(self.credentials_file).exists(),
            "authorizing": self._authorizing,
            "scopes": SCOPES,
            "encrypted": secure_store.available(),
            "client_hint": str(state_paths.state_dir()),   # 없을 때 어디에 두면 되는지
            "client_id_tail": self.client_info().get("client_id_tail", ""),
            "project": self.client_info().get("project", ""),
            "error": self._last_error,
        }

    # ── 자격증명 ────────────────────────────────────────────────────────────

    def credentials(self, interactive: bool = False):
        """유효한 Credentials 또는 None.

        interactive=False 면 저장된 토큰만 쓴다(만료됐으면 refresh 까지). 없거나 스코프가
        부족하면 None — 여기서 브라우저를 열지 않는다(상주 앱이 멋대로 로그인 창을 띄우면 안 된다).
        """
        with self._lock:
            if self._creds and self._creds.valid and self._has_scopes(self._creds):
                return self._creds

            creds = self._load()
            if creds and not self._has_scopes(creds):
                logger.info("저장된 토큰의 스코프가 부족합니다 — 다시 동의가 필요합니다")
                creds = None

            if creds and creds.expired and creds.refresh_token:
                try:
                    from google.auth.transport.requests import Request
                    creds.refresh(Request())
                    self._save(creds)
                    self._last_error = ""
                    logger.info("Google 토큰 갱신 완료")
                except Exception as e:
                    logger.warning("토큰 갱신 실패 — 다시 로그인이 필요합니다: %s", e)
                    # 화면·시작 점검이 이유를 말할 수 있게 남긴다. 예전엔 로그만 남아 status() 의
                    # error 가 비어 있었다 — '연결 안 됨'만 보이고 왜인지(만료·취소)는 안 보였다.
                    code = "invalid_grant" if "invalid_grant" in str(e) else type(e).__name__
                    self._last_error = ("Google 로그인이 만료되었거나 취소되었습니다(%s) — 다시 연결해야 합니다"
                                        % code)
                    creds = None

            if (creds and creds.valid) or not interactive:
                self._creds = creds if (creds and creds.valid) else None
                return self._creds

        # 동의 화면(최대 AUTH_TIMEOUT 초)은 **잠금 밖에서** 돈다 — 예전엔 잠금을 쥔 채 돌아, 브라우저에서
        # 동의하는 동안 상태 표시·할 일·브리핑이 최대 150초 멈췄고 '인증 중'도 화면에 못 떴다(감사).
        creds = self._run_flow()
        with self._lock:
            self._creds = creds if (creds and creds.valid) else None
            return self._creds

    @staticmethod
    def _has_scopes(creds) -> bool:
        got = set(getattr(creds, "scopes", None) or [])
        return set(SCOPES).issubset(got)

    def _load(self):
        data = secure_store.read_json(token_path())
        if not data:
            return None
        try:
            from google.oauth2.credentials import Credentials
            # 저장된 scopes 를 그대로 읽는다 — SCOPES 를 넘기면 그것으로 덮여 _has_scopes 가 늘 True 라
            # '스코프 부족 → 다시 동의' 가 죽은 길이었다. scopes 가 없는 옛 토큰만 요청 목록으로 본다.
            return Credentials.from_authorized_user_info(data, None if data.get("scopes") else SCOPES)
        except Exception as e:
            logger.warning("저장된 토큰을 해석하지 못했습니다: %s", e)
            return None

    def _save(self, creds) -> None:
        try:
            import json
            secure_store.write_json(token_path(), json.loads(creds.to_json()))
        except Exception as e:
            logger.error("토큰 저장 실패: %s", e)

    def _run_flow(self):
        """동의 화면. **블로킹** 이므로 반드시 별도 스레드에서 부른다."""
        if not Path(self.credentials_file).exists():
            self._last_error = ("credentials.json 이 없습니다. Google Cloud 콘솔에서 받아 "
                                + str(state_paths.state_dir()) + " 에 두세요")
            return None
        try:
            from google_auth_oauthlib.flow import InstalledAppFlow
            flow = InstalledAppFlow.from_client_secrets_file(self.credentials_file, SCOPES)
            # open_browser=True → webbrowser 로 **시스템 기본 브라우저**. 임베디드 웹뷰 금지(§5.4).
            # port=0 → loopback 임시 포트. PKCE 는 라이브러리가 기본으로 건다.
            creds = flow.run_local_server(
                port=0, open_browser=True, timeout_seconds=AUTH_TIMEOUT,
                authorization_prompt_message="브라우저에서 Google 로그인을 완료해 주세요:\n{url}",
                success_message="MIVIS 연결이 끝났습니다. 이 창을 닫아도 됩니다.")
            self._save(creds)
            self._last_error = ""
            logger.info("Google 인증 완료 (스코프 %d개)", len(SCOPES))
            return creds
        except Exception as e:
            self._last_error = self._explain(str(e))
            logger.error("Google 인증 실패: %s", e)
            return None

    @staticmethod
    def _explain(msg: str) -> str:
        """실패 원인을 **다음에 할 일**로 바꿔 준다.

        Google 이 동의 화면 대신 오류 페이지를 띄우는 경우(테스터 미등록·앱 미게시 등)에는
        리다이렉트가 오지 않아 우리 쪽에는 '시간 초과' 로만 보인다. 그 상태에서 '시간 초과'
        라고만 쓰면 사용자는 무엇을 고쳐야 할지 모른다 — 실제로 가장 흔한 원인을 짚어 준다.
        """
        low = msg.lower()
        if "scope has changed" in low:
            return ("일부 권한만 허용되었습니다. 다시 연결하면서 캘린더·할 일 권한을 모두 체크해 주세요.")
        if "'nonetype' object has no attribute 'replace'" in low:
            # run_local_server 가 시간 초과되면 리다이렉트 주소가 None 이라 이 오류로 끝난다(라이브러리 사정).
            msg, low = "timed out", "timed out"
        if "access_denied" in low:
            return ("Google 이 접근을 거부했습니다(access_denied). OAuth 동의 화면이 '테스트' 상태면 "
                    "테스트 사용자에 본인 계정을 추가하거나, 앱을 '프로덕션' 으로 게시하세요.")
        if "timed out" in low or "timeout" in low:
            return ("브라우저에서 동의가 완료되지 않았습니다(시간 초과). 흔한 원인: "
                    "① 동의 화면이 '테스트' 상태인데 본인 계정이 테스트 사용자에 없음 "
                    "② Calendar·Tasks API 가 그 프로젝트에서 사용 설정되지 않음 "
                    "③ 창을 그냥 닫음.")
        return msg

    # ── 비동기 시작 ─────────────────────────────────────────────────────────

    def start_auth(self, on_done=None) -> Dict[str, Any]:
        """사용자가 '연결' 을 눌렀을 때. 즉시 반환하고 백그라운드에서 동의를 받는다."""
        if self._authorizing:
            return {"ok": True, "started": False, "reason": "이미 인증 중입니다"}
        if not Path(self.credentials_file).exists():
            return {"ok": False, "reason": "credentials.json 이 없습니다"}

        # 죽은 클라이언트면 브라우저를 열어 봐야 Google 이 오류 페이지만 띄우고
        # 우리는 타임아웃까지 몇 분을 기다린다. 먼저 확인하고 즉시 알린다.
        chk = self.check_client()
        if not chk.get("alive"):
            self._last_error = chk.get("reason", "OAuth 클라이언트를 쓸 수 없습니다")
            return {"ok": False, "reason": self._last_error, "code": chk.get("code", "")}

        self._authorizing = True
        self._last_error = ""

        def work():
            try:
                self.credentials(interactive=True)
            finally:
                self._authorizing = False
                if on_done:
                    try:
                        on_done(self.status())
                    except Exception:
                        pass

        threading.Thread(target=work, name="google-auth", daemon=True).start()
        return {"ok": True, "started": True}

    def sign_out(self) -> Dict[str, Any]:
        """저장된 토큰을 지운다. 구글 쪽 권한 취소까지는 하지 않는다(계정 설정에서 해야 한다)."""
        with self._lock:
            self._creds = None
        try:
            p = token_path()
            if p.exists():
                p.unlink()
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "reason": str(e)}
