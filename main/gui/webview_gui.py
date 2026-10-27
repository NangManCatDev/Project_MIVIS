"""
MIVIS WebView GUI - 카카오톡 스타일 대화형 인터페이스
pywebview 기반 HTML/CSS/JS 채팅 UI
"""
import json
import os
import queue
import subprocess
import threading
import uuid
import logging
import tkinter as tk
from pathlib import Path
from typing import Optional, Callable, Dict, Any

import webview

logger = logging.getLogger(__name__)

# 정적 파일 경로
STATIC_DIR = Path(__file__).resolve().parents[1] / "static"

# 하단 FILESYSTEM 패널(파일 탐색기 + 편집기) 제한값
_FS_MAX_EDIT_BYTES = 10 * 1024 * 1024  # 10MB 초과 파일은 편집기에서 열지 않음
_FS_MAX_ENTRIES    = 500               # 디렉터리당 표시 항목 상한

# 하단 CONSOLE(터미널) 설정
_TERM_TIMEOUT = 60                                  # 명령 1건 최대 실행 시간(초)
_TERM_SENTINEL = "<<<JVCWD>>>"                       # 실행 후 현재 디렉터리 회수용 마커
PROJECT_ROOT = Path(__file__).resolve().parents[2]   # 콘솔 시작 디렉터리(프로젝트 루트)

# SYSTEM 패널 하단 APPS 런처에서 띄울 외부 앱 — id → 후보 실행 경로(있는 첫 경로 실행).
# ▶ 앱 추가: 여기 한 줄 + static/js/core/apps.js 의 MIVIS_APPS 에 한 줄.
# (현재는 외부 앱 실행. Qt 이식 후엔 인앱 브라우저 탭 열기로 전환 예정)
_APPS = {
    "chrome": [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ],
    # VS Code — pywebview 엔 인앱 탭이 없어 외부 창으로 연다(apps.js openVscodeTab 의 폴백).
    # Electron 은 main.js 의 api:vscode_web 으로 탭 안에서 연다.
    "vscode": [
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Microsoft VS Code", "Code.exe"),
        r"C:\Program Files\Microsoft VS Code\Code.exe",
    ],
}


def _resolve_target_screen(idx):
    """주어진 인덱스 idx 에 해당하는 webview.Screen 을 반환.

    인덱스 범위 초과 / API 미지원 시 None 반환 (pywebview 가 primary 사용).
    """
    if idx is None:
        return None
    try:
        idx = int(idx)
    except (TypeError, ValueError):
        return None
    try:
        screens = list(webview.screens)
    except Exception as e:
        logger.debug(f"webview.screens 조회 실패: {e}")
        return None
    if not screens:
        return None
    if idx < 0 or idx >= len(screens):
        logger.warning(
            f"main_display={idx} 가 범위(0~{len(screens)-1})를 벗어남 — primary 폴백"
        )
        return screens[0]
    return screens[idx]


class JsApi:
    """JavaScript → Python 브리지 클래스"""

    def __init__(self, gui: 'MivisWebGUI'):
        self._gui = gui

    def on_ready(self):
        """JS 로드 완료 → 큐에 쌓인 JS 호출 플러시"""
        self._gui._on_webview_ready()

    def on_send_message(self, text: str, conversation_id: str = None):
        cb = self._gui.callbacks.get("send_chat_message")
        if cb:
            threading.Thread(target=cb, args=(text, conversation_id), daemon=True).start()

    def on_voice_toggle(self):
        cb = self._gui.callbacks.get("toggle_listening")
        if cb:
            threading.Thread(target=cb, daemon=True).start()

    def on_reset(self):
        cb = self._gui.callbacks.get("reset_conversation")
        if cb:
            threading.Thread(target=cb, daemon=True).start()

    def boot_retry(self, key: str = ""):
        """로딩 화면 '다시 시도' — 해당 단계만 재실행 (설계서 §6.2).

        실제로 재실행이 의미 있는 것은 언어 모델(llm) 뿐이다. 나머지 필수 단계는
        실패하면 프로세스를 다시 띄우는 수밖에 없어서 버튼 자체를 노출하지 않는다.
        """
        cb = self._gui.callbacks.get("boot_retry")
        if cb:
            threading.Thread(target=cb, args=(key,), daemon=True).start()

    def on_open_settings(self):
        cb = self._gui.callbacks.get("open_settings")
        if cb:
            self._gui.run_on_tk_thread(cb)

    # ─── 설정 HTML 탭 브리지 ──────────────────────────────────────────────────
    # 설정창(Tkinter)을 별도 OS 창 대신 메인 UI 의 HTML 탭으로 옮기기 위한 요청-응답 API.
    # JS(settings_tab.js)가 호출하며 pywebview 가 dict 를 Promise 로 전달한다.

    def settings_get_config(self) -> dict:
        """현재 config 전체를 반환(설정 탭이 폼을 채우는 데 사용).
        값을 그대로 돌려주되, 절대 로그에 찍지 않는다(api_key 등 민감값 포함)."""
        try:
            return {"ok": True, "config": self._gui.config}
        except Exception as e:
            logger.error("settings_get_config 오류: %s", e)
            return {"ok": False, "error": str(e)}

    def settings_list_prompts(self) -> dict:
        """system_prompt/*.txt 프롬프트 목록(설정 탭 콤보용)."""
        try:
            from ..llm.prompt_manager import PromptManager
            prompts = PromptManager().list_prompts() or []
            return {"ok": True, "prompts": [
                {"name": p.get("name"), "display_name": p.get("display_name", p.get("name"))}
                for p in prompts
            ]}
        except Exception as e:
            logger.error("settings_list_prompts 오류: %s", e)
            return {"ok": False, "error": str(e), "prompts": []}

    def settings_get_prompt(self, name: str) -> dict:
        """프롬프트 본문(미리보기용)."""
        try:
            from ..llm.prompt_manager import PromptManager
            return {"ok": True, "content": PromptManager().load_prompt(name) or ""}
        except Exception as e:
            logger.debug("settings_get_prompt 오류: %s", e)
            return {"ok": False, "error": str(e), "content": ""}

    def settings_list_characters(self) -> dict:
        """캐릭터 프리셋 목록(대분류 콤보용). 묶음(prompt/ttsModel/ttsSystemPrompt) 포함."""
        try:
            from ..features.character_manager import CharacterManager
            presets = CharacterManager().scan() or []
            return {"ok": True, "characters": [
                {
                    "name": c["name"],
                    "displayName": c.get("displayName", c["name"]),
                    "role": c.get("role", "OPERATOR"),
                    "prompt": c.get("prompt", ""),
                    "systemPrompt": c.get("systemPrompt", ""),
                    "ttsModel": c.get("ttsModel", ""),
                    "ttsSystemPrompt": c.get("ttsSystemPrompt", ""),
                }
                for c in presets
            ]}
        except Exception as e:
            logger.error("settings_list_characters 오류: %s", e)
            return {"ok": False, "error": str(e), "characters": []}

    def pick_folder(self, title: str = "AI 가 읽을 폴더 선택") -> dict:
        """OS 네이티브 폴더 선택창을 띄워 선택한 절대경로를 반환(설정창의 'AI 파일 접근'용).
        선택을 취소하면 path=''. 이 메서드는 폴더 '경로 문자열'만 돌려줄 뿐 파일을 읽지 않는다 —
        실제 읽기는 LLM 의 read_file 이 화이트리스트 검사(agent_tools._safe_resolve) 후에만 한다.

        Tk 다이얼로그는 GUI(Tk) 스레드에서만 안전하므로 run_on_tk_thread 로 보내고
        Event 로 결과를 동기 수신한다(webview/ws 백엔드 공통 — 둘 다 self._gui.root 가 Tk)."""
        from tkinter import filedialog
        result: Dict[str, Any] = {}
        done = threading.Event()

        def _ask():
            try:
                # parent 를 self._gui.root 로 줘 다이얼로그가 메인 창 위에 뜨고 모달이 되게 한다.
                path = filedialog.askdirectory(title=title, parent=self._gui.root) or ""
                result["path"] = path
            except Exception as e:
                result["error"] = str(e)
            finally:
                done.set()

        try:
            self._gui.run_on_tk_thread(_ask)
        except Exception as e:
            return {"ok": False, "error": f"폴더 선택창을 열 수 없습니다: {e}", "path": ""}
        # 사용자가 다이얼로그와 상호작용하는 동안 대기(상한 5분). 그 안에 안 고르면 취소로 본다.
        if not done.wait(timeout=300):
            return {"ok": False, "error": "폴더 선택 시간 초과", "path": ""}
        if result.get("error"):
            return {"ok": False, "error": result["error"], "path": ""}
        return {"ok": True, "path": result.get("path", "")}

    def user_avatar(self, action: str = "status", data_url: str = "") -> dict:
        """사용자 아바타 파일 관리. action = status | set | clear

        **파일 선택 다이얼로그는 여기 없다.** 렌더러의 <input type="file"> 이 고르고,
        캔버스로 256px 정사각 PNG 로 줄여 data URL 로 보내온다. 이유 셋:
          · pick_folder 식 Tk 다이얼로그는 최대 300초 블로킹인데 브리지 요청 타임아웃은
            15초다(preload.js). 사용자가 탐색기에서 헤매면 Promise 가 먼저 죽는다.
          · Electron 32+ 에서 File.path 가 제거돼 경로를 받아올 수 없다(현재 42).
          · 아바타는 28~34px 로 그려진다. 원본 사진을 그대로 두는 건 낭비고,
            줄여서 받으면 Pillow 의존도 크기 상한 걱정도 없어진다.

        저장 위치는 %APPDATA%/MIVIS/user/avatar.png — 팩 폴더 밖이라 전체 재빌드에 살아남고,
        레포 밖이라 개인 사진이 git status 에 뜨지 않는다.
        """
        import base64
        try:
            from ..core import state_paths
        except ImportError:
            import state_paths
        path = state_paths.user_avatar_path()

        def _status():
            try:
                if path.exists() and path.stat().st_size > 0:
                    return {"ok": True, "exists": True, "path": str(path),
                            "stamp": int(path.stat().st_mtime)}
            except Exception as e:
                return {"ok": False, "exists": False, "error": str(e)}
            return {"ok": True, "exists": False, "path": str(path), "stamp": 0}

        try:
            if action == "clear":
                if path.exists():
                    path.unlink()
                self._notify_user_profile()
                return {"ok": True, "exists": False, "path": str(path), "stamp": 0}

            if action == "set":
                head, _, b64 = (data_url or "").partition(",")
                if "base64" not in head or not b64:
                    return {"ok": False, "error": "이미지 형식을 알 수 없습니다"}
                blob = base64.b64decode(b64, validate=False)
                if len(blob) > 4 * 1024 * 1024:
                    return {"ok": False, "error": "이미지가 너무 큽니다"}
                path.parent.mkdir(parents=True, exist_ok=True)
                # 원자적 교체 — 쓰다 죽어도 옛 아바타가 남는다(preset 저장과 같은 방식).
                tmp = path.with_suffix(".tmp")
                tmp.write_bytes(blob)
                tmp.replace(path)
                self._notify_user_profile()
                return _status()

            return _status()
        except Exception as e:
            logger.warning("아바타 처리 실패(%s): %s", action, e)
            return {"ok": False, "error": str(e)}

    def _notify_user_profile(self) -> None:
        """아바타가 바뀌었으니 화면 전체를 갱신하라고 앱에 알린다.

        브리지 응답만으로 끝내지 않는 이유 — 아바타를 보는 곳이 설정 미리보기 하나가
        아니다(채팅 버블·프로필 카드). 배포는 이미 있는 푸시 경로가 맡는다.
        JsApi 는 앱을 직접 참조하지 않는다 — 콜백으로만 닿는다."""
        try:
            cb = self._gui.callbacks.get("push_user_profile")
            if cb:
                cb()
        except Exception as e:
            logger.debug("사용자 프로필 푸시 실패: %s", e)

    # ─── BDI 탭 브리지 ────────────────────────────────────────────────────────
    def bdi_get_state(self, conversation_id: str = None) -> dict:
        """BDI 탭 초기 로드용 — 해당(없으면 활성) 세션의 Belief/Desire/Intention + 실효 프롬프트.
        탭별 BDI: 프론트가 그 pane 의 cid 를 넘기면 그 세션 상태를 돌려준다(None=활성)."""
        try:
            cb = self._gui.callbacks.get("bdi_get_state")
            return {"ok": True, "state": cb(conversation_id) if cb else {}}
        except Exception as e:
            logger.error("bdi_get_state 오류: %s", e)
            return {"ok": False, "error": str(e), "state": {}}

    def bdi_get_last_trace(self, conversation_id: str = None) -> dict:
        """가장 최근 턴의 처리 흐름(흐름도 시각화용 단계 리스트). cid 별(None=활성)."""
        try:
            cb = self._gui.callbacks.get("bdi_get_last_trace")
            return {"ok": True, "trace": cb(conversation_id) if cb else {}}
        except Exception as e:
            logger.error("bdi_get_last_trace 오류: %s", e)
            return {"ok": False, "error": str(e), "trace": {}}

    def bdi_cancel_run(self, intention_id: str = "") -> dict:
        """진행 중인 백그라운드 작업 중단 (설계서 §13.2, ORC-512 (a)).

        id 를 비우면 전부. **신호만 보내고 즉시 반환한다** — 실제 정지는 Agent 가
        `should_stop()` 을 보는 다음 지점에서 일어난다(ORC-511).

        ⚠ 새 반환-메서드는 세 곳에 함께 넣어야 한다 —
        여기(JsApi) + `ws_gui._WS_RETURN` + `electron_poc/preload.js` 의
        `WS_RETURN_METHODS`. 하나라도 빠지면 렌더러에서 조용히 'not allowed' 가 된다.
        """
        try:
            cb = self._gui.callbacks.get("bdi_cancel_run")
            return cb(intention_id) if cb else {"ok": False, "error": "콜백 없음"}
        except Exception as e:
            logger.error("bdi_cancel_run 오류: %s", e)
            return {"ok": False, "error": str(e)}

    # ── Health 앱 (main/features/health_store.py) ─────────────────────────────────────
    # ⚠ 여기에만 넣으면 Electron 경로에서 안 보인다. ws_gui._WS_RETURN 과
    #   electron_poc/preload.js 의 WS_RETURN_METHODS 에도 같은 이름을 넣어야 한다.
    def _health_call(self, name: str, *args) -> dict:
        try:
            cb = self._gui.callbacks.get(name)
            return cb(*args) if cb else {"ok": False, "reason": "콜백 없음: %s" % name}
        except Exception as e:
            logger.error("%s 오류: %s", name, e)
            return {"ok": False, "reason": str(e)}

    def health_day(self, day: str = "") -> dict:
        return self._health_call("health_day", day)

    def health_add(self, entry: dict = None) -> dict:
        return self._health_call("health_add", entry)

    def health_update(self, entry_id: int = 0, fields: dict = None) -> dict:
        return self._health_call("health_update", entry_id, fields)

    def health_delete(self, entry_id: int = 0) -> dict:
        return self._health_call("health_delete", entry_id)

    def health_range(self, from_day: str = "", to_day: str = "") -> dict:
        return self._health_call("health_range", from_day, to_day)

    def health_estimate(self, kind: str = "meal", text: str = "", amount=None) -> dict:
        return self._health_call("health_estimate", kind, text, amount)

    def health_set_goals(self, fields: dict = None) -> dict:
        return self._health_call("health_set_goals", fields)

    # 삼성헬스·워치 가져오기. 셋 다 **즉시 반환**한다 — 실제 작업은 데몬 스레드가 하고
    # 진행률은 push(`healthImport`)로 흘린다. 그래서 LONG_METHODS 예외가 필요 없다.
    def health_import_start(self, path: str = "", opts: dict = None) -> dict:
        return self._health_call("health_import_start", path, opts)

    def health_import_status(self, job_id: str = "") -> dict:
        return self._health_call("health_import_status", job_id)

    def health_import_cancel(self, job_id: str = "") -> dict:
        return self._health_call("health_import_cancel", job_id)

    def health_watch(self, fields: dict = None) -> dict:
        return self._health_call("health_watch", fields)

    def briefing_now(self) -> dict:
        """설정 탭 '아침 브리핑 — 지금 들어 보기'. 모아서 말투를 입혀 바로 말한다(briefing.py)."""
        try:
            cb = self._gui.callbacks.get("briefing_now")
            return cb() if cb else {"ok": False, "error": "콜백 없음"}
        except Exception as e:
            logger.error("briefing_now 오류: %s", e)
            return {"ok": False, "error": str(e)}

    def claude_auth(self, action: str, arg: str = "") -> dict:
        """설정 → LLM → Claude 계정. action: status·start·code·cancel·logout (claude_auth.py)."""
        try:
            cb = self._gui.callbacks.get("claude_auth")
            return cb(action, arg) if cb else {"ok": False, "error": "콜백 없음"}
        except Exception as e:
            logger.error("claude_auth 오류: %s", e)
            return {"ok": False, "error": str(e)}

    def schedule_list(self) -> dict:
        """빅픽처 홈의 '예약된 일' — 예약 작업 목록(읽기만)."""
        try:
            cb = self._gui.callbacks.get("schedule_list")
            return cb() if cb else {"ok": False, "error": "콜백 없음", "tasks": []}
        except Exception as e:
            logger.error("schedule_list 오류: %s", e)
            return {"ok": False, "error": str(e), "tasks": []}

    def service_check(self) -> dict:
        """설정 탭 '상태 점검' — 바깥 서비스가 지금 되는가(service_check.py). 최대 수십 초."""
        try:
            cb = self._gui.callbacks.get("service_check")
            return cb() if cb else {"ok": False, "error": "콜백 없음", "items": []}
        except Exception as e:
            logger.error("service_check 오류: %s", e)
            return {"ok": False, "error": str(e), "items": []}

    def mobile_status(self) -> dict:
        """설정 탭 '폰 연결' 카드 — 폰 없이 하는 자가진단(바인딩·tailnet·방화벽)."""
        try:
            cb = self._gui.callbacks.get("mobile_status")
            return cb() if cb else {"ok": False, "error": "콜백 없음"}
        except Exception as e:
            logger.error("mobile_status 오류: %s", e)
            return {"ok": False, "error": str(e)}

    def mobile_pair_qr(self) -> dict:
        """페어링 QR(주소+토큰 딥링크). **토큰이 담긴 그림**이라 누를 때만 부른다."""
        try:
            cb = self._gui.callbacks.get("mobile_pair_qr")
            return cb() if cb else {"ok": False, "error": "콜백 없음"}
        except Exception as e:
            logger.error("mobile_pair_qr 오류: %s", e)
            return {"ok": False, "error": str(e)}

    # ─── PDF 학습 도구 (main/features/pdf_study.py) ───────────────────────────────────
    # 파일 탐색기에서 PDF 를 열면 뷰어 옆(Live2D 가 서 있던 칼럼)에 붙는 도구 넷.
    # ⚠ Health 와 같은 규칙 — ws_gui._WS_RETURN 과 preload.js WS_RETURN_METHODS 에도
    #   같은 이름이 있어야 Electron 경로에서 보인다.
    def _pdf_call(self, name: str, *args) -> dict:
        try:
            cb = self._gui.callbacks.get(name)
            return cb(*args) if cb else {"ok": False, "error": "콜백 없음: %s" % name}
        except Exception as e:
            logger.error("%s 오류: %s", name, e)
            return {"ok": False, "error": str(e)}

    def pdf_study_open(self, path: str = "") -> dict:
        return self._pdf_call("pdf_study_open", path)

    def pdf_study_page(self, doc_id: str = "", page: int = 1,
                       zoom: float = 1.5, dpr: float = 1.0) -> dict:
        return self._pdf_call("pdf_study_page", doc_id, page, zoom, dpr)

    def pdf_study_ask(self, doc_id: str = "", question: str = "") -> dict:
        return self._pdf_call("pdf_study_ask", doc_id, question)

    def pdf_study_quiz(self, doc_id: str = "", num_questions: int = 5,
                       difficulty: str = "easy") -> dict:
        return self._pdf_call("pdf_study_quiz", doc_id, num_questions, difficulty)

    def pdf_study_translate(self, doc_id: str = "", page: int = 1, force: bool = False) -> dict:
        return self._pdf_call("pdf_study_translate", doc_id, page, force)

    def pdf_study_ocr(self, doc_id: str = "") -> dict:
        """**즉시 반환**한다 — 진행/결말은 `pdfStudyOcr` 푸시로 온다."""
        return self._pdf_call("pdf_study_ocr", doc_id)

    def bdi_save_beliefs(self, conversation_id: str = None, facts=None) -> dict:
        """BDI 탭에서 메모리(belief) 카드를 편집/추가/삭제한 결과를 저장(요청-응답).
        facts = [{text, category, source}] 전체 목록."""
        try:
            cb = self._gui.callbacks.get("bdi_save_beliefs")
            return cb(conversation_id, facts) if cb else {"ok": False, "error": "콜백 없음"}
        except Exception as e:
            logger.error("bdi_save_beliefs 오류: %s", e)
            return {"ok": False, "error": str(e)}

    # ─── 통화 브리지 ─────────────────────────────────────────────────────────
    def call_audio(self, conversation_id: str = "", turn_id: str = "") -> dict:
        """통화 말풍선의 원본 음성(STT 가 받아적기 전) → {ok, mime, b64}."""
        try:
            cb = self._gui.callbacks.get("call_audio")
            return cb(conversation_id, turn_id) if cb else {"ok": False, "error": "콜백 없음"}
        except Exception as e:
            logger.error("call_audio 오류: %s", e)
            return {"ok": False, "error": str(e)}

    def call_hangup(self, conversation_id: str = "") -> dict:
        """PC 화면에서 통화 끊기 → {ok}."""
        try:
            cb = self._gui.callbacks.get("call_hangup")
            return cb(conversation_id) if cb else {"ok": False, "error": "콜백 없음"}
        except Exception as e:
            logger.error("call_hangup 오류: %s", e)
            return {"ok": False, "error": str(e)}

    # ⚠ ws_gui._WS_RETURN · electron_poc/preload.js WS_RETURN_METHODS 에도 같은 이름이 있다.
    def approval_reply(self, approval_id: str = "", ok: bool = False) -> dict:
        """작업 모드 승인 카드에서 누른 결과 → {ok}."""
        try:
            cb = self._gui.callbacks.get("approval_reply")
            return cb(approval_id, bool(ok)) if cb else {"ok": False, "error": "콜백 없음"}
        except Exception as e:
            logger.error("approval_reply 오류: %s", e)
            return {"ok": False, "error": str(e)}

    # ─── 멀티세션 대화 브리지 ─────────────────────────────────────────────────
    def create_conversation(self, title: str = None) -> dict:
        """새 대화 생성 → {ok, id, title}. 새 탭이 이 id 로 세션을 연다."""
        try:
            cb = self._gui.callbacks.get("create_conversation")
            return cb(title) if cb else {"ok": False, "error": "콜백 없음"}
        except Exception as e:
            logger.error("create_conversation 오류: %s", e)
            return {"ok": False, "error": str(e)}

    def set_active_conversation(self, conversation_id: str) -> dict:
        """포그라운드 탭의 세션을 활성으로 — belief/trace/proactive 타겟 전환."""
        try:
            cb = self._gui.callbacks.get("set_active_conversation")
            return cb(conversation_id) if cb else {"ok": False}
        except Exception as e:
            logger.error("set_active_conversation 오류: %s", e)
            return {"ok": False, "error": str(e)}

    def archive_conversation(self, conversation_id: str) -> dict:
        """탭 닫기 = 보관(삭제 아님)."""
        try:
            cb = self._gui.callbacks.get("archive_conversation")
            return cb(conversation_id) if cb else {"ok": False}
        except Exception as e:
            logger.error("archive_conversation 오류: %s", e)
            return {"ok": False, "error": str(e)}

    def list_conversations(self, include_archived: bool = False) -> dict:
        """대화 목록(보관소 UI)."""
        try:
            cb = self._gui.callbacks.get("list_conversations")
            return cb(include_archived) if cb else {"ok": True, "conversations": []}
        except Exception as e:
            logger.error("list_conversations 오류: %s", e)
            return {"ok": False, "error": str(e), "conversations": []}

    def reopen_conversation(self, conversation_id: str) -> dict:
        """보관소에서 다시 열기 = 보관 해제 + 세션 복구 → {ok, id, title, messages}."""
        try:
            cb = self._gui.callbacks.get("reopen_conversation")
            return cb(conversation_id) if cb else {"ok": False, "error": "콜백 없음"}
        except Exception as e:
            logger.error("reopen_conversation 오류: %s", e)
            return {"ok": False, "error": str(e)}

    def peek_conversation(self, conversation_id: str) -> dict:
        """읽기 전용 미리보기 — 기록 오버레이(FR-HIS-03) 전문 표시용.

        reopen_conversation 과 달리 보관을 풀지도, 세션 history 를 재시드하지도 않는다.
        훑어보기만 하려고 클릭했는데 대화가 되살아나는 부작용을 막기 위해 분리했다."""
        try:
            cb = self._gui.callbacks.get("peek_conversation")
            return cb(conversation_id) if cb else {"ok": False, "error": "콜백 없음"}
        except Exception as e:
            logger.error("peek_conversation 오류: %s", e)
            return {"ok": False, "error": str(e)}

    def delete_conversation(self, conversation_id: str) -> dict:
        """보관소에서 완전 삭제(복구 불가) → {ok, id}."""
        try:
            cb = self._gui.callbacks.get("delete_conversation")
            return cb(conversation_id) if cb else {"ok": False, "error": "콜백 없음"}
        except Exception as e:
            logger.error("delete_conversation 오류: %s", e)
            return {"ok": False, "error": str(e)}

    def rename_conversation(self, conversation_id: str, title: str) -> dict:
        """대화 이름 변경(MAIN CHAT 제외) → {ok, id, title}."""
        try:
            cb = self._gui.callbacks.get("rename_conversation")
            return cb(conversation_id, title) if cb else {"ok": False, "error": "콜백 없음"}
        except Exception as e:
            logger.error("rename_conversation 오류: %s", e)
            return {"ok": False, "error": str(e)}












    # ─── 캐릭터 생성 탭 브리지 ──────────────────────────────────────────────────
    # 생성/편집 마법사. 검증·이미지/오디오 임포트·preset 저장은 CharacterManager 직접 호출,
    # 활성화만 콜백(MivisApp 의 _apply_character_to_config 필요).
    # ─── 엔진 서버(Style-Bert-VITS2) 모델 ──────────────────────────────────────
    # 목록은 **서버가** 알려 준다. 예전처럼 TTS_Models 폴더를 직접 스캔하지 않는다 —
    # 서버가 다른 기계로 옮겨가면 로컬 폴더는 아무 의미가 없기 때문이다.

    def tts_models(self) -> dict:
        """엔진 서버가 가진 모델·체크포인트·화자·스타일 목록."""
        try:
            cb = self._gui.callbacks.get("tts_models")
            return cb() if cb else {"ok": False, "reason": "콜백 없음"}
        except Exception as e:
            logger.error("tts_models 오류: %s", e)
            return {"ok": False, "reason": str(e)}

    def tts_set_model(self, model: str = "", checkpoint: str = "",
                      style: str = "", speaker: str = "") -> dict:
        """엔진 서버의 모델을 바꾼다(모델 로드에 시간이 걸릴 수 있다)."""
        try:
            cb = self._gui.callbacks.get("tts_set_model")
            return cb(model, checkpoint, style, speaker) if cb else {"ok": False, "reason": "콜백 없음"}
        except Exception as e:
            logger.error("tts_set_model 오류: %s", e)
            return {"ok": False, "reason": str(e)}

    def char_create_validate(self, name: str) -> dict:
        try:
            from ..features.character_manager import CharacterManager, validate_char_name
            err = validate_char_name(name)
            if err:
                return {"ok": False, "error": err}
            d = CharacterManager().characters_dir / name
            return {"ok": True, "exists": (d / "preset.json").exists()}
        except Exception as e:
            logger.error("char_create_validate 오류: %s", e)
            return {"ok": False, "error": str(e)}

    def char_import_images(self, name: str, src_folder: str) -> dict:
        try:
            from ..features.character_manager import CharacterManager
            return CharacterManager().import_emotion_images(name, src_folder)
        except Exception as e:
            logger.error("char_import_images 오류: %s", e)
            return {"ok": False, "error": str(e)}

    def char_import_ref_audio(self, name: str, src_folder: str) -> dict:
        try:
            from ..features.character_manager import CharacterManager
            return CharacterManager().import_ref_audio(name, src_folder)
        except Exception as e:
            logger.error("char_import_ref_audio 오류: %s", e)
            return {"ok": False, "error": str(e)}

    def char_create_save(self, name: str, fields: dict,
                         emotions: list = None, default: str = None) -> dict:
        try:
            from ..features.character_manager import CharacterManager
            return CharacterManager().create_preset(name, fields or {}, emotions, default)
        except Exception as e:
            logger.error("char_create_save 오류: %s", e)
            return {"ok": False, "error": str(e)}

    def char_activate(self, name: str) -> dict:
        try:
            cb = self._gui.callbacks.get("char_activate")
            return cb(name) if cb else {"ok": False, "error": "콜백 없음"}
        except Exception as e:
            logger.error("char_activate 오류: %s", e)
            return {"ok": False, "error": str(e)}

    def char_load_examples(self, name: str) -> dict:
        """편집 모드 진입 시 기존 few-shot 예시를 폼에 채우기 위해 로드."""
        try:
            from ..features.character_manager import CharacterManager
            return CharacterManager().load_examples(name)
        except Exception as e:
            logger.error("char_load_examples 오류: %s", e)
            return {"ok": False, "error": str(e), "examples": []}

    def char_save_examples(self, name: str, examples: list) -> dict:
        """few-shot 예시({user,assistant} 쌍 리스트)를 examples.json 으로 저장.
        빈 입력은 기존 파일 보존(allow_delete 기본 False — 실수 삭제 방지)."""
        try:
            from ..features.character_manager import CharacterManager
            return CharacterManager().save_examples(name, examples or [])
        except Exception as e:
            logger.error("char_save_examples 오류: %s", e)
            return {"ok": False, "error": str(e)}

    def settings_save(self, new_config: dict) -> dict:
        """설정 탭의 '저장' — 완전한 config dict 를 받아 기존 저장 경로(_on_settings_save)로 넘긴다.
        JS 가 settings_get_config 로 받은 전체 config 에 변경분을 머지해 보내므로 부분 누락이 없다.

        저장 콜백은 TTS/LLM 재초기화(수 초~십수 초)를 포함하므로 백그라운드 스레드에서 돌리고
        즉시 반환한다 — JS 의 settings_save().then() 이 그동안 멈추지 않게(브리지 블로킹 방지).
        완료/실패는 콜백 내부가 채팅 메시지로 알린다."""
        cb = self._gui.callbacks.get("save_settings")
        if not cb:
            return {"ok": False, "error": "저장 콜백이 등록되지 않았습니다."}
        try:
            threading.Thread(target=cb, args=(new_config,), daemon=True).start()
            return {"ok": True}
        except Exception as e:
            logger.error("settings_save 오류: %s", e)
            return {"ok": False, "error": str(e)}

    def settings_save_character(self, name: str, fields: dict) -> dict:
        """캐릭터 preset.json 의 편집 메타 저장(설정 탭의 인라인 캐릭터 편집).
        편집 가능한 키만 머지하고 이미지/감정 등은 보존(CharacterManager.save_preset)."""
        try:
            from ..features.character_manager import CharacterManager
            ok = CharacterManager().save_preset(name, fields or {})
            return {"ok": bool(ok)} if ok else {"ok": False, "error": "preset 저장 실패"}
        except Exception as e:
            logger.error("settings_save_character 오류: %s", e)
            return {"ok": False, "error": str(e)}

    def on_exit(self):
        """EXIT 버튼 — MIVIS 전체 종료 요청"""
        cb = self._gui.callbacks.get("request_exit")
        if cb:
            threading.Thread(target=cb, daemon=True).start()

    def on_toggle_view(self):
        """싱글모니터: '대시보드' 버튼 — 채팅을 숨기고 대시보드를 표시"""
        cb = self._gui.callbacks.get("toggle_view")
        if cb:
            threading.Thread(target=cb, daemon=True).start()

    # ─── 세컨드 스크린 (MIVIS_세컨드스크린_요구사항설계서.md) ─────────────────
    # 세컨드 창은 자체 WS 를 열지 않는다(ws_gui 가 연결을 하나만 보관). 메인 창의 WS 를
    # 빌려 여기로 들어온다: second(renderer) → main.js → 메인 renderer → WS → JsApi.

    def on_second_event(self, event: dict = None) -> None:
        """IPC-03 — 세컨드에서 발생한 기기 이벤트를 메인 대화 컨텍스트로.

        fire-and-forget. 콜백이 없으면(= 앱이 아직 이 층을 안 쓰면) 조용히 버린다.
        """
        cb = self._gui.callbacks.get("second_event")
        if cb and isinstance(event, dict):
            threading.Thread(target=cb, args=(event,), daemon=True).start()

    def second_device_list(self) -> dict:
        """§3.1 기기 목록 — 장치 어댑터 seam.

        어댑터(콜백 'second_device_list')가 등록돼 있으면 그 결과를, 없으면
        {ok: False, reason: 'no_adapter'} 를 돌려준다. 세컨드 렌더러는 후자를 받으면
        데모 기기 4종으로 폴백한다(설계서 §1.3 — 프로토콜 스택은 비목표).
        """
        cb = self._gui.callbacks.get("second_device_list")
        if not cb:
            return {"ok": False, "reason": "no_adapter", "devices": []}
        try:
            devices = cb() or []
            return {"ok": True, "devices": list(devices)}
        except Exception as e:
            logger.error("second_device_list 오류: %s", e)
            return {"ok": False, "reason": str(e), "devices": []}

    # ─── 사용 기록 (FR-PNL-08 최근 프로젝트 / FR-PNL-09 자주 연 항목) ──────────
    # 셸이 관측한 사용 신호를 백엔드 SQLite 로 넘긴다. localStorage 였을 때와 달리
    # 캐시를 지워도 남고, LLM 이 '요즘 작업' 맥락으로 쓸 수 있다.

    def usage_note(self, kind: str = "", path: str = "", name: str = "") -> None:
        """사용 1회 기록. fire-and-forget — 실패해도 화면은 그대로 간다."""
        cb = self._gui.callbacks.get("usage_note")
        if cb and kind and path:
            try:
                cb(str(kind), str(path), str(name or ""))
            except Exception as e:
                logger.debug("usage_note 오류: %s", e)

    def usage_list(self, limit: int = 6) -> dict:
        """패널 렌더용 스냅샷: {ok, projects[], frequent[]}"""
        cb = self._gui.callbacks.get("usage_list")
        if not cb:
            return {"ok": False, "projects": [], "frequent": []}
        try:
            snap = cb(int(limit or 6)) or {}
            return {"ok": True, "projects": snap.get("projects", []),
                    "frequent": snap.get("frequent", [])}
        except Exception as e:
            logger.error("usage_list 오류: %s", e)
            return {"ok": False, "projects": [], "frequent": [], "error": str(e)}

    def google_status(self) -> dict:
        """Google 연결 상태 (§5.4). 인증을 시작하지 않는다."""
        cb = self._gui.callbacks.get("google_status")
        if not cb:
            return {"ok": False, "reason": "사용할 수 없습니다"}
        try:
            return cb() or {"ok": False}
        except Exception as e:
            logger.error("google_status 오류: %s", e)
            return {"ok": False, "reason": str(e)}

    def google_connect(self) -> dict:
        """동의 화면 열기 — 시스템 브라우저. 즉시 반환."""
        cb = self._gui.callbacks.get("google_connect")
        if not cb:
            return {"ok": False, "reason": "사용할 수 없습니다"}
        try:
            return cb() or {"ok": False}
        except Exception as e:
            logger.error("google_connect 오류: %s", e)
            return {"ok": False, "reason": str(e)}

    def google_signout(self) -> dict:
        """저장된 토큰 삭제."""
        cb = self._gui.callbacks.get("google_signout")
        if not cb:
            return {"ok": False, "reason": "사용할 수 없습니다"}
        try:
            return cb() or {"ok": False}
        except Exception as e:
            logger.error("google_signout 오류: %s", e)
            return {"ok": False, "reason": str(e)}

    def tasks_list(self, force: bool = False) -> dict:
        """내 할 일 목록 (FR-TSK-01)."""
        cb = self._gui.callbacks.get("tasks_list")
        if not cb:
            return {"ok": False, "reason": "사용할 수 없습니다"}
        try:
            return cb(force) or {"ok": False}
        except Exception as e:
            logger.error("tasks_list 오류: %s", e)
            return {"ok": False, "reason": str(e)}

    def tasks_set_done(self, task_id: str = '', done: bool = True) -> dict:
        """완료 토글 → 구글 반영 (FR-TSK-03)."""
        cb = self._gui.callbacks.get("tasks_set_done")
        if not cb:
            return {"ok": False, "reason": "사용할 수 없습니다"}
        try:
            return cb(task_id, done) or {"ok": False}
        except Exception as e:
            logger.error("tasks_set_done 오류: %s", e)
            return {"ok": False, "reason": str(e)}

    def tasks_add(self, title: str = '', due: str = '') -> dict:
        """할 일 추가."""
        cb = self._gui.callbacks.get("tasks_add")
        if not cb:
            return {"ok": False, "reason": "사용할 수 없습니다"}
        try:
            return cb(title, due) or {"ok": False}
        except Exception as e:
            logger.error("tasks_add 오류: %s", e)
            return {"ok": False, "reason": str(e)}

    def weather(self) -> dict:
        """현재 날씨 + 오늘 최고/최저 + 미세먼지 (FR-WDG-01).
        키가 필요 없는 Open-Meteo 를 쓰며 실패 시 ok=False 와 사유를 준다."""
        cb = self._gui.callbacks.get("weather")
        if not cb:
            return {"ok": False, "reason": "날씨를 사용할 수 없습니다"}
        try:
            return cb() or {"ok": False, "reason": "날씨를 가져오지 못했습니다"}
        except Exception as e:
            logger.error("weather 오류: %s", e)
            return {"ok": False, "reason": str(e)}

    def memory_graph(self) -> dict:
        """기억 그래프 노드/관계 (§3.5). {ok, source, nodes[], edges[], truncated}"""
        cb = self._gui.callbacks.get("memory_graph")
        if not cb:
            return {"ok": False, "source": "none", "nodes": [], "edges": [],
                    "reason": "기억 그래프를 사용할 수 없습니다"}
        try:
            return cb() or {"ok": False, "source": "none", "nodes": [], "edges": []}
        except Exception as e:
            logger.error("memory_graph 오류: %s", e)
            return {"ok": False, "source": "none", "nodes": [], "edges": [], "reason": str(e)}

    def calendar_today(self) -> dict:
        """오늘 일정 + 다가오는 일정 (FR-WDG-02/03). 연동 안 됐으면 connected=False 와
        사유를 함께 준다 — 화면이 빈 바 대신 문구를 쓸 수 있도록(P-2)."""
        cb = self._gui.callbacks.get("calendar_today")
        if not cb:
            return {"ok": False, "connected": False, "today": [], "upcoming": [],
                    "reason": "캘린더가 연결되지 않았습니다"}
        try:
            return cb() or {"ok": False, "connected": False, "today": [], "upcoming": []}
        except Exception as e:
            logger.error("calendar_today 오류: %s", e)
            return {"ok": False, "connected": False, "today": [], "upcoming": [],
                    "reason": str(e)}

    def usage_clear(self, kind: str = "") -> dict:
        """'비우기' 버튼. kind 가 비면 전부 삭제."""
        cb = self._gui.callbacks.get("usage_clear")
        if not cb:
            return {"ok": False}
        try:
            cb(str(kind or ""))
            return {"ok": True}
        except Exception as e:
            logger.error("usage_clear 오류: %s", e)
            return {"ok": False, "error": str(e)}

    def second_device_pair_scan(self) -> dict:
        """FR-DEV-05 페어링 — 주변 기기 검색. 어댑터가 없으면 {ok: False, reason: 'no_adapter'}.

        반환: {ok: True, found: [{id, name, type, hint}]}  (type 은 cam|light|fan|sensor)
        """
        cb = self._gui.callbacks.get("second_device_pair_scan")
        if not cb:
            return {"ok": False, "reason": "no_adapter", "found": []}
        try:
            found = cb() or []
            return {"ok": True, "found": list(found)}
        except Exception as e:
            logger.error("second_device_pair_scan 오류: %s", e)
            return {"ok": False, "reason": str(e), "found": []}

    def second_device_pair_add(self, found_id: str = "") -> dict:
        """검색 결과 중 하나를 등록. 반환: {ok: True, device: {...Device}}"""
        cb = self._gui.callbacks.get("second_device_pair_add")
        if not cb:
            return {"ok": False, "reason": "no_adapter"}
        try:
            device = cb(str(found_id))
            return {"ok": True, "device": device} if device else {"ok": False, "reason": "등록 실패"}
        except Exception as e:
            logger.error("second_device_pair_add 오류: %s", e)
            return {"ok": False, "reason": str(e)}

    def second_device_command(self, device_id: str = "", action: str = "",
                              payload: dict = None) -> dict:
        """§3.2/3.3 기기 명령 — 어댑터가 없으면 {ok: False}. 세컨드는 낙관적 반영 상태를 유지한다."""
        cb = self._gui.callbacks.get("second_device_command")
        if not cb:
            return {"ok": False, "reason": "no_adapter"}
        try:
            result = cb(str(device_id), str(action), dict(payload or {}))
            if isinstance(result, dict):
                result.setdefault("ok", True)
                return result
            return {"ok": bool(result)}
        except Exception as e:
            logger.error("second_device_command 오류: %s", e)
            return {"ok": False, "reason": str(e)}

    def set_home_location(self, address: str) -> dict:
        """경로 카드의 '출발지를 집으로 고정'. config.location.home_location 갱신."""
        cb = self._gui.callbacks.get("set_home_location")
        if not cb:
            return {"ok": False, "reason": "설정을 바꿀 수 없습니다"}
        try:
            return cb(address) or {"ok": False, "reason": "저장하지 못했습니다"}
        except Exception as e:
            logger.error("set_home_location 오류: %s", e)
            return {"ok": False, "reason": str(e)}

    def remember_route(self, route_id: str) -> dict:
        """경로 카드의 '기억에 저장'. 경로 요약을 이 대화의 Belief 로 남긴다."""
        cb = self._gui.callbacks.get("remember_route")
        if not cb:
            return {"ok": False, "reason": "기억에 저장할 수 없습니다"}
        try:
            return cb(route_id) or {"ok": False, "reason": "저장하지 못했습니다"}
        except Exception as e:
            logger.error("remember_route 오류: %s", e)
            return {"ok": False, "reason": str(e)}

    def route_geometry(self, route_id: str) -> dict:
        """[[ROUTE:id]] 마커의 좌표열 (출발/도착 마커 + 폴리라인).

        답변 본문에는 짧은 id 만 싣고 좌표는 여기서 받아 간다 — 자동차 경로 하나가
        좌표 900쌍이라 LLM 답변에 실을 수 없다(토큰도, 정확도도).
        경로는 최근 20건만 보관하므로 오래된 말풍선은 ok=False 가 될 수 있다.
        """
        cb = self._gui.callbacks.get("route_geometry")
        if not cb:
            return {"ok": False, "reason": "경로 정보를 사용할 수 없습니다"}
        try:
            data = cb(route_id)
            if not data:
                return {"ok": False, "reason": "경로를 찾을 수 없습니다"}
            return {"ok": True, "route": data}
        except Exception as e:
            logger.error("route_geometry 오류: %s", e)
            return {"ok": False, "reason": str(e)}

    # ─── 파일 탐색기 / 편집기 (하단 FILESYSTEM 패널) ──────────────────────────
    # 로컬 데스크톱 앱(사용자 본인 PC)에서 본인 파일을 보고 편집/저장하는 기능.
    # JS(fs_browser.js)가 호출하며 반환 dict 는 pywebview 가 Promise 로 전달한다.

    def fs_list(self, path: str = "") -> dict:
        """디렉터리 목록 조회. path 가 비면 홈 디렉터리부터."""
        try:
            base = (Path(path).expanduser() if path else Path.home()).resolve()
            if base.is_file():
                base = base.parent
            if not base.is_dir():
                return {"ok": False, "error": "디렉터리를 찾을 수 없습니다.", "path": str(base)}

            try:
                children = sorted(
                    base.iterdir(),
                    key=lambda c: (not _safe_is_dir(c), c.name.lower()),
                )
            except PermissionError:
                return {"ok": False, "error": "접근 권한이 없습니다.", "path": str(base)}

            entries = []
            for child in children:
                is_dir = _safe_is_dir(child)
                try:
                    size = 0 if is_dir else child.stat().st_size
                except OSError:
                    size = 0
                entries.append({
                    "name": child.name,
                    "path": str(child),
                    "is_dir": is_dir,
                    "size": size,
                })
                if len(entries) >= _FS_MAX_ENTRIES:
                    break

            parent = base.parent
            return {
                "ok": True,
                "path": str(base),
                "parent": str(parent) if parent != base else None,
                "home": str(Path.home()),
                "entries": entries,
                "truncated": len(children) > len(entries),
            }
        except Exception as e:
            logger.debug(f"fs_list 오류: {e}")
            return {"ok": False, "error": str(e), "path": path}

    def fs_read(self, path: str) -> dict:
        """텍스트(UTF-8) 파일 내용 읽기 — 편집기용."""
        try:
            p = Path(path).expanduser().resolve()
            if not p.is_file():
                return {"ok": False, "error": "파일이 아닙니다."}
            size = p.stat().st_size
            if size > _FS_MAX_EDIT_BYTES:
                mb = _FS_MAX_EDIT_BYTES // (1024 * 1024)
                return {"ok": False,
                        "error": f"편집기 한도 초과 ({size / 1048576:.1f}MB / 최대 {mb}MB)"}
            try:
                content = p.read_bytes().decode("utf-8")
            except UnicodeDecodeError:
                return {"ok": False, "error": "UTF-8 텍스트 파일이 아니어서 편집할 수 없습니다."}
            return {"ok": True, "path": str(p), "name": p.name, "content": content, "size": size}
        except Exception as e:
            logger.debug(f"fs_read 오류: {e}")
            return {"ok": False, "error": str(e)}

    def fs_save(self, path: str, content: str) -> dict:
        """편집기 내용을 파일에 UTF-8 로 저장."""
        try:
            p = Path(path).expanduser().resolve()
            if p.is_dir():
                return {"ok": False, "error": "디렉터리에는 저장할 수 없습니다."}
            # newline="" : 에디터(textarea)의 줄바꿈(\n)을 그대로 보존 (플랫폼 변환 방지)
            p.write_text(content, encoding="utf-8", newline="")
            return {"ok": True, "path": str(p), "size": p.stat().st_size}
        except PermissionError:
            return {"ok": False, "error": "쓰기 권한이 없습니다."}
        except Exception as e:
            logger.debug(f"fs_save 오류: {e}")
            return {"ok": False, "error": str(e)}

    # ─── 콘솔 / 터미널 (하단 CONSOLE 패널) ────────────────────────────────────
    # 로컬 데스크톱 앱의 통합 터미널. JS(terminal.js)가 명령과 현재 디렉터리(cwd)를
    # 보내면 PowerShell 로 실행하고 출력 + 새 cwd 를 돌려준다. cwd 는 프론트가 보관하고
    # 매 호출 전달하므로(서버 무상태) cd / Set-Location 등이 유지된다.

    def term_init(self) -> dict:
        """콘솔 시작 디렉터리 반환."""
        return {"ok": True, "cwd": str(PROJECT_ROOT)}

    def term_run(self, command: str, cwd: str = "") -> dict:
        """PowerShell 로 command 를 실행. {ok, cwd(실행 후), output, error} 반환."""
        try:
            base = Path(cwd) if cwd else PROJECT_ROOT
            if not base.is_dir():
                base = PROJECT_ROOT
        except Exception:
            base = PROJECT_ROOT

        # UTF-8 출력 강제 → 위치 설정 → 사용자 명령 → 마지막에 현재 위치를 마커와 함께 출력
        ps = (
            "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
            "$ErrorActionPreference='Continue'; "
            f"Set-Location -LiteralPath {_ps_quote(str(base))}; "
            f"{command}\n"
            f"Write-Output ('{_TERM_SENTINEL}' + (Get-Location).Path)"
        )
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                capture_output=True,
                timeout=_TERM_TIMEOUT,
                creationflags=creationflags,
            )
        except subprocess.TimeoutExpired:
            return {"ok": False, "cwd": str(base),
                    "error": f"명령 시간 초과 ({_TERM_TIMEOUT}s) — 중단됨"}
        except FileNotFoundError:
            return {"ok": False, "cwd": str(base), "error": "PowerShell 을 찾을 수 없습니다."}
        except Exception as e:
            logger.debug(f"term_run 오류: {e}")
            return {"ok": False, "cwd": str(base), "error": str(e)}

        out = proc.stdout.decode("utf-8", "replace") if proc.stdout else ""
        err = proc.stderr.decode("utf-8", "replace") if proc.stderr else ""

        # 마커 이후 문자열 = 실행 후 cwd. 마커 줄은 출력에서 제거.
        new_cwd = str(base)
        idx = out.rfind(_TERM_SENTINEL)
        if idx != -1:
            tail = out[idx + len(_TERM_SENTINEL):].strip()
            if tail:
                new_cwd = tail.splitlines()[0].strip()
            out = out[:idx].rstrip("\r\n")

        output = out
        if err.strip():
            output = (output + "\n" if output else "") + err.rstrip("\r\n")
        return {"ok": True, "cwd": new_cwd, "output": output}

    # ─── 앱 런처 (SYSTEM 패널 하단 APPS) ──────────────────────────────────────
    def open_app(self, app_id: str) -> dict:
        """런처 버튼 — 등록된 외부 앱 실행.

        현재(pywebview) 단계에선 외부 창으로 띄운다. Qt 이식 후엔 같은 버튼을
        인앱 브라우저 탭 열기로 바꾸면 된다(_APPS 와 static/js/core/apps.js 만 유지).
        """
        candidates = _APPS.get(str(app_id))
        if not candidates:
            return {"ok": False, "error": f"등록되지 않은 앱: {app_id}"}
        for path in candidates:
            try:
                if Path(path).exists():
                    subprocess.Popen([path])
                    return {"ok": True, "launched": path}
            except Exception as e:
                logger.debug("open_app 후보 실패 (%s): %s", path, e)
        # 경로를 못 찾으면 셸 start 폴백 (PATH 등록 시 동작)
        try:
            subprocess.Popen(f'start "" {app_id}', shell=True)
            return {"ok": True, "launched": app_id}
        except Exception as e:
            logger.debug("open_app 폴백 실패: %s", e)
            return {"ok": False, "error": str(e)}

    def open_url_external(self, url: str) -> dict:
        """URL 을 외부 실제 Chrome 으로 연다.

        인앱 QtWebEngine 이 크래시하는 무거운 사이트(예: 유튜브)를 안정적으로 보기 위함.
        Chrome 경로를 못 찾으면 OS 기본 브라우저로 폴백.
        """
        u = str(url or "").strip()
        if not u:
            return {"ok": False, "error": "빈 URL"}
        for path in _APPS.get("chrome", []):
            try:
                if Path(path).exists():
                    subprocess.Popen([path, u])
                    return {"ok": True, "launched": path}
            except Exception as e:
                logger.debug("open_url_external 후보 실패 (%s): %s", path, e)
        try:
            subprocess.Popen(f'start "" "{u}"', shell=True)   # OS 기본 브라우저
            return {"ok": True}
        except Exception as e:
            logger.debug("open_url_external 폴백 실패: %s", e)
            return {"ok": False, "error": str(e)}


class MivisWebGUI:
    """
    MIVIS 메인 GUI - pywebview 기반 카카오톡 스타일 채팅 UI.
    """

    def __init__(self, config: Optional[Dict[str, Any]] = None,
                 on_started: Optional[Callable] = None,
                 single_mode: bool = False):
        self.config = config or {}

        # webview 루프가 시작된 직후 (별도 스레드에서) 호출되는 콜백.
        # 로딩 화면 코디네이터(run.py)가 두 UI 동시 표시를 처리한다.
        self._on_started = on_started

        # 싱글모니터(토글) 모드 — 채팅 헤더에 "대시보드" 전환 버튼을 노출한다.
        self._single_mode = single_mode

        # 콜백 함수들 (app.py가 register_callback으로 등록)
        self.callbacks: Dict[str, Callable] = {}

        # 상태
        self.is_listening = False
        self.is_thinking = False

        # 내부 상태
        self._webview_window: Optional[webview.Window] = None
        self._js_queue: list = []          # webview 준비 전 쌓이는 JS 호출
        self._js_queue_lock = threading.Lock()
        self._webview_ready = threading.Event()

        # 숨겨진 Tk root - 설정/디버그 다이얼로그용 (데몬 스레드에서 생성됨)
        self.root: Optional[tk.Tk] = None

        # Tk 스레드에서 실행할 콜백 큐 (스레드 안전)
        self._tk_queue: queue.Queue = queue.Queue()

        # Tk root 준비 완료 신호
        self._tk_root_ready = threading.Event()

        # 스트리밍 상태
        self._streaming_id: Optional[str] = None

        # 키오스크 모드(라즈베리파이) — EXIT 버튼 정상 흐름 이외의 창 닫기 차단용 플래그.
        # close() 가 호출될 때만 True 로 바뀌어 closing 이벤트가 실제 종료를 허용.
        self._exit_requested = False

    # ─── 생명주기 ─────────────────────────────────────────────────────────────

    def initialize(self) -> bool:
        """GUI 초기화"""
        try:
            # pywebview 창 생성 (아직 시작하지 않음)
            # tk.Tk()는 run()에서 시작하는 데몬 스레드 내부에서 생성됨
            width = self.config.get("ui", {}).get("window_width", 1000)
            height = self.config.get("ui", {}).get("window_height", 700)

            js_api = JsApi(self)
            html_path = (STATIC_DIR / "index.html").as_uri()

            # 디스플레이 지정 — run.py 의 MAIN_UI_DISPLAY 가 환경변수로 전달됨
            # 키오스크 모드 — 시작 즉시 풀스크린 (Second UI 와 동일). 라즈베리파이 배포용.
            # width/height/min_size 는 풀스크린에서는 무시되나, 비-풀스크린 폴백을 위해 유지.
            create_kwargs: Dict[str, Any] = dict(
                title="MIVIS - Just A Rather Very Intelligent System",
                url=html_path,
                js_api=js_api,
                width=width,
                height=height,
                min_size=(600, 400),
                background_color='#030C12',
                text_select=True,
                fullscreen=True,
            )
            # 디스플레이 지정은 config.json 의 ui.main_display 에서 읽음 (설정 다이얼로그로 변경)
            main_display_idx = self.config.get("ui", {}).get("main_display", 0)
            target_screen = _resolve_target_screen(main_display_idx)
            if target_screen is not None:
                create_kwargs["screen"] = target_screen

            self._webview_window = webview.create_window(**create_kwargs)
            self._webview_window.events.closing += self._on_window_closing
            # 페이지 DOM 로드 완료 — JS 의 on_ready() 호출에 의존하지 않는 네이티브 신호.
            # on_ready 가 (네이버 지도 로드 실패 등으로) 안 와도 준비 완료를 보장한다.
            self._webview_window.events.loaded += self._on_page_loaded

            return True
        except Exception as e:
            logger.error(f"WebViewGUI 초기화 실패: {e}")
            return False

    def run(self):
        """GUI 실행 (메인 스레드 blocking)"""
        # Tk mainloop는 daemon 스레드에서 실행 (다이얼로그용)
        # tk.Tk()도 이 스레드 내부에서 생성해야 TCL 스레드 제약을 만족함
        tk_thread = threading.Thread(target=self._tk_mainloop, daemon=True)
        tk_thread.start()

        # Tk root가 준비될 때까지 대기 (최대 5초)
        self._tk_root_ready.wait(timeout=5)

        # pywebview는 반드시 메인 스레드에서 실행.
        # func 인자는 GUI 루프 시작 직후 별도 스레드에서 호출됨 → 로딩 코디네이터 구동.
        webview.start(self._on_webview_started, debug=False)

    def _on_webview_started(self):
        """webview GUI 루프 시작 직후 호출 (pywebview 가 별도 스레드에서 실행).

        로딩 화면 코디네이터를 구동해 Main UI / Second UI 가 모두 준비되면
        두 UI 를 동시에 표시한다. 코디네이터가 없거나 실패하면, 로딩 화면에
        영원히 갇히지 않도록 webview 준비 후 단독으로 로딩을 해제한다.
        """
        if self._on_started is not None:
            try:
                self._on_started()
                return
            except Exception as e:
                logger.error(f"로딩 코디네이터 실행 오류 — 단독 로딩 해제로 폴백: {e}")
        # 폴백: webview JS 준비를 기다린 뒤 로딩 화면 해제
        self._webview_ready.wait(timeout=30)
        self.hide_loading()

    def wait_ready(self, timeout: Optional[float] = None) -> bool:
        """Main UI(webview JS) 가 on_ready 를 호출했는지 대기. 준비되면 True."""
        return self._webview_ready.wait(timeout)

    def hide_loading(self):
        """로딩 오버레이를 숨겨 Main UI(채팅) 화면을 표시한다.

        준비 신호(on_ready/loaded)가 안 와도 강제로 숨길 수 있어야 하므로 _call_js 의
        큐잉 게이트를 거치지 않고 직접 평가한다 (페이지는 이미 로드된 시점).
        """
        self._eval_js("hideLoadingScreen()")

    def close(self):
        """GUI 종료 — EXIT 버튼 정상 흐름.

        _exit_requested 를 True 로 설정해야 closing 이벤트 차단 로직이 통과한다.
        """
        self._exit_requested = True
        try:
            if self._webview_window:
                self._webview_window.destroy()
        except Exception:
            pass
        try:
            if self.root:
                self.root.quit()
        except Exception:
            pass

    def hide_main(self):
        """싱글모니터 토글: Main UI(webview) 창을 숨긴다 (대시보드 표시 시)."""
        try:
            if self._webview_window:
                self._webview_window.hide()
        except Exception as e:
            logger.debug(f"webview hide 오류: {e}")

    def show_main(self):
        """싱글모니터 토글: Main UI(webview) 창을 다시 표시한다 (채팅 복귀)."""
        try:
            if self._webview_window:
                self._webview_window.show()
        except Exception as e:
            logger.debug(f"webview show 오류: {e}")

    def _tk_mainloop(self):
        """Tk mainloop (daemon 스레드) - 다이얼로그 전용.
        tk.Tk()를 이 스레드 내부에서 생성해야 TCL 스레드 제약을 만족함.
        (TCL은 자신을 초기화한 스레드에서만 조작 가능)
        """
        try:
            # Tk root를 이 스레드(데몬 스레드)에서 직접 생성
            self.root = tk.Tk()
            self.root.withdraw()
            self.root.title("MIVIS Dialogs")
            self.root.protocol("WM_DELETE_WINDOW", self.close)

            # 큐 폴링 시작 후 준비 신호
            self._poll_tk_queue()
            self._tk_root_ready.set()

            self.root.mainloop()
        except Exception as e:
            logger.error(f"Tk mainloop 오류: {e}")
            self._tk_root_ready.set()  # 오류 시에도 블록 해제

    def _poll_tk_queue(self):
        """Tk 스레드에서 큐에 쌓인 콜백을 실행 (100ms 간격 폴링)"""
        try:
            while not self._tk_queue.empty():
                func = self._tk_queue.get_nowait()
                func()
        except queue.Empty:
            pass
        except Exception as e:
            logger.error(f"Tk 큐 콜백 실행 오류: {e}")
        finally:
            if self.root:
                try:
                    self.root.after(100, self._poll_tk_queue)
                except Exception:
                    pass

    def run_on_tk_thread(self, func: Callable):
        """임의 스레드에서 호출 가능 - Tk mainloop 스레드에서 func를 실행"""
        self._tk_queue.put(func)

    def _on_window_closing(self):
        """pywebview 창 닫기 이벤트.

        키오스크 모드: EXIT 버튼이 close() 를 호출하지 않았다면 (= _exit_requested 가 False)
        Alt+F4 / OS 종료 / 우발적 닫기 시도이므로 False 를 반환해 차단한다.
        """
        if not self._exit_requested:
            logger.info("창 닫기 시도 차단 — EXIT 버튼으로만 종료 가능")
            return False
        try:
            if self.root:
                self.root.quit()
        except Exception:
            pass
        return None

    # ─── pywebview 준비 완료 ──────────────────────────────────────────────────

    def _on_page_loaded(self, *args):
        """pywebview 의 네이티브 'loaded' 이벤트 - 페이지 DOM 로드 완료.

        JS 의 on_ready() 호출과 무관하게 준비 완료를 보장하는 경로.
        (둘 중 먼저 도달한 쪽이 _webview_ready 를 set; _on_webview_ready 는 멱등)
        """
        logger.info("webview 페이지 로드 완료 (native loaded 이벤트)")
        self._on_webview_ready()

    def _on_webview_ready(self):
        """준비 완료 처리 - 큐에 쌓인 JS 플러시. JS on_ready() / native loaded 둘 다 호출 가능(멱등)."""
        already = self._webview_ready.is_set()
        self._webview_ready.set()
        with self._js_queue_lock:
            queue = list(self._js_queue)
            self._js_queue.clear()
        for js in queue:
            self._eval_js(js)
        if already:
            return   # 이미 준비됨 — 아래 1회성 작업 중복 실행 방지
        logger.info("Main UI 준비 완료 — 대기 큐 %d건 플러시", len(queue))
        # 싱글모니터: 채팅 헤더에 "대시보드" 전환 버튼 노출
        if self._single_mode:
            self._eval_js("setSingleMonitorMode(true)")

    def _call_js(self, js: str):
        """스레드 안전한 JS 평가. 아직 준비 안 됐으면 큐에 저장."""
        if self._webview_ready.is_set():
            self._eval_js(js)
        else:
            with self._js_queue_lock:
                self._js_queue.append(js)

    def _eval_js(self, js: str):
        """실제 evaluate_js 호출"""
        try:
            if self._webview_window:
                self._webview_window.evaluate_js(js)
        except Exception as e:
            logger.debug(f"evaluate_js 오류: {e}")

    # ─── 메시지 API ───────────────────────────────────────────────────────────

    def add_user_message(self, message: str, conversation_id: str = None):
        """사용자 메시지 추가(세션 cid 지정 시 그 pane 으로 라우팅, 없으면 활성)"""
        self._call_js(f"addUserMessage({_js_str(message)}, null, {_js_str(conversation_id)})")

    def add_mivis_message(self, message: str, conversation_id: str = None):
        """MIVIS 메시지 추가"""
        self._call_js(f"addMivisMessage({_js_str(message)}, null, {_js_str(conversation_id)})")

    # ─── 대화 복원(직전 세션) — 타이핑 없이 즉시 렌더 + 흐린 표시 ──────────────
    def add_user_message_instant(self, message: str, timestamp: str = "", conversation_id: str = None):
        self._call_js(f"addUserMessageInstant({_js_str(message)}, {_js_str(timestamp)}, {_js_str(conversation_id)})")

    def add_mivis_message_instant(self, message: str, timestamp: str = "", conversation_id: str = None):
        self._call_js(f"addMivisMessageInstant({_js_str(message)}, {_js_str(timestamp)}, {_js_str(conversation_id)})")

    def add_history_divider(self, label: str = "", conversation_id: str = None):
        self._call_js(f"addHistoryDivider({_js_str(label)}, {_js_str(conversation_id)})")

    def set_character(self, preset: Dict[str, Any]):
        """화면 캐릭터 프리셋 전환(이미지 베이스/이름/표정). preset 은 dict."""
        try:
            payload = json.dumps(preset, ensure_ascii=False)
        except Exception as e:
            logger.warning("set_character: preset 직렬화 불가 — 무시: %s", e)
            return
        self._call_js(f"setCharacter({payload})")

    def settings_saved(self, result: Dict[str, Any]):
        """설정 저장의 최종 결과를 설정 화면으로. settings_save 의 반환값은 '접수' 일 뿐이다."""
        try:
            payload = json.dumps(result, ensure_ascii=False)
        except Exception as e:
            logger.warning("settings_saved: 직렬화 불가 — 무시: %s", e)
            return
        self._call_js(f"settingsSaved({payload})")

    def set_user_profile(self, profile: Dict[str, Any]):
        """화면에 사용자 프로필 전달(이름·호칭·아바타 URL). set_character 와 같은 경로."""
        try:
            payload = json.dumps(profile, ensure_ascii=False)
        except Exception as e:
            logger.warning("set_user_profile: 직렬화 불가 — 무시: %s", e)
            return
        self._call_js(f"setUserProfile({payload})")

    def bdi_update(self, state: Dict[str, Any]):
        """BDI 상태 변경을 렌더러로 푸시(BDI 탭 라이브 갱신)."""
        try:
            payload = json.dumps(state, ensure_ascii=False)
        except Exception as e:
            logger.warning("bdi_update: state 직렬화 불가 — 무시: %s", e)
            return
        self._call_js(f"bdiUpdate({payload})")

    def push_js(self, fn: str, *args):
        """임의의 JS 전역 함수(window[fn])를 인자와 함께 호출(Py→JS 단방향 푸시).
        ws_gui.MivisWsGUI.push_js 와 동일 시그니처 — 학습 진행 이벤트 등 공용 푸시용.
        (allowlist 불필요: 렌더러에 window[fn] 핸들러만 있으면 됨. 선례 bdiUpdate.)"""
        try:
            argstr = ", ".join(json.dumps(a, ensure_ascii=False) for a in args)
        except Exception as e:
            logger.warning("push_js(%s): 인자 직렬화 불가 — 무시: %s", fn, e)
            return
        self._call_js(f"{fn}({argstr})")

    def start_mivis_message_streaming(self, conversation_id: str = None):
        """스트리밍 MIVIS 메시지 시작(세션별 streaming id)"""
        if not hasattr(self, "_streaming_ids"):
            self._streaming_ids = {}
        msg_id = str(uuid.uuid4())[:8]
        self._streaming_ids[conversation_id] = msg_id
        self._streaming_id = msg_id   # 하위호환(단일 세션 폴백)
        self._call_js(f"startMivisStreaming({_js_str(msg_id)}, {_js_str(conversation_id)})")

    def append_to_last_message(self, text: str, conversation_id: str = None):
        """스트리밍 청크 추가"""
        mid = getattr(self, "_streaming_ids", {}).get(conversation_id) or self._streaming_id
        if mid is None:
            return
        self._call_js(f"appendToStreaming({_js_str(mid)}, {_js_str(text)}, {_js_str(conversation_id)})")

    def finish_last_message(self, conversation_id: str = None):
        """스트리밍 완료"""
        mid = getattr(self, "_streaming_ids", {}).get(conversation_id) or self._streaming_id
        if mid is None:
            return
        self._call_js(f"finishStreaming({_js_str(mid)}, {_js_str(conversation_id)})")
        if hasattr(self, "_streaming_ids"):
            self._streaming_ids.pop(conversation_id, None)
        self._streaming_id = None

    # ─── 상태 API ─────────────────────────────────────────────────────────────

    def set_thinking(self, is_thinking: bool, conversation_id: str = None):
        """생각 중 상태(ws_gui 와 같은 서명 — 대화별 집계는 Electron 경로에만 있다)"""
        self.is_thinking = is_thinking
        val = "true" if is_thinking else "false"
        self._call_js(f"setThinking({val})")

    def set_listening(self, is_listening: bool):
        """음성 인식 상태"""
        self.is_listening = is_listening
        val = "true" if is_listening else "false"
        self._call_js(f"setListening({val})")

    def clear_conversation(self, conversation_id: str = None):
        """해당(없으면 활성) 세션 대화 초기화"""
        self._call_js(f"clearConversation({_js_str(conversation_id)})")
        # 초기화 안내 메시지(그 세션에)
        self.add_mivis_message("대화가 초기화되었습니다. 무엇을 도와드릴까요?", conversation_id)

    # ─── 콜백 등록 ────────────────────────────────────────────────────────────

    def register_callback(self, event: str, callback: Callable):
        """이벤트 콜백 등록"""
        self.callbacks[event] = callback


# ─── 유틸 ──────────────────────────────────────────────────────────────────────

def _js_str(value) -> str:
    """Python 값을 안전한 JS 리터럴로. None → null(JS), 그 외 → 문자열 리터럴.
    (멀티세션: conversation_id 가 None 이면 JS 에서 null 로 받아 활성 세션 폴백.)"""
    if value is None:
        return "null"
    return json.dumps(str(value), ensure_ascii=False)


def _safe_is_dir(p: Path) -> bool:
    """is_dir() 호출이 권한/링크 문제로 예외를 던져도 False 로 흡수."""
    try:
        return p.is_dir()
    except OSError:
        return False


def _ps_quote(s: str) -> str:
    """PowerShell 작은따옴표 리터럴로 안전하게 감싼다 ('' = 내부 ')."""
    return "'" + s.replace("'", "''") + "'"
