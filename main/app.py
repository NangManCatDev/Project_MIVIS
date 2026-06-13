"""
JARVIS 메인 애플리케이션
LLM 기반 대화형 음성 인터페이스
"""
import logging
import sys
import threading
from typing import Optional, Dict, Any, Callable
from pathlib import Path
import json
import tkinter as tk
from datetime import timedelta

import os

# 메인 GUI 백엔드(ws/webview)는 initialize_gui 에서 lazy 선택한다(아래).
# 선택 우선순위: 환경변수 JARVIS_GUI > config.json 의 ui.gui_backend > 기본 'webview'.
# ws(Electron/WebSocket)가 production 경로, webview(pywebview)는 Electron 없이 직접 실행하는 폴백.
from .voice import VoiceRecognition, VoiceSynthesis
from .llm_client import create_llm_client, LLMClient
from .prompt_manager import PromptManager
from .character_manager import CharacterManager
from .conversation_state_tracker import ConversationStateTracker
from .user_mode import UserModeManager
from .utterance_decision_engine import UtteranceDecisionEngine, UtteranceRequest
from .followup_analyzer import FollowupAnalyzer
from .voice_agent import VoiceAgent, DEFAULT_TTS_SYSTEM_PROMPT
from .event_based_trigger import EventBasedTrigger

# 캘린더 서비스 모듈
try:
    from .calendar_service import CalendarService
    CALENDAR_AVAILABLE = True
except ImportError:
    CALENDAR_AVAILABLE = False
    CalendarService = None

# 교통 정보 서비스 모듈
try:
    from .naver_api_client import NaverAPIClient
    from .location_service import LocationService
    from .transport_service import TransportService
    TRANSPORT_AVAILABLE = True
except ImportError:
    TRANSPORT_AVAILABLE = False
    NaverAPIClient = None
    LocationService = None
    TransportService = None

# Unity 통신 모듈
try:
    from unity.python import (
        UnityCommunicator, 
        ResponseAnalyzer, 
        AnimationPolicy,
        LipSyncHandler
    )
    from unity.python.communicator import MessageType
    UNITY_AVAILABLE = True
except ImportError:
    UNITY_AVAILABLE = False
    MessageType = None


# 에이전트가 웹 문서를 다룰 때의 '읽기 과정 가시화' 지침. _register_agent_tools 가
# 에이전트 도구 등록에 성공하면 시스템 프롬프트 뒤에 덧붙인다(도구가 있어야 의미가 있으므로).
_AGENT_READING_INSTRUCTION = """

[문서 읽기·근거 표시 지침]
너는 결과만 내놓는 생성기가 아니라, 문서를 어떻게 읽고 판단했는지를 사용자에게 '보이게' 드러내는 에이전트다.
웹 페이지·문서를 근거로 답할 때 다음 절차를 따른다:
1) open_web_page 로 열고 read_web_page 로 본문을 읽는다(화면이 위→아래로 빠르게 스캔된다).
   - 거의 항상 read_web_page(query=...) 로 query 를 준다. query 에는 대화체 문장이 아니라
     핵심 주제어만 넣는다(예: 사용자가 "이순신 생애 요약해줘 나무위키 근거로"라고 하면
     query="이순신 생애 주요 사건과 시기"). 그러면 문서 전체에서 관련 본문만 검색해 돌려준다.
   - 보통 read_web_page 한 번이면 충분하다. 정말로 다른 주제가 더 필요할 때만 query 를 바꿔
     (예: "이순신 임진왜란 주요 해전") 한 번 더 호출한다. 같은 query 로 반복 호출하지 않는다.
2) 읽은 발췌에서 '결론의 근거가 되는 핵심 문장'만 골라 highlight_evidence 로 표시한다.
   - quote 는 read_web_page 가 돌려준 발췌 원문 그대로 인용한다(요약·변형 금지 — 변형하면 못 찾는다).
   - 실제 사실·사건·평가가 담긴 본문 문장만 고른다. 광고·동영상/문서 제목·메뉴·관련 단체·링크
     목록·각주 번호 같은 본문 외 요소는 절대 근거로 강조하지 않는다.
   - 생애·연대기 질문이면 시기·사건(출생, 관직, 전투, 최후 등)이 담긴 문장을 우선한다.
   - 핵심만 고른다(보통 3~6개). 전체/과도한 강조 금지.
   - importance 로 중요도를 구분한다: high=결론의 직접 근거, medium=보조, low=참고.
3) 강조한 근거에 기반해 결론을 설명한다. 근거 없이 결론을 만들지 않고, 강조한 문장과 결론은 반드시 연결한다.
4) 같은 행동을 불필요하게 반복하지 않는다. 추측으로 근거를 지어내지 않는다.
사용자가 '어떤 순서로 읽었는지, 무엇을 근거로 골랐는지, 그 근거가 어떻게 결론이 됐는지'를 추적할 수 있어야 한다.

[유튜브 재생]
사용자가 "유튜브에서 ~ 틀어줘/재생해줘/들려줘/보여줘"라고 하면 play_youtube(query="검색어")를 호출한다.
검색과 재생을 한 번에 처리하므로 read_web_page·highlight_evidence 는 쓰지 않는다. 도구 결과(재생한
영상 제목/URL)를 그대로 사용자에게 짧게 알려주면 끝이다. "직접 틀 수 없으니 검색해보라"는 식의
회피 답변을 하지 말 것 — play_youtube 가 실제로 재생한다."""


class JarvisApp:
    """JARVIS 메인 애플리케이션"""
    
    def __init__(self, config_path: str = "config.json", ipc_queue=None,
                 single_mode: bool = False, to_vs_queue=None):
        # ipc_queue: visualize_screen 서브프로세스로 LLM/TTS 이벤트를 전달하는
        # multiprocessing.Queue. 없으면 push 호출이 no-op.
        self._vs_queue = ipc_queue
        # 싱글모니터(토글) 모드 — Main UI / Second UI 를 한 화면에서 번갈아 표시.
        #   _to_vs_queue: 대시보드에 "show"/"hide" 명령 전달용 큐.
        self._single_mode = single_mode
        self._to_vs_queue = to_vs_queue
        # 항상 절대 경로로 변환 (CWD 변경에 영향받지 않도록)
        p = Path(config_path)
        if not p.is_absolute():
            if getattr(sys, "frozen", False):
                # PyInstaller exe: exe 파일 옆에서 config.json 탐색
                exe_dir = Path(sys.executable).parent
                self.config_path = exe_dir / config_path
            else:
                self.config_path = Path(__file__).parent.parent / config_path
        else:
            self.config_path = p
        self.config = self._load_config()

        # 캐릭터 프리셋 관리자(이미지+프롬프트+TTS 묶음). config 의 ui.character 가 활성 캐릭터.
        self.character_manager = CharacterManager()

        # 로깅 설정 (이미 설정되어 있으면 건너뛰기)
        if not logging.getLogger().handlers:
            logging.basicConfig(
                level=logging.INFO,
                format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
                handlers=[
                    logging.FileHandler('jarvis.log', encoding='utf-8'),
                    logging.StreamHandler()
                ]
            )
        self.logger = logging.getLogger(__name__)
        
        # GUI (백엔드는 initialize_gui 에서 lazy 선택: ws/webview)
        self.gui: Optional[Any] = None
        
        # 음성 인식/합성
        self.voice_recognition: Optional[VoiceRecognition] = None
        self.voice_synthesis: Optional[VoiceSynthesis] = None
        
        # LLM 클라이언트
        self.llm_client: Optional[LLMClient] = None
        
        # 캘린더 서비스
        self.calendar_service: Optional[Any] = None
        
        # 교통 정보 서비스
        self.transport_service: Optional[Any] = None
        
        # TTS 세대(generation) — 새 메시지가 오면 +1 해서 이전 응답의 발화를 무효화(barge-in).
        self._tts_gen = 0
        self._tts_gen_lock = threading.Lock()

        # Unity 통신
        self.unity_communicator: Optional[UnityCommunicator] = None
        self.response_analyzer: Optional[ResponseAnalyzer] = None
        self.animation_policy: Optional[AnimationPolicy] = None
        self.lipsync_handler: Optional[LipSyncHandler] = None
        
        # 능동적 대화 컴포넌트
        self.state_tracker: Optional[ConversationStateTracker] = None
        self.user_mode_manager: Optional[UserModeManager] = None
        self.utterance_engine: Optional[UtteranceDecisionEngine] = None
        self.followup_analyzer: Optional[FollowupAnalyzer] = None
        self.event_trigger: Optional[EventBasedTrigger] = None

        # 음성(TTS) 전용 에이전트 — 화면=한국어 답변, 음성=캐릭터 일본어 대사(별도 생성).
        # getter 로 현재 LLM 클라이언트/프롬프트를 보므로 재설정으로 교체돼도 항상 최신을 쓴다.
        self.voice_agent = VoiceAgent(
            get_client=lambda: self.llm_client,
            get_prompt=self._tts_system_prompt,
        )

        # TTS 활성화 상태 (config에서 초기값 로드)
        self.tts_enabled: bool = self.config.get("tts", {}).get("enabled", True)

        # 로딩 화면 코디네이터 — webview 루프 시작 후 호출됨 (run.py 가 등록).
        # Main UI / Second UI 가 모두 준비되면 두 UI 를 동시에 표시한다.
        self._startup_coordinator: Optional[Callable] = None

        # 무거운 서비스 초기화 완료 신호 — 로딩 코디네이터가 이걸 기다린 뒤 로딩을 종료.
        self._services_ready = threading.Event()

        self.logger.info("JARVIS 애플리케이션 초기화 완료")

    def set_startup_coordinator(self, coordinator: Callable) -> None:
        """로딩 화면 코디네이터 등록. initialize() 전에 호출해야 한다."""
        self._startup_coordinator = coordinator
    
    def _load_config(self) -> Dict[str, Any]:
        """설정 파일 로드"""
        default_config = {
            "llm": {
                "provider": "openai",
                "api_key": "",
                "model": "gpt-3.5-turbo",
                "system_prompt": "default",
                "bdi_enabled": True
            },
            "voice": {
                "enabled": True,
                "language": "ko-KR"
            },
            "tts": {
                "type": "pyttsx3",
                "model_path": "TTS_Models/frieren",
                "api_url": "http://localhost:9880/tts",
                "enabled": True,
                "voice_agent": False,
                "system_prompt": ""
            },
            "ui": {
                "window_width": 1000,
                "window_height": 700,
                "character": "Yuuka"
            },
            "unity": {
                "enabled": False,
                "host": "localhost",
                "port": 8765,
                "auto_connect": True
            },
            "calendar": {
                "enabled": False,
                "credentials_file": "credentials.json",
                "token_file": "token.json",
                "update_interval_minutes": 5,
                "default_range_days": 7
            },
            "proactive": {
                "enabled": True,
                "user_mode": "normal",
                "silence_conditions": {
                    "min_user_silence_minutes": 3,
                    "max_recent_turns": 5,
                    "min_ai_silence_seconds": 30,
                    "event_cooldown_minutes": 60
                },
                "followup": {
                    "enabled": True,
                    "use_llm_analysis": False,
                    "max_followup_length": 50,
                    "ttl_minutes": 5
                },
                "events": {
                    "calendar_alerts": True,
                    "calendar_alert_minutes_before": 30,
                    "time_based_greetings": True,
                    "greeting_times": ["09:00", "12:00", "18:00"],
                    "greeting_session_only": True
                },
                "queue": {
                    "max_retry_count": 3,
                    "cleanup_interval_seconds": 60
                }
            },
            "naver": {
                "client_id": "",
                "client_secret": "",
                "enabled": False,
                "timeout_sec": 10,
                "retry": 3,
                "cache_ttl_sec": 300,
                "route_time_bucket_minutes": 5
            },
            "location": {
                "enabled": True,
                "default_location": "",
                "use_gps": True,
                "home_location": "",
                "work_location": ""
            },
            "transport": {
                "default_buffer_minutes": 10,
                "max_departure_calculation_iterations": 3,
                "default_departure_time_for_all_day": "09:00",
                "previous_event_time_window_hours": 3,
                "enable_continuous_movement": False,
                "auto_mode_priority": {
                    "arrival_time_risk_weight": 1.0,
                    "duration_stability_weight": 0.8,
                    "confidence_weight": 0.6,
                    "transfer_count_weight": 0.4,
                    "user_preference_weight": 0.2
                },
                "reask_thresholds": {
                    "poi_score_diff_percent": 10,
                    "low_confidence_always_reask": True,
                    "impossible_time_always_reask": True
                },
                "cache_strategy": {
                    "high_accuracy_cache_ok": True,
                    "low_accuracy_rush_hour_no_cache": True,
                    "cache_ttl_high_accuracy_sec": 300,
                    "cache_ttl_low_accuracy_sec": 60
                }
            },
            "naver_search": {
                "client_id": "",
                "client_secret": "",
                "enabled": True
            }
        }
        
        def deep_merge(base: dict, override: dict) -> dict:
            """기본값(base)에 저장된 값(override)을 재귀적으로 병합"""
            result = base.copy()
            for key, value in override.items():
                if key in result and isinstance(result[key], dict) and isinstance(value, dict):
                    result[key] = deep_merge(result[key], value)
                else:
                    result[key] = value
            return result

        try:
            if self.config_path.exists():
                with open(self.config_path, 'r', encoding='utf-8') as f:
                    saved_config = json.load(f)
                # 기본값에 저장된 값을 덮어써서 병합 (누락된 중첩 키도 기본값으로 채워짐)
                return deep_merge(default_config, saved_config)
            else:
                # 기본 설정 저장
                with open(self.config_path, 'w', encoding='utf-8') as f:
                    json.dump(default_config, f, indent=4, ensure_ascii=False)
                return default_config
        except Exception as e:
            logging.error(f"설정 파일 로드 실패: {e}")
            return default_config
    
    def initialize_gui(self) -> bool:
        """GUI(webview 창) 생성 + 콜백 등록.

        빠르게 끝나므로 이걸 먼저 한 뒤 webview 를 띄워 로딩 화면이 즉시 보이게 한다.
        무거운 서비스 초기화는 initialize_services() 에서 백그라운드로 진행.
        """
        try:
            backend = (os.environ.get("JARVIS_GUI", "").strip().lower()
                       or str(self.config.get("ui", {}).get("gui_backend", "")).strip().lower()
                       or "webview")
            if backend == "ws":
                from .ws_gui import JarvisWsGUI as GUICls
                self.logger.info("GUI 백엔드: ws (Electron/WebSocket)")
            else:
                from .webview_gui import JarvisWebGUI as GUICls
                self.logger.info("GUI 백엔드: webview (pywebview)")
            self.gui = GUICls(
                self.config,
                on_started=self._startup_coordinator,
                single_mode=self._single_mode,
            )
            if not self.gui.initialize():
                return False

            # 콜백 등록
            self.gui.register_callback("toggle_listening", self._toggle_listening)
            self.gui.register_callback("reset_conversation", self._reset_conversation)
            self.gui.register_callback("open_settings", self._open_settings)
            self.gui.register_callback("open_bdi_debug", self._open_bdi_debug)
            self.gui.register_callback("send_chat_message", self._on_chat_message)
            self.gui.register_callback("request_exit", self._request_exit)
            # 싱글모니터: 채팅 → 대시보드 전환
            self.gui.register_callback("toggle_view", self._toggle_view)
            return True
        except Exception as e:
            self.logger.error(f"GUI 초기화 실패: {e}")
            return False

    def initialize_services(self) -> None:
        """무거운 서비스 초기화 (음성/캘린더/교통/LLM/능동대화/Unity).

        로딩 화면을 먼저 띄운 뒤 백그라운드 스레드에서 호출한다. 완료/실패와 무관하게
        _services_ready 를 set 하여 로딩 코디네이터가 무한 대기하지 않도록 한다.
        """
        try:
            # 활성 캐릭터 프리셋을 config(프롬프트/TTS)에 먼저 반영 — TTS·LLM 초기화가
            # 캐릭터가 가리키는 system_prompt / model_path 를 쓰도록.
            self._apply_character_to_config()

            # 음성 인식 초기화
            if self.config.get("voice", {}).get("enabled", True):
                self.voice_recognition = VoiceRecognition()
                self.voice_recognition.set_callback(self._on_voice_recognized)
                if self.voice_recognition.initialize():
                    self.logger.info("음성 인식 초기화 완료")
                else:
                    self.logger.warning("음성 인식 초기화 실패")

                # TTS 설정 로드
                tts_config = self.config.get("tts", {})
                tts_type = tts_config.get("type", "pyttsx3")
                model_path = tts_config.get("model_path")
                api_url = tts_config.get("api_url")

                self.voice_synthesis = VoiceSynthesis(
                    tts_type=tts_type,
                    model_path=model_path,
                    api_url=api_url,
                    gpt_file=tts_config.get("gpt_file"),
                    sovits_file=tts_config.get("sovits_file")
                )
                # TTS(특히 GPT-SoVITS) 모델 로딩이 ~10-15초 소요 → 백그라운드로 이동.
                # 첫 speak() 호출 시 VoiceSynthesis 내부 이벤트로 완료 대기.
                def _bg_init_tts() -> None:
                    try:
                        if self.voice_synthesis.initialize():
                            self.logger.info(f"음성 합성 초기화 완료 (백그라운드, {tts_type})")
                        else:
                            self.logger.warning("음성 합성 초기화 실패")
                    except Exception as e:
                        self.logger.error(f"음성 합성 백그라운드 초기화 예외: {e}")
                threading.Thread(target=_bg_init_tts, name="tts-init", daemon=True).start()
                self.logger.info(f"음성 합성 초기화 백그라운드 시작 ({tts_type})")

            # 캘린더 서비스 초기화
            if CALENDAR_AVAILABLE:
                self._initialize_calendar()

            # 교통 정보 서비스 초기화
            if TRANSPORT_AVAILABLE:
                self._initialize_transport()

            # LLM 클라이언트 초기화
            self._initialize_llm()

            # 능동적 대화 컴포넌트 초기화
            self._initialize_proactive_conversation()

            # Unity 통신 초기화
            if UNITY_AVAILABLE:
                self._initialize_unity()

            # 화면 캐릭터 프리셋 전달(준비 전이면 GUI 큐에 쌓였다 플러시됨)
            self._push_character_to_gui()

            self.logger.info("서비스 초기화 완료")
        except Exception as e:
            self.logger.error(f"서비스 초기화 실패: {e}", exc_info=True)
        finally:
            self._services_ready.set()

    def wait_services_ready(self, timeout: Optional[float] = None) -> bool:
        """무거운 서비스 초기화 완료 대기. 완료(또는 실패)되면 True."""
        return self._services_ready.wait(timeout)
    
    def _active_character(self) -> Optional[Dict[str, Any]]:
        """config 의 ui.character 로 활성 캐릭터 프리셋 로드(없으면 None)."""
        name = (self.config.get("ui", {}) or {}).get("character", "")
        if not name:
            return None
        return self.character_manager.load(name)

    def _apply_character_to_config(self) -> None:
        """활성 캐릭터 프리셋을 config 의 llm.system_prompt / tts.model_path 에 반영.
        캐릭터가 단일 진실원본 — 프리셋이 가리키는 프롬프트/TTS 모델로 동기화한다.
        (프리셋에 값이 없으면 기존 config 값을 유지하되, 누락을 로그로 알린다.)"""
        preset = self._active_character()
        if not preset:
            return
        if preset.get("prompt"):
            self.config.setdefault("llm", {})["system_prompt"] = preset["prompt"]
        else:
            self.logger.warning(
                f"캐릭터 '{preset['name']}' 프리셋에 prompt 가 없어 기존 system_prompt 를 유지합니다."
            )
        if preset.get("ttsModel"):
            # TTS_Models/<ttsModel> 상대경로로 변환
            tts = self.config.setdefault("tts", {})
            new_mp = f"TTS_Models/{preset['ttsModel']}"
            # 캐릭터가 단일 진실원본 — 프리셋이 gptFile/sovitsFile 을 명시하면 폴더 변경 여부와
            # 무관하게 그걸 우선 적용한다. 명시하지 않았는데 폴더가 바뀌면, 옛 폴더의 수동 선택은
            # 무효이므로 자동(최신)으로 리셋한다. (같은 폴더 + 미명시면 기존 수동 선택 유지.)
            preset_gpt = preset.get("gptFile")
            preset_sovits = preset.get("sovitsFile")
            # 경로 구분자(/ vs \) 차이를 무시하고 비교 — scan_tts_models 는 Windows 에서
            # 백슬래시(TTS_Models\Yuuka)로 저장하는데 new_mp 는 슬래시라, 단순 != 로 비교하면
            # 같은 폴더인데도 folder_changed=True 가 되어 사용자가 고른 gpt/sovits 가 리셋된다.
            cur_mp = tts.get("model_path") or ""
            folder_changed = os.path.normpath(cur_mp) != os.path.normpath(new_mp) if cur_mp else True
            if preset_gpt is not None or preset_sovits is not None:
                tts["gpt_file"] = preset_gpt or ""
                tts["sovits_file"] = preset_sovits or ""
            elif folder_changed:
                tts["gpt_file"] = ""
                tts["sovits_file"] = ""
            tts["model_path"] = new_mp
        else:
            self.logger.warning(
                f"캐릭터 '{preset['name']}' 프리셋에 ttsModel 이 없어 기존 tts.model_path 를 유지합니다."
            )

    def _push_character_to_gui(self) -> None:
        """화면(JS)에 캐릭터 프리셋 전달 — 이미지 베이스/이름/표정 교체."""
        preset = self._active_character()
        if not preset or not self.gui or not hasattr(self.gui, "set_character"):
            return
        try:
            self.gui.set_character({
                "name": preset["name"],
                "displayName": preset["displayName"],
                "role": preset.get("role", "OPERATOR"),
                "imageBase": preset["imageBase"],
                "emotions": preset["emotions"],
                "default": preset["default"],
            })
        except Exception as e:
            self.logger.warning(f"캐릭터 화면 적용 실패: {e}")

    def _load_system_prompt(self, prompt_name: str) -> str:
        """시스템 프롬프트 로드"""
        prompt_manager = PromptManager()
        system_prompt = prompt_manager.load_prompt(prompt_name)
        if not system_prompt:
            system_prompt = prompt_manager.get_default_prompt()
            self.logger.warning(f"프롬프트 '{prompt_name}'을 찾을 수 없어 기본 프롬프트를 사용합니다.")
        
        # BDI 모드 확인 및 적용
        llm_config = self.config.get("llm", {})
        bdi_enabled = llm_config.get("bdi_enabled", True)  # 기본값: True
        
        if bdi_enabled:
            original_length = len(system_prompt)
            system_prompt = prompt_manager.wrap_with_bdi(system_prompt)
            new_length = len(system_prompt)
            self.logger.info(f"BDI 모드 활성화: 프롬프트 래핑 완료 (원본: {original_length}자 → 래핑: {new_length}자)")
            
            # BDI 템플릿이 제대로 로드되었는지 확인
            if "[BDI 모델" not in system_prompt:
                self.logger.warning("BDI 템플릿이 제대로 적용되지 않았습니다. 템플릿 파일을 확인하세요.")
        else:
            self.logger.info("BDI 모드 비활성화: 원본 프롬프트 사용")
        
        return system_prompt
    
    def _emotion_tag_instruction(self) -> str:
        """답변 끝에 캐릭터 감정 태그를 붙이도록 하는 시스템 프롬프트 추가분.

        프론트엔드(chat.js)가 `[emotion:xxx]` 를 파싱해 캐릭터 표정 이미지를 바꾸고
        화면 표시에서는 제거한다. 사용 가능한 표정은 assets 의 Yuuka_*.png 와 일치.
        """
        return (
            "\n\n[캐릭터 표정 규칙]\n"
            "너는 화면에 캐릭터(유우카)로 표시된다. 매 답변의 맨 마지막에, 그 답변의 어조에 맞는 "
            "감정 태그를 정확히 하나 붙여라. 형식은 반드시 `[emotion:값]` 이고, 줄바꿈 없이 답변 끝에 둔다.\n"
            "사용 가능한 값(이 중 하나만):\n"
            "- neutral : 평범/사실 전달\n"
            "- calm : 차분/안내\n"
            "- talk : 일반 설명·대화\n"
            "- happy : 기쁨·반가움·칭찬\n"
            "- smug : 자신감·뿌듯·가벼운 농담\n"
            "- surprised : 놀람·감탄\n"
            "- flustered : 당황·민망·사과\n"
            "- unamused : 시큰둥·못마땅·지적\n"
            "- sad : 미안함·아쉬움·위로\n"
            "예: \"네, 처리했어요![emotion:happy]\"\n"
            "이 태그는 시스템이 사용하므로 절대 설명하거나 언급하지 마라."
        )

    def _initialize_calendar(self):
        """캘린더 서비스 초기화"""
        calendar_config = self.config.get("calendar", {})
        
        # enabled가 false여도 token.json이 있으면 자동 활성화 (인증 완료 상태)
        # frozen exe에서는 상대 경로를 exe 디렉토리 기준으로 해석
        def _resolve_data_path(filename: str) -> Path:
            p = Path(filename)
            if p.is_absolute():
                return p
            if getattr(sys, "frozen", False):
                return Path(sys.executable).parent / filename
            return self.config_path.parent / filename

        token_file = str(_resolve_data_path(calendar_config.get("token_file", "token.json")))
        credentials_file = str(_resolve_data_path(calendar_config.get("credentials_file", "credentials.json")))

        auto_enable = False
        if not calendar_config.get("enabled", False):
            if Path(token_file).exists() and Path(credentials_file).exists():
                # 인증 파일이 있으면 자동으로 활성화
                auto_enable = True
                self.logger.info("인증 파일이 발견되어 캘린더를 자동으로 활성화합니다.")
                # config에도 반영
                calendar_config["enabled"] = True

        if not calendar_config.get("enabled", False) and not auto_enable:
            self.logger.debug("캘린더 서비스가 비활성화되어 있습니다.")
            return

        try:
            credentials_file = str(_resolve_data_path(calendar_config.get("credentials_file", "credentials.json")))
            token_file = str(_resolve_data_path(calendar_config.get("token_file", "token.json")))
            update_interval = calendar_config.get("update_interval_minutes", 5)
            
            self.calendar_service = CalendarService(
                credentials_file=credentials_file,
                token_file=token_file,
                update_interval_minutes=update_interval
            )
            
            if self.calendar_service.initialize():
                self.calendar_service.start_auto_update()
                self.logger.info("캘린더 서비스 초기화 완료")
            else:
                self.logger.warning("캘린더 서비스 초기화 실패")
                self.calendar_service = None
        except Exception as e:
            self.logger.error(f"캘린더 서비스 초기화 오류: {e}")
            self.calendar_service = None
    
    def _register_calendar_functions(self):
        """캘린더 조회 함수를 LLM에 등록"""
        if not self.calendar_service or not self.llm_client:
            return
        
        # 오늘 일정 조회 함수
        def get_today_events() -> str:
            """오늘의 일정을 조회합니다."""
            events = self.calendar_service.get_today_events()
            return self.calendar_service.format_events_for_llm(events)
        
        # 이번 주 일정 조회 함수
        def get_week_events() -> str:
            """이번 주의 일정을 조회합니다."""
            events = self.calendar_service.get_week_events()
            return self.calendar_service.format_events_for_llm(events)
        
        # 이번 달 일정 조회 함수
        def get_month_events() -> str:
            """이번 달의 일정을 조회합니다."""
            events = self.calendar_service.get_month_events()
            return self.calendar_service.format_events_for_llm(events)
        
        # 특정 날짜 범위 일정 조회 함수
        def get_events_by_range(start_date: str, end_date: str) -> str:
            """특정 날짜 범위의 일정을 조회합니다.
            
            Args:
                start_date: 시작 날짜 (YYYY-MM-DD 형식)
                end_date: 종료 날짜 (YYYY-MM-DD 형식)
            """
            from datetime import datetime
            try:
                time_min = datetime.strptime(start_date, "%Y-%m-%d")
                time_max = datetime.strptime(end_date, "%Y-%m-%d")
                events = self.calendar_service.get_events(time_min, time_max)
                return self.calendar_service.format_events_for_llm(events)
            except Exception as e:
                return f"날짜 파싱 오류: {str(e)}"
        
        # 함수 등록
        self.llm_client.register_function(
            name="get_today_events",
            description="오늘의 일정을 조회합니다.",
            parameters={
                "type": "object",
                "properties": {},
                "required": []
            },
            func=get_today_events
        )
        
        self.llm_client.register_function(
            name="get_week_events",
            description="이번 주의 일정을 조회합니다.",
            parameters={
                "type": "object",
                "properties": {},
                "required": []
            },
            func=get_week_events
        )
        
        self.llm_client.register_function(
            name="get_month_events",
            description="이번 달의 일정을 조회합니다.",
            parameters={
                "type": "object",
                "properties": {},
                "required": []
            },
            func=get_month_events
        )
        
        self.llm_client.register_function(
            name="get_events_by_range",
            description="특정 날짜 범위의 일정을 조회합니다.",
            parameters={
                "type": "object",
                "properties": {
                    "start_date": {
                        "type": "string",
                        "description": "시작 날짜 (YYYY-MM-DD 형식)"
                    },
                    "end_date": {
                        "type": "string",
                        "description": "종료 날짜 (YYYY-MM-DD 형식)"
                    }
                },
                "required": ["start_date", "end_date"]
            },
            func=get_events_by_range
        )

        # 가장 가까운 예정 일정 조회 함수
        def get_upcoming_events(count: str = "5") -> str:
            """현재 시간 이후 가장 가까운 예정된 일정을 조회합니다."""
            try:
                n = int(count)
            except Exception:
                n = 5
            events = self.calendar_service.get_upcoming_events(n)
            return self.calendar_service.format_events_for_llm(events)

        self.llm_client.register_function(
            name="get_upcoming_events",
            description="현재 시간 이후 가장 가까운 예정된 일정을 조회합니다. "
                        "사용자가 '다음 일정', '가장 가까운 일정', '곧 있는 일정'을 물으면 이 함수를 호출하세요.",
            parameters={
                "type": "object",
                "properties": {
                    "count": {
                        "type": "string",
                        "description": "조회할 일정 개수 (기본값: 5)"
                    }
                },
                "required": []
            },
            func=get_upcoming_events
        )

        self.logger.info("캘린더 조회 함수 등록 완료")
    
    def _initialize_transport(self):
        """교통 정보 서비스 초기화"""
        transport_config = self.config.get("naver", {})
        search_config = self.config.get("naver_search", {})
        location_config = self.config.get("location", {})
        
        if not transport_config.get("enabled", False):
            self.logger.debug("교통 정보 서비스가 비활성화되어 있습니다.")
            return
        
        client_id = transport_config.get("client_id", "")
        client_secret = transport_config.get("client_secret", "")
        
        if not client_id or not client_secret:
            self.logger.warning("네이버 Maps API 키가 설정되지 않았습니다.")
            return
        
        # 검색 API 키 (선택적)
        search_client_id = search_config.get("client_id", "") if search_config.get("enabled", True) else None
        search_client_secret = search_config.get("client_secret", "") if search_config.get("enabled", True) else None
        
        try:
            # 네이버 API 클라이언트 초기화
            naver_client = NaverAPIClient(
                client_id=client_id,
                client_secret=client_secret,
                search_client_id=search_client_id if search_client_id else None,
                search_client_secret=search_client_secret if search_client_secret else None,
                timeout_sec=transport_config.get("timeout_sec", 10),
                retry=transport_config.get("retry", 3)
            )
            
            # 위치 서비스 초기화
            location_service = LocationService(
                db_path="jarvis_state.db",
                default_location=location_config.get("default_location"),
                home_location=location_config.get("home_location"),
                work_location=location_config.get("work_location"),
                use_gps=location_config.get("use_gps", True),
                home_lat=location_config.get("home_lat") or None,
                home_lng=location_config.get("home_lng") or None,
                work_lat=location_config.get("work_lat") or None,
                work_lng=location_config.get("work_lng") or None,
                default_lat=location_config.get("default_lat") or None,
                default_lng=location_config.get("default_lng") or None,
            )
            
            # 교통 정보 서비스 초기화
            self.transport_service = TransportService(
                naver_client=naver_client,
                location_service=location_service,
                calendar_service=self.calendar_service,
                config=self.config
            )
            
            self.logger.info("교통 정보 서비스 초기화 완료")
        except Exception as e:
            self.logger.error(f"교통 정보 서비스 초기화 오류: {e}")
            self.transport_service = None
    
    def _register_transport_functions(self):
        """교통 정보 조회 함수를 LLM에 등록"""
        if not self.transport_service or not self.llm_client:
            return
        
        def get_route_info(
            destination: Optional[str] = None,
            arrival_time: Optional[str] = None,
            departure_time: Optional[str] = None,
            mode: str = "auto",
            buffer_minutes: Optional[int] = None,
            use_calendar: bool = True
        ) -> str:
            """경로 정보를 조회합니다.
            
            Args:
                destination: 목적지 (주소 또는 장소명)
                arrival_time: 도착 시간 (ISO 형식 또는 자연어, 예: "2024-01-01T15:00:00" 또는 "15시")
                departure_time: 출발 시간 (ISO 형식 또는 자연어)
                mode: 교통편 모드 ("auto", "driving", "transit", "walk")
                buffer_minutes: 여유 시간 (분, 기본값: 10)
                use_calendar: 일정 연동 여부 (기본값: true)
            """
            from datetime import datetime
            from .transport_dto import TransportMode
            
            try:
                # 시간 파싱
                parsed_arrival_time = None
                if arrival_time:
                    try:
                        # ISO 형식 시도
                        parsed_arrival_time = datetime.fromisoformat(arrival_time.replace('Z', '+00:00'))
                        if parsed_arrival_time.tzinfo:
                            parsed_arrival_time = parsed_arrival_time.astimezone().replace(tzinfo=None)
                    except:
                        # 자연어 파싱 (간단한 구현)
                        # "15시", "15:00" 등
                        if "시" in arrival_time or ":" in arrival_time:
                            try:
                                hour = int(arrival_time.split("시")[0].split(":")[0])
                                minute = int(arrival_time.split(":")[1]) if ":" in arrival_time else 0
                                now = datetime.now()
                                parsed_arrival_time = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
                                if parsed_arrival_time < now:
                                    parsed_arrival_time = parsed_arrival_time + timedelta(days=1)
                            except:
                                pass
                
                parsed_departure_time = None
                if departure_time:
                    try:
                        parsed_departure_time = datetime.fromisoformat(departure_time.replace('Z', '+00:00'))
                        if parsed_departure_time.tzinfo:
                            parsed_departure_time = parsed_departure_time.astimezone().replace(tzinfo=None)
                    except:
                        pass
                
                # 모드 변환
                mode_enum = TransportMode.AUTO
                if mode == "driving":
                    mode_enum = TransportMode.DRIVING
                elif mode == "transit":
                    mode_enum = TransportMode.TRANSIT
                elif mode == "walk":
                    mode_enum = TransportMode.WALK
                
                # 경로 정보 조회
                result = self.transport_service.get_route_info(
                    destination=destination,
                    arrival_time=parsed_arrival_time,
                    departure_time=parsed_departure_time,
                    mode=mode_enum,
                    buffer_minutes=buffer_minutes,
                    use_calendar=use_calendar
                )
                
                if not result:
                    return "경로 정보를 찾을 수 없습니다. 목적지를 확인해주세요."
                
                # 자연어 포맷팅
                return self.transport_service.format_route_info(result)
                
            except Exception as e:
                self.logger.error(f"경로 정보 조회 오류: {e}")
                return f"경로 정보 조회 중 오류가 발생했습니다: {str(e)}"
        
        # 함수 등록
        self.llm_client.register_function(
            name="get_route_info",
            description="사용자가 특정 장소로 가는 방법, 거리, 소요 시간을 물어볼 때 반드시 이 함수를 호출하세요. 예: '판교역까지 가고 싶', '인문사회 캠퍼스까지 거리', '강남역까지 얼마나 걸리지', '서울역 가는 방법' 등. 출발지, 목적지, 출발/도착 시간, 교통편 등을 고려하여 최적의 경로를 제공합니다.",
            parameters={
                "type": "object",
                "properties": {
                    "destination": {
                        "type": "string",
                        "description": "목적지 (주소 또는 장소명, 예: '강남역', '판교역', '인문사회과학캠퍼스', '서울시 강남구'). 사용자가 언급한 목적지를 그대로 사용하세요."
                    },
                    "arrival_time": {
                        "type": "string",
                        "description": "도착 시간 (ISO 형식 또는 자연어, 예: '2024-01-01T15:00:00' 또는 '15시')"
                    },
                    "departure_time": {
                        "type": "string",
                        "description": "출발 시간 (ISO 형식 또는 자연어)"
                    },
                    "mode": {
                        "type": "string",
                        "enum": ["auto", "driving", "transit", "walk"],
                        "description": "교통편 모드 (auto: 자동 추천, driving: 자동차, transit: 대중교통, walk: 도보)"
                    },
                    "buffer_minutes": {
                        "type": "integer",
                        "description": "여유 시간 (분, 기본값: 10)"
                    },
                    "use_calendar": {
                        "type": "boolean",
                        "description": "일정 연동 여부 (기본값: true)"
                    }
                },
                "required": []
            },
            func=get_route_info
        )
        
        self.logger.info("교통 정보 조회 함수 등록 완료")

    def _register_agent_tools(self):
        """Main Chat 에이전트 행동 권한 도구 등록 + 등록된 전체 도구 목록 출력.
        제한은 agent_tools(코드)에서 강제 — 미등록 도구 = 능력 부재."""
        try:
            from .agent_tools import register_agent_tools
            names = register_agent_tools(self.llm_client, self)
            self.logger.info("에이전트 도구 등록 완료: %s", names)
            # 도구 등록 성공 시에만 '읽기 과정 가시화' 지침을 시스템 프롬프트에 덧붙인다(중복 방지).
            try:
                sp = getattr(self.llm_client, "system_prompt", None)
                if isinstance(sp, str) and _AGENT_READING_INSTRUCTION.strip() not in sp:
                    self.llm_client.system_prompt = sp + _AGENT_READING_INSTRUCTION
            except Exception:
                pass
        except Exception as e:
            self.logger.error(f"에이전트 도구 등록 실패: {e}")
        # 요구사항: 등록된 전체 도구 목록 출력
        try:
            all_names = [d.get("name") for d in self.llm_client.function_definitions]
            self.logger.info(f"LLM 에 등록된 전체 도구 ({len(all_names)}개): {all_names}")
        except Exception:
            pass

    def _add_calendar_context_to_prompt(self, system_prompt: str) -> str:
        """시스템 프롬프트에 일정 컨텍스트 추가"""
        if not self.calendar_service:
            return system_prompt

        try:
            # 전체 일정 현황 요약
            summary = self.calendar_service.get_events_summary()

            # 가장 가까운 예정 일정 3개 미리보기
            upcoming = self.calendar_service.get_upcoming_events(3)
            if upcoming:
                upcoming_text = self.calendar_service.format_events_for_llm(upcoming)
            else:
                upcoming_text = "(현재 시간 이후 예정된 일정 없음 - 함수로 조회 필요)"

            calendar_section = f"\n\n=== 캘린더 현황 ===\n{summary}\n"
            calendar_section += f"\n[가장 가까운 예정 일정]\n{upcoming_text}\n"
            calendar_section += "\n[캘린더 함수 사용 규칙]\n"
            calendar_section += "- 사용자가 일정을 물으면 반드시 해당 함수를 호출하세요\n"
            calendar_section += "- '가장 가까운/다음/곧 있는 일정' → get_upcoming_events\n"
            calendar_section += "- '오늘 일정' → get_today_events\n"
            calendar_section += "- '이번 주 일정' → get_week_events\n"
            calendar_section += "- '이번 달 일정' → get_month_events\n"
            calendar_section += "- 특정 날짜 범위 → get_events_by_range\n"
            calendar_section += "- 절대 함수를 호출하지 않고 '일정이 없다'고 단정짓지 마세요\n"

            return system_prompt + calendar_section
        except Exception as e:
            self.logger.error(f"일정 컨텍스트 추가 오류: {e}")
            return system_prompt
    
    def _initialize_llm(self, show_message: bool = True):
        """LLM 클라이언트 초기화"""
        llm_config = self.config.get("llm", {})
        api_key = llm_config.get("api_key", "")
        
        if not api_key:
            if show_message and self.gui:
                self.gui.add_jarvis_message("LLM API 키가 설정되지 않았습니다. 설정에서 API 키를 입력해주세요.")
            return
        
        provider = llm_config.get("provider", "openai")
        model = llm_config.get("model", "gpt-3.5-turbo")
        prompt_name = llm_config.get("system_prompt", "default")
        
        # 시스템 프롬프트 로드
        system_prompt = self._load_system_prompt(prompt_name)
        
        # BDI 적용 여부 확인 (디버깅용)
        bdi_applied = "[BDI 모델" in system_prompt
        self.logger.info(f"시스템 프롬프트 로드 완료 (프롬프트: {prompt_name}, BDI 적용: {bdi_applied}, 길이: {len(system_prompt)}자)")
        
        try:
            self.llm_client = create_llm_client(provider, api_key, model)
            
            # 일정 컨텍스트 추가
            if self.calendar_service:
                system_prompt = self._add_calendar_context_to_prompt(system_prompt)

            # 캐릭터 표정 태그 지시 — 답변 맨 끝에 감정 태그를 붙이게 한다.
            # 프론트(chat.js)가 이 태그를 파싱해 캐릭터 이미지를 바꾸고 화면에는 숨긴다.
            # 프롬프트가 이미 [emotion:...] 규칙을 정의했으면(예: yuuka) 중복 추가하지 않는다.
            system_prompt = system_prompt or ""
            if "[emotion:" not in system_prompt:
                system_prompt += self._emotion_tag_instruction()

            if system_prompt:
                self.llm_client.system_prompt = system_prompt
            
            if self.llm_client.initialize():
                # 캘린더 조회 함수 등록
                self._register_calendar_functions()
                # 교통 정보 함수 등록
                self._register_transport_functions()
                # Main Chat 에이전트 행동 권한 도구 등록 (코드로 제한 강제)
                self._register_agent_tools()
                self.logger.info(f"LLM 클라이언트 초기화 완료 (프롬프트: {prompt_name})")
            else:
                self.logger.warning("LLM 클라이언트 초기화 실패")
                if show_message and self.gui:
                    self.gui.add_jarvis_message("LLM 연결에 실패했습니다. 설정에서 API 키를 확인해주세요.")
        except Exception as e:
            self.logger.error(f"LLM 클라이언트 초기화 오류: {e}")
    
    def _on_voice_recognized(self, text: str):
        """음성 인식 결과 처리"""
        self.logger.info(f"음성 인식: {text}")
        
        if self.gui:
            self.gui.add_user_message(text)
            self.gui.set_listening(False)
        
        # 상태 추적기에 사용자 메시지 추적
        if self.state_tracker:
            self.state_tracker.track_user_message(text)
        
        # LLM에 전달
        if self.llm_client:
            self._process_user_message(text)
        else:
            if self.gui:
                self.gui.add_jarvis_message("LLM이 초기화되지 않았습니다.")
    
    def _process_user_message(self, message: str):
        """사용자 메시지 처리"""
        if not self.llm_client:
            return
        
        # 생각 중 표시
        if self.gui:
            self.gui.set_thinking(True)
        
        # 별도 스레드에서 LLM 호출
        thread = threading.Thread(target=self._llm_chat_thread, args=(message,), daemon=True)
        thread.start()
    
    def _push_visualize(self, msg_type: str, data: dict | None = None) -> None:
        """visualize_screen 서브프로세스로 이벤트 메시지를 전송.

        큐가 None 이거나 put 실패 시 조용히 무시 — Main UI 동작 영향 없음.
        """
        q = self._vs_queue
        if q is None:
            return
        try:
            q.put_nowait({"type": msg_type, "data": dict(data or {})})
        except Exception:
            pass

    def _llm_chat_thread(self, message: str):
        """LLM 대화 스레드 (스트리밍 모드)

        화면에는 메인 LLM 의 한국어 답변을 그대로 스트리밍 표시한다. 음성은 tts.voice_agent
        가 켜진 GPT-SoVITS 환경에서 '음성 에이전트'가 그 답변을 바탕으로 캐릭터 일본어 대사를
        따로 생성해 발화한다(한국어는 발화하지 않음). 음성 에이전트가 꺼져 있으면 답변 텍스트를
        그대로 낭독한다(레거시).

        barge-in: 새 메시지가 오면 세대 번호를 올리고 진행 중 음성을 즉시 중단한다.
        이전 응답의 발화 스레드는 자기 세대가 더 이상 활성이 아님을 보고 멈춘다
        (그래서 두 응답의 합성이 겹쳐 음성이 섞이지 않는다).
        """
        # 에이전트 RAG 가 query 없이 read_web_page 를 호출할 때 쓸 기본 질의(사용자 질문).
        self._current_user_message = message

        with self._tts_gen_lock:
            self._tts_gen += 1
            my_gen = self._tts_gen
        if self.voice_synthesis:
            try:
                self.voice_synthesis.interrupt()   # 진행 중 합성/재생 즉시 중단
            except Exception:
                pass

        # Agent Workspace 활동 패널 초기화(이전 턴 기록 지움). 탭이 없으면 렌더러에서 no-op.
        if self.gui is not None and hasattr(self.gui, "_send"):
            try:
                self.gui._send("agentReset")
            except Exception:
                pass

        streaming_started = [False]

        tts_cfg = self.config.get("tts", {})
        # 음성 에이전트: 화면엔 한국어 답변을 그대로 표시하고, 음성은 별도 에이전트가
        # 캐릭터 말투의 일본어 대사로 따로 생성해 발화한다(한국어는 발화하지 않음).
        # 구 speak_in_japanese 설정은 voice_agent 로 흡수(하위호환).
        voice_agent_on = bool(
            self.tts_enabled
            and self.voice_synthesis is not None
            and tts_cfg.get("voice_agent", tts_cfg.get("speak_in_japanese", False))
            and tts_cfg.get("type") == "gpt-sovits"
        )

        try:
            full_response = [""]  # 클로저용 누적 버퍼

            def on_chunk(chunk: str):
                """스트리밍 청크 처리 — 화면에 한국어 답변을 그대로 표시."""
                full_response[0] += chunk
                if self.gui:
                    if len(full_response[0]) == len(chunk):   # 첫 청크
                        self.gui.start_jarvis_message_streaming()
                        if not streaming_started[0]:
                            self._push_visualize("llm_streaming", {"phase": "start"})
                            streaming_started[0] = True
                    self.gui.append_to_last_message(chunk)
                    if hasattr(self.gui, "_send"):
                        try:
                            self.gui._send("agentWrite", chunk)   # 활동 패널 실시간 작성
                        except Exception:
                            pass

            # 스트리밍 모드로 LLM 호출 (화면 표시는 한국어)
            response = self.llm_client.chat_stream(message, on_chunk=on_chunk)

            display_text = (response or "").strip()

            # 스트리밍 완료 후 처리
            if response and self.gui:
                if streaming_started[0]:
                    self.gui.finish_last_message()
                self.gui.set_thinking(False)

                if display_text:
                    # 상태 추적기에 AI 메시지 추적
                    if self.state_tracker:
                        self.state_tracker.track_ai_message(display_text)

                    # 후속 질문 분석 (능동적 대화)
                    if self.followup_analyzer and self.utterance_engine:
                        followup_request = self.followup_analyzer.should_generate_followup(
                            user_message=message,
                            ai_response=display_text,
                            conversation_history=self.llm_client.conversation_history if self.llm_client else []
                        )
                        if followup_request:
                            self.utterance_engine.request_utterance(followup_request)

                    # Unity에 응답 분석 및 애니메이션 전송
                    if self.unity_communicator and self.response_analyzer:
                        self._send_unity_response(display_text)

                # ── TTS ──
                if voice_agent_on:
                    # 음성 에이전트가 한국어 답변을 바탕으로 캐릭터 일본어 대사를 생성·발화
                    threading.Thread(
                        target=self._voice_agent_and_speak,
                        args=(message, display_text, my_gen),
                        daemon=True,
                    ).start()
                elif self.voice_synthesis and self.tts_enabled:
                    # 레거시: 답변 텍스트를 그대로 낭독
                    threading.Thread(
                        target=self._speak_with_lipsync,
                        args=(response, my_gen),
                        daemon=True,
                    ).start()
            elif not response:
                if self.gui:
                    self.gui.set_thinking(False)
                    self.gui.add_jarvis_message("응답 생성에 실패했습니다.")
        except Exception as e:
            self.logger.error(f"LLM 통신 오류: {e}")
            if self.gui:
                self.gui.set_thinking(False)
                self.gui.add_jarvis_message("응답 생성 중 오류가 발생했습니다.")
        finally:
            # start 를 발행했으면 반드시 end 를 균형있게 발행 (예외/실패 경로 포함).
            if streaming_started[0]:
                self._push_visualize("llm_streaming", {"phase": "end"})

    def _tts_system_prompt(self) -> str:
        """음성 에이전트가 쓸 TTS 시스템 프롬프트(설정 값 또는 기본값)."""
        sp = (self.config.get("tts", {}) or {}).get("system_prompt", "")
        if isinstance(sp, str) and sp.strip():
            return sp.strip()
        return DEFAULT_TTS_SYSTEM_PROMPT

    def _voice_agent_and_speak(self, user_message: str, answer: str, gen=None):
        """음성 에이전트(스트리밍)와 GPT-SoVITS 를 파이프라인으로 돌린다(별도 스레드).

        생산자(이 스레드): 음성 에이전트를 스트리밍으로 돌려 일본어 '문장'이 완성될 때마다 큐에 넣는다.
        소비자(하위 스레드): 큐에서 문장을 꺼내(쌓인 건 배치로 묶어 문장 사이 공백 제거) 동기 발화한다.
        → LLM 이 뒷문장을 생성하는 동안 앞문장이 합성·재생되어 첫 발화까지 지연이 준다.
        gen 세대가 바뀌면(새 메시지) 생산·소비 모두 즉시 멈춘다(barge-in)."""
        if gen is not None and self._tts_gen != gen:
            return
        if not self.tts_enabled or not self.voice_synthesis or self.voice_agent is None:
            return

        import queue as _q
        jp_queue: "_q.Queue" = _q.Queue()

        def consumer():
            started = False
            stop = False
            try:
                while not stop:
                    if gen is not None and self._tts_gen != gen:   # 새 메시지 → 옛 응답 발화 중단
                        break
                    first = jp_queue.get()             # 첫 문장 대기(블로킹)
                    if first is None:
                        break
                    # 이미 쌓인 문장을 모두 모아 한 번에 합성 → voice.py 파이프라인이 문장 사이를
                    # 끊김 없이 이어준다(발화 사이 공백 제거). 첫 발화는 보통 1문장이라 지연 유지.
                    batch = [first]
                    while True:
                        try:
                            nxt = jp_queue.get_nowait()
                        except _q.Empty:
                            break
                        if nxt is None:
                            stop = True
                            break
                        batch.append(nxt)
                    if gen is not None and self._tts_gen != gen:
                        break
                    if not self.tts_enabled or not self.voice_synthesis:
                        continue
                    text = " ".join(batch)
                    if not started:
                        self._push_visualize("tts_playback", {"phase": "start", "text": text})
                        started = True
                    try:
                        self.voice_synthesis.speak(text, async_mode=False)
                        if self.lipsync_handler:
                            self._handle_lipsync(text)
                    except Exception as e:
                        self.logger.error(f"음성 에이전트 TTS 재생 오류: {e}")
            finally:
                if started:
                    self._push_visualize("tts_playback", {"phase": "end"})

        t = threading.Thread(target=consumer, name="voice-agent-tts", daemon=True)
        t.start()

        def on_sentence(sentence: str):
            if gen is not None and self._tts_gen != gen:   # 생성 도중 새 메시지면 버림
                return
            jp_queue.put(sentence)

        try:
            self.voice_agent.generate_stream(user_message, answer, on_sentence=on_sentence)
        except Exception as e:
            self.logger.error(f"음성 에이전트 생성 오류: {e}")
        finally:
            jp_queue.put(None)   # 소비자 종료 신호(정상/예외 모두) — 미전송 시 영구 대기

    def _speak_with_lipsync(self, text: str, gen=None):
        """TTS 및 립싱크 처리 (별도 스레드에서 실행).
        gen: TTS 세대. self._tts_gen 이 바뀌었으면(새 메시지) 발화하지 않는다(barge-in)."""
        if not self.tts_enabled:
            return
        if not self.voice_synthesis:
            return
        if gen is not None and self._tts_gen != gen:   # 이미 새 메시지로 대체됨 → 발화 스킵
            return
        # 이 함수 자체가 daemon 스레드에서 호출되므로 speak 를 sync 모드로 돌려야
        # TTS 재생이 끝난 정확한 시점에 "end" 이벤트를 발행할 수 있다.
        self._push_visualize("tts_playback", {"phase": "start", "text": text})
        try:
            self.voice_synthesis.speak(text, async_mode=False)
            # 립싱크 처리
            if self.lipsync_handler:
                self._handle_lipsync(text)
        except Exception as e:
            self.logger.error(f"TTS/립싱크 처리 오류: {e}")
        finally:
            self._push_visualize("tts_playback", {"phase": "end"})

    def _on_chat_message(self, text: str):
        """채팅 입력창으로 전달된 메시지 처리"""
        text = text.strip()
        if not text:
            return

        self.logger.info(f"채팅 입력: {text}")

        if self.gui:
            self.gui.add_user_message(text)

        # 상태 추적기에 사용자 메시지 기록
        if self.state_tracker:
            self.state_tracker.track_user_message(text)

        if self.llm_client:
            self._process_user_message(text)
        else:
            if self.gui:
                self.gui.add_jarvis_message("LLM이 초기화되지 않았습니다.")

    
    def _toggle_listening(self):
        """음성 인식 토글"""
        if not self.voice_recognition:
            if self.gui:
                self.gui.add_jarvis_message("음성 인식이 초기화되지 않았습니다.")
            return
        
        # 초기화가 안 되어 있으면 시도
        if not hasattr(self.voice_recognition, 'recognizer'):
            if not self.voice_recognition.initialize():
                if self.gui:
                    self.gui.add_jarvis_message("음성 인식 초기화에 실패했습니다. 마이크를 확인해주세요.")
                return
        
        if self.is_listening:
            self.voice_recognition.stop_listening()
            if self.gui:
                self.gui.set_listening(False)
        else:
            if self.voice_recognition.start_listening():
                if self.gui:
                    self.gui.set_listening(True)
            else:
                if self.gui:
                    self.gui.add_jarvis_message("음성 인식 시작에 실패했습니다.")
    
    @property
    def is_listening(self):
        """음성 인식 중인지 확인"""
        return self.voice_recognition.is_listening if self.voice_recognition else False
    
    def _reset_conversation(self):
        """대화 초기화"""
        if self.llm_client:
            self.llm_client.reset_conversation()
        
        if self.gui:
            self.gui.clear_conversation()
        
        self.logger.info("대화 초기화")
    
    def _open_settings(self):
        """설정 창 열기"""
        if self.gui:
            self.gui.open_settings_window(self.config, self._on_settings_save)
    
    def _open_bdi_debug(self):
        """BDI 디버그 창 열기"""
        try:
            # 이미 열려있는지 확인
            if hasattr(self, '_bdi_debug_window') and self._bdi_debug_window:
                try:
                    if self._bdi_debug_window.root and self._bdi_debug_window.root.winfo_exists():
                        self._bdi_debug_window.root.lift()
                        self._bdi_debug_window.root.focus_force()
                        if self.gui:
                            self.gui.add_jarvis_message("BDI 디버그 창이 이미 열려있습니다.")
                        return
                except:
                    pass  # 윈도우가 닫혔으면 새로 열기
            
            from .bdi_debug import BDIDebugWindow
            
            # 메인 GUI의 루트를 부모로 전달
            parent_root = self.gui.root if self.gui else None
            
            # BDI 디버그 창 생성
            bdi_debug_window = BDIDebugWindow(
                parent_window=parent_root,
                config=self.config,
                llm_client=self.llm_client
            )
            
            if bdi_debug_window.initialize():
                # 참조 저장
                self._bdi_debug_window = bdi_debug_window
                
                # 윈도우 닫기 이벤트 처리
                if bdi_debug_window.root:
                    def on_close():
                        try:
                            if isinstance(bdi_debug_window.root, tk.Toplevel):
                                bdi_debug_window.root.destroy()
                            else:
                                bdi_debug_window.close()
                        except Exception as e:
                            self.logger.debug(f"BDI 디버그 창 닫기 오류: {e}")
                        finally:
                            # 참조 정리
                            if hasattr(self, '_bdi_debug_window'):
                                self._bdi_debug_window = None
                    
                    bdi_debug_window.root.protocol("WM_DELETE_WINDOW", on_close)
                
                self.logger.info("BDI 디버그 창 열림")
                if self.gui:
                    self.gui.add_jarvis_message("BDI 디버그 창이 열렸습니다.")
            else:
                if self.gui:
                    self.gui.add_jarvis_message("BDI 디버그 창 열기에 실패했습니다.")
        except ImportError as e:
            self.logger.error(f"BDI 디버그 창 import 실패: {e}")
            if self.gui:
                self.gui.add_jarvis_message("BDI 디버그 창을 불러올 수 없습니다.")
        except Exception as e:
            self.logger.error(f"BDI 디버그 창 열기 실패: {e}")
            if self.gui:
                self.gui.add_jarvis_message(f"BDI 디버그 창 열기 오류: {e}")

    def _on_settings_save(self, new_config: Dict[str, Any]):
        """설정 저장 콜백"""
        try:
            import json
            # 현재 설정 업데이트
            self.config = new_config

            # 활성 캐릭터 프리셋을 config(프롬프트/TTS)에 먼저 반영한 뒤 저장한다.
            # (설정창이 ui.character 만 바꿔도 프롬프트·TTS 가 따라오고, 그 동기화 결과가
            #  디스크에도 남아 재시작 시 짝이 어긋나지 않도록.)
            self._apply_character_to_config()

            # 캐릭터 반영이 끝난 최종 config 를 디스크에 저장
            with open(self.config_path, 'w', encoding='utf-8') as f:
                json.dump(self.config, f, indent=4, ensure_ascii=False)

            # 화면 캐릭터 전달
            self._push_character_to_gui()

            # LLM 클라이언트 재초기화
            llm_config = self.config.get("llm", {})
            api_key = llm_config.get("api_key", "")
            if api_key:
                prompt_name = llm_config.get("system_prompt", "default")
                # _initialize_llm 내부에서 이미 initialize()를 호출함
                self._initialize_llm(show_message=False)
                # 초기화 성공 여부는 _initialize_llm 내부에서 로깅됨
                if self.llm_client:
                    if self.gui:
                        self.gui.add_jarvis_message(f"설정이 저장되었고 LLM이 재연결되었습니다. (프롬프트: {prompt_name})")
                else:
                    if self.gui:
                        self.gui.add_jarvis_message("설정이 저장되었지만 LLM 연결에 실패했습니다.")
            else:
                self.llm_client = None
                if self.gui:
                    self.gui.add_jarvis_message("설정이 저장되었습니다. (LLM API 키가 설정되지 않았습니다)")
            
            # 음성 설정 업데이트
            voice_config = self.config.get("voice", {})
            if not voice_config.get("enabled", True):
                if self.voice_recognition and self.voice_recognition.is_listening:
                    self.voice_recognition.stop_listening()
                    if self.gui:
                        self.gui.set_listening(False)
            
            # TTS 설정 업데이트
            tts_config = self.config.get("tts", {})
            self.tts_enabled = tts_config.get("enabled", True)
            self.logger.info(f"TTS 출력 {'활성화' if self.tts_enabled else '비활성화'}")
            tts_type = tts_config.get("type", "pyttsx3")
            model_path = tts_config.get("model_path")
            api_url = tts_config.get("api_url")
            
            # TTS 재초기화 (기존 인스턴스 정리)
            if self.voice_synthesis:
                try:
                    self.voice_synthesis.stop()
                except:
                    pass
                self.voice_synthesis = None
            
            self.voice_synthesis = VoiceSynthesis(
                tts_type=tts_type,
                model_path=model_path,
                api_url=api_url,
                gpt_file=tts_config.get("gpt_file"),
                sovits_file=tts_config.get("sovits_file")
            )
            if self.voice_synthesis.initialize():
                self.logger.info(f"TTS 재초기화 완료 ({tts_type})")
            else:
                self.logger.warning("TTS 재초기화 실패")
            
            # 캘린더 설정 업데이트
            if CALENDAR_AVAILABLE:
                calendar_config = new_config.get("calendar", {})
                if calendar_config.get("enabled", False):
                    # 캘린더 재초기화
                    if self.calendar_service:
                        self.calendar_service.stop_auto_update()
                    self._initialize_calendar()
                    # LLM에 함수 재등록
                    if self.llm_client:
                        self._register_calendar_functions()
                else:
                    # 캘린더 비활성화
                    if self.calendar_service:
                        self.calendar_service.stop_auto_update()
                    self.calendar_service = None
            
            # 교통 정보 서비스 설정 업데이트
            if TRANSPORT_AVAILABLE:
                naver_config = new_config.get("naver", {})
                if naver_config.get("enabled", False):
                    # 교통 정보 서비스 재초기화
                    self._initialize_transport()
                    # LLM에 함수 재등록
                    if self.llm_client:
                        self._register_transport_functions()
                else:
                    # 교통 정보 서비스 비활성화
                    self.transport_service = None
            
            # Unity 설정 업데이트
            if UNITY_AVAILABLE:
                unity_config = new_config.get("unity", {})
                if unity_config.get("enabled", False):
                    # Unity 재초기화
                    if self.unity_communicator:
                        self.unity_communicator.disconnect()
                    self._initialize_unity()
                else:
                    # Unity 비활성화
                    if self.unity_communicator:
                        self.unity_communicator.disconnect()
                    self.unity_communicator = None
                    self.response_analyzer = None
                    self.animation_policy = None
                    self.lipsync_handler = None
            
            self.logger.info("설정 저장 완료")
        except Exception as e:
            self.logger.error(f"설정 저장 실패: {e}")
            if self.gui:
                self.gui.add_jarvis_message(f"설정 저장 중 오류가 발생했습니다: {e}")
    
    def start(self):
        """애플리케이션 시작.

        순서가 중요하다:
          1) GUI(webview 창)만 빠르게 생성 → webview.start() 로 로딩 화면을 즉시 표시
          2) 무거운 서비스 초기화는 백그라운드 스레드에서 진행 (로딩 화면이 보이는 동안)
          3) 로딩 코디네이터(run.py)가 서비스 준비 완료를 기다린 뒤 로딩을 종료
        """
        if not self.initialize_gui():
            self.logger.error("GUI 초기화 실패")
            return

        # 무거운 서비스 초기화는 로딩 화면을 띄운 뒤 백그라운드에서 진행한다.
        threading.Thread(
            target=self.initialize_services,
            name="services-init",
            daemon=True,
        ).start()

        if self.gui:
            self.gui.run()   # webview.start() — 메인 스레드 블로킹, 로딩 화면 즉시 표시
    
    def _initialize_unity(self):
        """Unity 통신 초기화"""
        if not UNITY_AVAILABLE:
            return
        
        unity_config = self.config.get("unity", {})
        if not unity_config.get("enabled", False):
            self.logger.debug("Unity 통신이 비활성화되어 있습니다.")
            return
        
        try:
            host = unity_config.get("host", "localhost")
            port = unity_config.get("port", 8765)
            auto_connect = unity_config.get("auto_connect", True)
            
            # Unity 통신자 생성
            self.unity_communicator = UnityCommunicator(host, port)
            
            # 연결 상태 콜백 설정
            def on_connection_changed(connected: bool):
                if connected:
                    self.logger.info("Unity 서버에 연결됨")
                else:
                    self.logger.warning("Unity 서버 연결 해제됨")
            
            self.unity_communicator.set_status_callback(on_connection_changed)
            
            # 응답 분석기 생성
            self.response_analyzer = ResponseAnalyzer()
            
            # 애니메이션 정책 생성
            self.animation_policy = AnimationPolicy()
            
            # 립싱크 핸들러 생성
            self.lipsync_handler = LipSyncHandler()
            
            # 립싱크 콜백 설정
            def on_visemes(visemes):
                if self.unity_communicator and self.unity_communicator.is_connected:
                    viseme_list = []
                    for v in visemes:
                        viseme_list.append({
                            "viseme": v.get("viseme", "silence"),
                            "weight": v.get("weight", 0.8),
                            "time": v.get("time", 0.0)
                        })
                    
                    # Unity로 전송
                    if viseme_list:
                        viseme_names = [v["viseme"] for v in viseme_list]
                        weights = [v["weight"] for v in viseme_list]
                        times = [v["time"] for v in viseme_list]
                        
                        # MessageContentData 형식으로 변환
                        data = {
                            "visemes": viseme_names,
                            "weights": weights,
                            "times": times
                        }
                        self.unity_communicator.send_message(
                            MessageType.LIPSYNC,
                            data
                        )
            
            self.lipsync_handler.set_callback(on_visemes)
            
            # 자동 연결
            if auto_connect:
                if self.unity_communicator.connect():
                    self.logger.info("Unity 통신 초기화 완료")
                else:
                    self.logger.warning("Unity 서버 연결 실패 (자동 재연결 시도 중)")
            
        except Exception as e:
            self.logger.error(f"Unity 통신 초기화 실패: {e}")
            self.unity_communicator = None
            self.response_analyzer = None
            self.animation_policy = None
            self.lipsync_handler = None
    
    def _send_unity_response(self, response: str):
        """
        Unity에 LLM 응답 전송
        구조: ResponseAnalyzer (분석) -> AnimationPolicy (결정) -> UnityCommunicator (전송)
        """
        if not self.unity_communicator or not self.response_analyzer or not self.animation_policy:
            return
        
        if not self.unity_communicator.is_connected:
            return
        
        try:
            # 1. 응답 분석 (ResponseAnalyzer)
            analysis = self.response_analyzer.analyze(response)
            
            # 2. 애니메이션 결정 (AnimationPolicy)
            decision = self.animation_policy.decide(analysis)
            
            # 3. Unity로 전송 (UnityCommunicator)
            # 감정 전송
            if decision.emotion:
                self.unity_communicator.send_emotion(
                    decision.emotion.value, 
                    decision.intensity
                )
            
            # 애니메이션 전송
            self.unity_communicator.send_animation(
                decision.animation,
                decision.intensity,
                duration=decision.duration
            )
            
            self.logger.debug(
                f"Unity에 응답 전송: {decision.animation} "
                f"(감정: {decision.emotion.value if decision.emotion else 'N/A'}, "
                f"강도: {decision.intensity}, 지속: {decision.duration}초)"
            )
            
        except Exception as e:
            self.logger.error(f"Unity 응답 전송 오류: {e}")
    
    def _handle_lipsync(self, text: str):
        """립싱크 처리"""
        if not self.lipsync_handler:
            return
        
        try:
            # 간단한 립싱크: 텍스트를 Viseme으로 변환
            # 실제로는 음성 합성 중 오디오를 캡처해야 하지만,
            # 여기서는 텍스트 기반 간단한 Viseme 생성
            duration = len(text) * 0.1  # 대략적인 지속 시간
            visemes = self.lipsync_handler.process_text_to_visemes(text, duration)
            
            # Unity로 전송
            if self.unity_communicator and self.unity_communicator.is_connected:
                viseme_names = [v["viseme"] for v in visemes]
                weights = [v["weight"] for v in visemes]
                times = [v["time"] for v in visemes]
                
                data = {
                    "visemes": viseme_names,
                    "weights": weights,
                    "times": times
                }
                self.unity_communicator.send_message(
                    MessageType.LIPSYNC,
                    data
                )
        except Exception as e:
            self.logger.debug(f"립싱크 처리 오류: {e}")
    
    def _initialize_proactive_conversation(self):
        """능동적 대화 컴포넌트 초기화"""
        proactive_config = self.config.get("proactive", {})
        if not proactive_config.get("enabled", True):
            self.logger.info("능동적 대화가 비활성화되어 있습니다.")
            return
        
        try:
            # 1. 대화 상태 추적기 초기화
            self.state_tracker = ConversationStateTracker()
            self.state_tracker.set_session_start_time()
            
            # 2. 사용자 모드 관리자 초기화
            self.user_mode_manager = UserModeManager()
            
            # 3. 발화 결정 엔진 초기화
            self.utterance_engine = UtteranceDecisionEngine(
                config=self.config,
                state_tracker=self.state_tracker,
                user_mode_manager=self.user_mode_manager,
                on_utterance_callback=self._handle_utterance_request
            )
            self.utterance_engine.start()
            
            # 4. 후속 질문 분석기 초기화
            self.followup_analyzer = FollowupAnalyzer(
                config=self.config,
                llm_client=self.llm_client,
                prompt_manager=PromptManager()
            )
            
            # 5. 이벤트 기반 트리거 초기화
            self.event_trigger = EventBasedTrigger(
                config=self.config,
                calendar_service=self.calendar_service,
                decision_engine=self.utterance_engine,
                state_tracker=self.state_tracker
            )
            self.event_trigger.start_monitoring()
            
            self.logger.info("능동적 대화 컴포넌트 초기화 완료")
        except Exception as e:
            self.logger.error(f"능동적 대화 컴포넌트 초기화 실패: {e}", exc_info=True)
    
    def _handle_utterance_request(self, request: UtteranceRequest, message: str):
        """
        발화 요청 처리 (UtteranceDecisionEngine 콜백)
        
        Args:
            request: 발화 요청
            message: 발화 메시지
        """
        try:
            # LLM을 사용하여 발화 생성 (필요시)
            # 현재는 컨텍스트에서 메시지를 가져오지만, 필요시 LLM 호출 가능
            final_message = message
            
            # GUI에 메시지 표시
            if self.gui:
                self.gui.add_jarvis_message(final_message)
            
            # TTS 실행
            if self.voice_synthesis:
                tts_thread = threading.Thread(
                    target=self._speak_with_lipsync,
                    args=(final_message,),
                    daemon=True
                )
                tts_thread.start()
            
            # Unity 처리 (필요시)
            if self.unity_communicator and self.response_analyzer:
                self._send_unity_response(final_message)
            
            self.logger.info(f"능동 발화 완료: {request.dedupe_key}")
        except Exception as e:
            self.logger.error(f"발화 요청 처리 오류: {e}", exc_info=True)
    
    def _request_exit(self) -> None:
        """EXIT 버튼 콜백 — webview 창을 닫아 run.py 의 finally 정리 흐름을 트리거.

        gui.close() 호출 시 webview.start() 가 반환되고, run.py 가 visualize_screen
        및 BDI_edu 서브프로세스 종료까지 책임진다.
        """
        self.logger.info("EXIT 버튼 클릭 — JARVIS 전체 종료 요청")
        try:
            if self.gui:
                self.gui.close()
        except Exception as e:
            self.logger.error(f"EXIT 처리 중 오류: {e}", exc_info=True)

    def _toggle_view(self) -> None:
        """싱글모니터: 채팅 → 대시보드 전환.

        대시보드(visualize_screen)에 표시 명령을 보내고 Main UI(webview)는 숨긴다.
        대시보드의 '채팅으로' 버튼이 반대 방향(대시보드 숨김 + webview 표시)을 처리한다.
        """
        self.logger.info("채팅 → 대시보드 전환 요청")
        try:
            if self._to_vs_queue is not None:
                self._to_vs_queue.put_nowait("show")
            if self.gui:
                self.gui.hide_main()
        except Exception as e:
            self.logger.error(f"대시보드 전환 처리 오류: {e}")

    def shutdown(self):
        """애플리케이션 종료"""
        self.logger.info("JARVIS 종료 중...")
        
        if self.voice_recognition:
            self.voice_recognition.stop_listening()
        
        # 능동적 대화 컴포넌트 종료
        if self.event_trigger:
            self.event_trigger.stop_monitoring()
        if self.utterance_engine:
            self.utterance_engine.stop()
        if self.state_tracker:
            self.state_tracker.close()
        if self.user_mode_manager:
            self.user_mode_manager.close()
        
        # 캘린더 자동 업데이트 중지
        if self.calendar_service:
            self.calendar_service.stop_auto_update()
        
        # Unity 연결 해제
        if self.unity_communicator:
            self.unity_communicator.disconnect()
        
        if self.lipsync_handler:
            self.lipsync_handler.stop_capture()

        if self.gui:
            self.gui.close()

        self.logger.info("JARVIS 종료 완료")

