"""
JARVIS 메인 애플리케이션
LLM 기반 대화형 음성 인터페이스
"""
import logging
import sys
import threading
from typing import Optional, Dict, Any
from pathlib import Path
import json
import tkinter as tk
from datetime import timedelta

from .webview_gui import JarvisWebGUI as JarvisMainGUI
from .voice import VoiceRecognition, VoiceSynthesis
from .llm_client import create_llm_client, LLMClient
from .prompt_manager import PromptManager
from .conversation_state_tracker import ConversationStateTracker
from .user_mode import UserModeManager
from .utterance_decision_engine import UtteranceDecisionEngine, UtteranceRequest
from .followup_analyzer import FollowupAnalyzer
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


class JarvisApp:
    """JARVIS 메인 애플리케이션"""
    
    def __init__(self, config_path: str = "config.json"):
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
        
        # GUI
        self.gui: Optional[JarvisMainGUI] = None
        
        # 음성 인식/합성
        self.voice_recognition: Optional[VoiceRecognition] = None
        self.voice_synthesis: Optional[VoiceSynthesis] = None
        
        # LLM 클라이언트
        self.llm_client: Optional[LLMClient] = None
        
        # 캘린더 서비스
        self.calendar_service: Optional[Any] = None
        
        # 교통 정보 서비스
        self.transport_service: Optional[Any] = None
        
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

        # TTS 활성화 상태 (config에서 초기값 로드)
        self.tts_enabled: bool = self.config.get("tts", {}).get("enabled", True)

        self.logger.info("JARVIS 애플리케이션 초기화 완료")
    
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
                "enabled": True
            },
            "ui": {
                "window_width": 1000,
                "window_height": 700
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
    
    def initialize(self) -> bool:
        """애플리케이션 초기화"""
        # GUI 초기화
        try:
            self.gui = JarvisMainGUI(self.config)
            if not self.gui.initialize():
                return False
            
            # 콜백 등록
            self.gui.register_callback("toggle_listening", self._toggle_listening)
            self.gui.register_callback("reset_conversation", self._reset_conversation)
            self.gui.register_callback("open_settings", self._open_settings)
            self.gui.register_callback("open_debug", self._open_debug)
            self.gui.register_callback("open_bdi_debug", self._open_bdi_debug)
            self.gui.register_callback("open_bdi_edu", self._open_bdi_edu)
            self.gui.register_callback("send_chat_message", self._on_chat_message)
            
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
                    api_url=api_url
                )
                if self.voice_synthesis.initialize():
                    self.logger.info(f"음성 합성 초기화 완료 ({tts_type})")
                else:
                    self.logger.warning("음성 합성 초기화 실패")
            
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
            
            return True
        except Exception as e:
            self.logger.error(f"애플리케이션 초기화 실패: {e}")
            return False
    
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
            
            if system_prompt:
                self.llm_client.system_prompt = system_prompt
            
            if self.llm_client.initialize():
                # 캘린더 조회 함수 등록
                self._register_calendar_functions()
                # 교통 정보 함수 등록
                self._register_transport_functions()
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
    
    def _llm_chat_thread(self, message: str):
        """LLM 대화 스레드 (스트리밍 모드)"""
        try:
            # 스트리밍 콜백 함수
            full_response = [""]  # 클로저를 위한 리스트 사용
            
            def on_chunk(chunk: str):
                """스트리밍 청크 처리"""
                full_response[0] += chunk
                if self.gui:
                    # 첫 청크면 메시지 시작
                    if len(full_response[0]) == len(chunk):
                        self.gui.start_jarvis_message_streaming()
                    # 텍스트 추가
                    self.gui.append_to_last_message(chunk)
            
            # 스트리밍 모드로 LLM 호출
            response = self.llm_client.chat_stream(message, on_chunk=on_chunk)
            
            # 스트리밍 완료 후 처리
            if response and self.gui:
                # 메시지 완료 (줄바꿈 추가)
                self.gui.finish_last_message()
                
                # 생각 중 표시 해제 (텍스트가 이미 표시되었으므로)
                self.gui.set_thinking(False)
                
                # 상태 추적기에 AI 메시지 추적
                if self.state_tracker:
                    self.state_tracker.track_ai_message(response)
                
                # 후속 질문 분석 (능동적 대화)
                if self.followup_analyzer and self.utterance_engine:
                    followup_request = self.followup_analyzer.should_generate_followup(
                        user_message=message,
                        ai_response=response,
                        conversation_history=self.llm_client.conversation_history if self.llm_client else []
                    )
                    if followup_request:
                        self.utterance_engine.request_utterance(followup_request)
                
                # Unity에 응답 분석 및 애니메이션 전송
                if self.unity_communicator and self.response_analyzer:
                    self._send_unity_response(response)
                
                # TTS는 별도 스레드에서 비동기로 처리
                if self.voice_synthesis:
                    tts_thread = threading.Thread(
                        target=self._speak_with_lipsync,
                        args=(response,),
                        daemon=True
                    )
                    tts_thread.start()
            elif not response:
                if self.gui:
                    self.gui.set_thinking(False)
                    self.gui.add_jarvis_message("응답 생성에 실패했습니다.")
        except Exception as e:
            self.logger.error(f"LLM 통신 오류: {e}")
            if self.gui:
                self.gui.set_thinking(False)
                self.gui.add_jarvis_message("응답 생성 중 오류가 발생했습니다.")
    
    def _speak_with_lipsync(self, text: str):
        """TTS 및 립싱크 처리 (별도 스레드에서 실행)"""
        if not self.tts_enabled:
            return
        try:
            if self.voice_synthesis:
                self.voice_synthesis.speak(text)

                # 립싱크 처리
                if self.lipsync_handler:
                    self._handle_lipsync(text)
        except Exception as e:
            self.logger.error(f"TTS/립싱크 처리 오류: {e}")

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
    
    def _open_debug(self):
        """MCU 디버그 창 열기"""
        try:
            # 이미 열려있는지 확인
            if hasattr(self, '_debug_window') and self._debug_window:
                try:
                    if self._debug_window.root and self._debug_window.root.winfo_exists():
                        self._debug_window.root.lift()
                        self._debug_window.root.focus_force()
                        if self.gui:
                            self.gui.add_jarvis_message("MCU 디버그 창이 이미 열려있습니다.")
                        return
                except:
                    pass  # 윈도우가 닫혔으면 새로 열기
            
            from debug_interface.app import Application as DebugApp
            from debug_interface.gui import TkinterGUI as DebugGUI
            
            # 디버그 애플리케이션 생성
            debug_app = DebugApp()
            
            # 디버그 GUI 생성
            debug_gui = DebugGUI(debug_app.config._config)
            
            # 메인 GUI의 루트를 부모로 전달
            parent_root = self.gui.root if self.gui else None
            
            if debug_gui.initialize(parent_window=parent_root):
                # 디버그 애플리케이션에 GUI 연결
                debug_app.gui = debug_gui
                debug_app._setup_gui_callbacks()
                
                # MCU 목록 업데이트
                if hasattr(debug_gui, 'update_mcu_list'):
                    debug_gui.update_mcu_list(debug_app.mcu_manager.list_mcus())
                
                # 참조 저장
                self._debug_window = debug_gui
                self._debug_app = debug_app
                
                # 윈도우 닫기 이벤트 처리
                if debug_gui.root:
                    def on_close():
                        try:
                            # Toplevel 창인 경우 destroy()만 호출 (quit()는 호출하지 않음)
                            if isinstance(debug_gui.root, tk.Toplevel):
                                debug_gui.root.destroy()
                            else:
                                debug_gui.close()
                        except Exception as e:
                            self.logger.debug(f"디버그 창 닫기 오류: {e}")
                        finally:
                            # 참조 정리
                            if hasattr(self, '_debug_window'):
                                self._debug_window = None
                            if hasattr(self, '_debug_app'):
                                self._debug_app = None
                    
                    debug_gui.root.protocol("WM_DELETE_WINDOW", on_close)
                
                self.logger.info("MCU 디버그 창 열림")
                if self.gui:
                    self.gui.add_jarvis_message("MCU 디버그 창이 열렸습니다.")
            else:
                if self.gui:
                    self.gui.add_jarvis_message("MCU 디버그 창 열기에 실패했습니다.")
        except ImportError as e:
            self.logger.error(f"디버그 인터페이스 import 실패: {e}")
            if self.gui:
                self.gui.add_jarvis_message("디버그 인터페이스를 불러올 수 없습니다.")
        except Exception as e:
            self.logger.error(f"MCU 디버그 창 열기 실패: {e}")
            if self.gui:
                self.gui.add_jarvis_message(f"MCU 디버그 창 열기 오류: {e}")
    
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

    def _open_bdi_edu(self):
        """BDI-EDU 로컬 서버 시작 후 브라우저 열기"""
        import subprocess
        import sys
        import time
        import socket
        import webbrowser
        from pathlib import Path

        BDI_EDU_PORT = 8000
        BDI_EDU_URL = f"http://localhost:{BDI_EDU_PORT}/chat"
        bdi_edu_dir = Path(__file__).parent.parent / "BDI_edu"

        def _port_responding(port: int) -> bool:
            """포트가 실제로 HTTP 응답을 주는지 확인"""
            try:
                import urllib.request
                with urllib.request.urlopen(
                    f"http://localhost:{port}/health", timeout=2
                ) as r:
                    return r.status == 200
            except Exception:
                return False

        def _port_in_use(port: int) -> bool:
            try:
                with socket.create_connection(("localhost", port), timeout=0.5):
                    return True
            except OSError:
                return False

        def _kill_port(port: int):
            """포트를 사용 중인 프로세스를 강제 종료"""
            try:
                result = subprocess.run(
                    ["netstat", "-ano"],
                    capture_output=True, text=True
                )
                for line in result.stdout.splitlines():
                    if f":{port}" in line and "LISTENING" in line:
                        pid = line.strip().split()[-1]
                        subprocess.run(["taskkill", "/F", "/PID", pid],
                                       capture_output=True)
                        self.logger.info(f"BDI-EDU: 포트 {port} 점유 프로세스(PID {pid}) 종료")
            except Exception as e:
                self.logger.warning(f"포트 정리 실패: {e}")

        # 우리가 시작한 프로세스가 살아있고 정상 응답하면 그냥 열기
        proc: subprocess.Popen = getattr(self, "_bdi_edu_process", None)
        if proc is not None and proc.poll() is None and _port_responding(BDI_EDU_PORT):
            if self.gui:
                self.gui.add_jarvis_message(f"BDI-EDU 서버가 이미 실행 중입니다.\n{BDI_EDU_URL}")
            webbrowser.open(BDI_EDU_URL)
            return

        # 포트가 사용 중이지만 응답 없는 경우 → 좀비 프로세스 정리
        if _port_in_use(BDI_EDU_PORT):
            self.logger.warning(f"포트 {BDI_EDU_PORT} 이미 사용 중 (응답 없음) — 정리 후 재시작")
            if proc is not None:
                try:
                    proc.terminate()
                except Exception:
                    pass
            _kill_port(BDI_EDU_PORT)
            time.sleep(1)

        if not bdi_edu_dir.exists():
            if self.gui:
                self.gui.add_jarvis_message("BDI_edu 디렉토리를 찾을 수 없습니다.")
            return

        if self.gui:
            self.gui.add_jarvis_message("BDI-EDU 서버를 시작하는 중입니다...")

        try:
            import os as _os
            env = {**_os.environ, "PYTHONPATH": str(bdi_edu_dir)}
            self._bdi_edu_process = subprocess.Popen(
                [sys.executable, "-m", "uvicorn",
                 "interface.chat_ui:app",
                 "--host", "0.0.0.0",
                 "--port", str(BDI_EDU_PORT)],
                cwd=str(bdi_edu_dir),
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            self.logger.info(f"BDI-EDU 서버 시작 (PID {self._bdi_edu_process.pid})")

            # 서버가 응답할 때까지 최대 8초 대기
            for _ in range(16):
                time.sleep(0.5)
                if _port_responding(BDI_EDU_PORT):
                    break

            webbrowser.open(BDI_EDU_URL)
            if self.gui:
                self.gui.add_jarvis_message(
                    f"BDI-EDU 서버가 시작되었습니다.\n"
                    f"브라우저: {BDI_EDU_URL}\n"
                    f"API 문서: http://localhost:{BDI_EDU_PORT}/docs"
                )
        except Exception as e:
            self.logger.error(f"BDI-EDU 서버 시작 실패: {e}")
            if self.gui:
                self.gui.add_jarvis_message(f"BDI-EDU 서버 시작 실패: {e}")

    def _on_settings_save(self, new_config: Dict[str, Any]):
        """설정 저장 콜백"""
        try:
            # 설정 파일 저장
            import json
            with open(self.config_path, 'w', encoding='utf-8') as f:
                json.dump(new_config, f, indent=4, ensure_ascii=False)
            
            # 현재 설정 업데이트
            self.config = new_config
            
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
                api_url=api_url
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
        """애플리케이션 시작"""
        if not self.initialize():
            self.logger.error("애플리케이션 초기화 실패")
            return
        
        if self.gui:
            self.gui.run()
    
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
        
        # BDI-EDU 서버 종료
        bdi_edu_proc = getattr(self, "_bdi_edu_process", None)
        if bdi_edu_proc and bdi_edu_proc.poll() is None:
            bdi_edu_proc.terminate()
            self.logger.info("BDI-EDU 서버 종료")

        if self.gui:
            self.gui.close()

        self.logger.info("JARVIS 종료 완료")

