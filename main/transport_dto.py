"""
교통 정보 관련 DTO (Data Transfer Objects)
시스템의 중심 계약(contract) - 모든 모듈이 이 DTO만 사용
"""
from dataclasses import dataclass
from typing import Optional, List, Tuple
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
    
    def get_duration_minutes(self) -> int:
        """소요 시간을 분 단위로 반환"""
        return self.route_info.duration_seconds // 60
    
    def get_distance_km(self) -> float:
        """거리를 킬로미터 단위로 반환"""
        return self.route_info.distance_meters / 1000.0


@dataclass
class RouteCandidateDTO:
    """auto 모드 비교용 DTO"""
    candidates: List[TransportResultDTO]  # 교통편별 결과 리스트
    recommended: Optional[TransportResultDTO] = None  # 추천 교통편
    recommendation_reason: Optional[str] = None  # 추천 이유
    
    def get_best_candidate(self) -> Optional[TransportResultDTO]:
        """가장 좋은 후보 반환 (recommended가 없으면 첫 번째)"""
        return self.recommended or (self.candidates[0] if self.candidates else None)


