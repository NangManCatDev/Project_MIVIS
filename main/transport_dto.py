"""
교통 정보 관련 DTO (Data Transfer Objects)
시스템의 중심 계약(contract) - 모든 모듈이 이 DTO만 사용
"""
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple
from datetime import datetime
from enum import Enum


class ConfidenceLevel(str, Enum):
    """신뢰도 레벨"""
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


class TransportMode(str, Enum):
    """교통편 모드"""
    DRIVING = "driving"
    TRANSIT = "transit"
    WALK = "walk"
    AUTO = "auto"


class LocationSource(str, Enum):
    """위치 출처"""
    GPS = "GPS"
    MANUAL = "MANUAL"
    IP = "IP"
    CALENDAR = "CALENDAR"
    DEFAULT = "DEFAULT"


@dataclass
class LocationDTO:
    """위치 정보 DTO"""
    lat: float
    lng: float
    address: str  # 주소 또는 장소명
    accuracy_level: ConfidenceLevel  # HIGH/MEDIUM/LOW
    source: LocationSource  # GPS/수동/IP/캘린더/기본
    geocode_source: Optional[str] = None  # geocode/local_search
    
    def __str__(self) -> str:
        return f"{self.address} ({self.lat}, {self.lng}) [{self.accuracy_level.value}]"


@dataclass
class RouteInfoDTO:
    """경로 상세 정보 DTO"""
    distance_meters: int  # 거리 (미터)
    duration_seconds: int  # 소요 시간 (초)
    steps: List[str]  # 경로 단계별 설명
    transfer_count: Optional[int] = None  # 환승 횟수 (대중교통)
    fare: Optional[int] = None  # 요금 (원)
    # 지도 폴리라인용 좌표열. **(lat, lng) 순서**다 — 카카오 응답은 (x=lng, y=lat)
    # 라 뒤집혀 있어서 여기 담을 때 한 번만 뒤집고, 소비자(chat.js)는 그대로 쓴다.
    # 두 곳에서 각자 뒤집으면 한쪽만 고쳐져 지도가 서해로 간다.
    path_coords: Optional[List[Tuple[float, float]]] = None

    # ── 경로 카드용 부가 정보(있으면 카드에 칩·배지로 뜬다) ──────────────────
    # 교통 상황: {"원활": 84.1, "서행": 12.6, ...} — 거리 가중 비율(%).
    traffic: Optional[Dict[str, float]] = None
    # 지나는 톨게이트 수(자동차). 카카오 guide type=84 "톨게이트 진입" 을 센다.
    toll_gates: Optional[int] = None
    # 많이 타는 도로 상위 [(이름, 미터), ...] — "경부고속도로 경유" 배지의 근거.
    main_roads: Optional[List[Tuple[str, int]]] = None

    # 카드에 줄로 그릴 구조화된 단계.
    # 각 항목: {"kind","action","detail","distance_m","highlight"}
    #   kind      start|goal|turn|highway|transit|walk  → 아이콘 결정
    #   action    굵게 나갈 동작("좌회전", "경부고속도로", "4호선")
    #   detail    흐리게 붙는 부연("중앙대로 방면", "천안 · 대전 방면 · 톨게이트 2회")
    # steps(문자열)와 따로 두는 이유: steps 는 LLM 답변용 문장이고 이쪽은 화면용이라
    # 쓰임이 다르다. 한 배열로 합치면 한쪽 형식이 다른 쪽을 망친다.
    steps_detail: Optional[List[Dict[str, Any]]] = None


@dataclass
class TransportResultDTO:
    """경로 정보 결과 DTO"""
    # 기본 필드
    origin: LocationDTO  # 출발지
    destination: LocationDTO  # 목적지
    mode: TransportMode  # 교통편
    departure_time: Optional[datetime]  # 출발 시간
    arrival_time: Optional[datetime]  # 도착 시간
    route_info: RouteInfoDTO  # 경로 상세 정보
    
    # 신뢰도 필드
    origin_confidence: ConfidenceLevel  # 출발지 신뢰도
    destination_confidence: ConfidenceLevel  # 목적지 후보 선택 신뢰도
    
    # 출처 필드
    data_source: str  # driving/transit/walk + geocode/local_search
    
    # 경고 필드
    warnings: List[str]  # 경고 메시지 리스트
    
    # 추천 필드
    recommendation: Optional[str] = None  # auto 모드에서 "왜 이 교통편 추천인지" 설명

    # 대안 경로(자동차). 카드의 추천/최단거리/무료도로 탭이 이걸 쓴다.
    # 각 항목: {"key","label","duration_seconds","distance_meters","toll","coords"}
    # 본 경로(추천)는 여기 넣지 않는다 — 위 필드들이 곧 추천 경로다.
    alternatives: Optional[List[Dict[str, Any]]] = None

    # '지도에서 보기' 링크 — 실제 지도 서비스의 길찾기 화면 URL.
    # 출발지·목적지가 URL 에 다 들어가므로, 지도 페이지를 자동 조작할 필요가 없다.
    landing_url: Optional[str] = None

    # 이 결과를 만들 때 실제로 적용한 여유 시간(분). 설정 기본값이 아니라 **이번 호출의**
    # 값이다 — "넉넉하게" 요청으로 30분을 줬는데 답변에는 기본값 10분이 찍히던 것을 막는다.
    buffer_minutes: Optional[int] = None

    # 지도 렌더링 핸들. TransportService 가 결과를 등록하며 채운다.
    # LLM 답변에 [[ROUTE:<route_id>]] 로 실려 나가고, chat.js 가 이 id 로 좌표를 되받는다.
    # 좌표열 자체를 LLM 에 태우지 않는 이유: 자동차 경로 하나가 900쌍이 넘는다.
    route_id: Optional[str] = None

    def get_duration_minutes(self) -> int:
        """소요 시간을 분 단위로 반환"""
        return self.route_info.duration_seconds // 60
    
    def get_distance_km(self) -> float:
        """거리를 킬로미터 단위로 반환"""
        return self.route_info.distance_meters / 1000.0


