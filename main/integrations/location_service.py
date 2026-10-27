"""
위치 서비스 모듈
GPS/IP 기반 위치 감지, 수동 입력 지원, 정확도 레벨 관리
"""
import logging
import sqlite3
from typing import Optional, Tuple
from pathlib import Path
from datetime import datetime

try:
    import geocoder
    GEOCODER_AVAILABLE = True
except ImportError:
    GEOCODER_AVAILABLE = False
    geocoder = None

from .transport_dto import LocationDTO, ConfidenceLevel, LocationSource

logger = logging.getLogger(__name__)


class LocationService:
    """위치 서비스"""
    
    def __init__(self, db_path: str = "jarvis_state.db",
                 default_location: Optional[str] = None,
                 home_location: Optional[str] = None,
                 work_location: Optional[str] = None,
                 use_gps: bool = True,
                 home_lat: Optional[float] = None,
                 home_lng: Optional[float] = None,
                 work_lat: Optional[float] = None,
                 work_lng: Optional[float] = None,
                 default_lat: Optional[float] = None,
                 default_lng: Optional[float] = None):
        """
        Args:
            db_path: SQLite 데이터베이스 파일 경로
            default_location: 기본 위치 (주소 또는 장소명)
            home_location: 집 위치
            work_location: 회사 위치
            use_gps: GPS 사용 여부
            home_lat: 집 위도 (미리 geocoding된 좌표)
            home_lng: 집 경도
            work_lat: 회사 위도
            work_lng: 회사 경도
            default_lat: 기본 위치 위도
            default_lng: 기본 위치 경도
        """
        self.db_path = Path(db_path)
        self.default_location = default_location
        self.home_location = home_location
        self.work_location = work_location
        self.use_gps = use_gps
        self.home_lat = home_lat
        self.home_lng = home_lng
        self.work_lat = work_lat
        self.work_lng = work_lng
        self.default_lat = default_lat
        self.default_lng = default_lng
        
        # 위치 캐시 (메모리)
        self._current_location_cache: Optional[Tuple[LocationDTO, float]] = None
        self._cache_ttl = 300  # 5분
        
        # 데이터베이스 초기화
        self._initialize_database()
    
    def _initialize_database(self):
        """데이터베이스 초기화"""
        try:
            conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
            cursor = conn.cursor()
            
            # 위치 정보 테이블 생성
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS location_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    address TEXT NOT NULL,
                    lat REAL NOT NULL,
                    lng REAL NOT NULL,
                    source TEXT NOT NULL,
                    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
            """)
            
            conn.commit()
            conn.close()
            logger.info("위치 서비스 데이터베이스 초기화 완료")
        except Exception as e:
            logger.error(f"위치 서비스 데이터베이스 초기화 실패: {e}")
    
    def _get_gps_location(self) -> Optional[LocationDTO]:
        """GPS/IP 기반 위치 가져오기"""
        if not GEOCODER_AVAILABLE or not self.use_gps:
            return None
        
        try:
            # IP 기반 위치 (가장 간단한 방법)
            g = geocoder.ip('me')
            if g.ok and g.latlng:
                lat, lng = g.latlng
                address = g.address or "위치 정보 없음"
                
                # IP 기반은 LOW 정확도
                return LocationDTO(
                    lat=lat,
                    lng=lng,
                    address=address,
                    accuracy_level=ConfidenceLevel.LOW,
                    source=LocationSource.IP
                )
        except Exception as e:
            logger.debug(f"GPS/IP 위치 가져오기 실패: {e}")
        
        return None
    
    def _get_manual_location(self) -> Optional[LocationDTO]:
        """수동 입력 위치 가져오기 (최근 사용한 위치)"""
        try:
            conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
            cursor = conn.cursor()
            
            # 최근 수동 입력 위치 조회
            cursor.execute("""
                SELECT address, lat, lng, source
                FROM location_history
                WHERE source = 'MANUAL'
                ORDER BY created_at DESC
                LIMIT 1
            """)
            
            row = cursor.fetchone()
            conn.close()
            
            if row:
                address, lat, lng, source = row
                return LocationDTO(
                    lat=lat,
                    lng=lng,
                    address=address,
                    accuracy_level=ConfidenceLevel.HIGH,  # 수동 입력은 높은 정확도
                    source=LocationSource.MANUAL
                )
        except Exception as e:
            logger.error(f"수동 위치 조회 실패: {e}")
        
        return None
    
    def _get_default_location(self) -> Optional[LocationDTO]:
        """기본 위치 가져오기 (home/work 또는 default_location)"""
        # home_location 우선
        if self.home_location:
            has_coords = (self.home_lat is not None and self.home_lng is not None
                          and self.home_lat != 0.0 and self.home_lng != 0.0)
            return LocationDTO(
                lat=self.home_lat if has_coords else 0.0,
                lng=self.home_lng if has_coords else 0.0,
                address=self.home_location,
                accuracy_level=ConfidenceLevel.HIGH if has_coords else ConfidenceLevel.MEDIUM,
                source=LocationSource.DEFAULT
            )

        # work_location 다음
        if self.work_location:
            has_coords = (self.work_lat is not None and self.work_lng is not None
                          and self.work_lat != 0.0 and self.work_lng != 0.0)
            return LocationDTO(
                lat=self.work_lat if has_coords else 0.0,
                lng=self.work_lng if has_coords else 0.0,
                address=self.work_location,
                accuracy_level=ConfidenceLevel.HIGH if has_coords else ConfidenceLevel.MEDIUM,
                source=LocationSource.DEFAULT
            )

        # default_location 마지막
        if self.default_location:
            has_coords = (self.default_lat is not None and self.default_lng is not None
                          and self.default_lat != 0.0 and self.default_lng != 0.0)
            return LocationDTO(
                lat=self.default_lat if has_coords else 0.0,
                lng=self.default_lng if has_coords else 0.0,
                address=self.default_location,
                accuracy_level=ConfidenceLevel.HIGH if has_coords else ConfidenceLevel.MEDIUM,
                source=LocationSource.DEFAULT
            )

        return None
    
    def get_current_location(self, geocoder=None) -> Tuple[Optional[LocationDTO], ConfidenceLevel, str]:
        """
        현재 위치 가져오기
        
        Args:
            geocoder: address_to_coords 를 가진 클라이언트 (좌표 변환용, 선택적)
            
        Returns:
            (LocationDTO, accuracy_level, address) 튜플
        """
        # 캐시 확인
        import time
        if self._current_location_cache:
            location, timestamp = self._current_location_cache
            if time.time() - timestamp < self._cache_ttl:
                return location, location.accuracy_level, location.address
        
        # 우선순위: GPS → 수동 입력 → 기본 위치
        location = None
        
        # 1순위: GPS/IP
        if self.use_gps:
            location = self._get_gps_location()
        
        # 2순위: 수동 입력
        if not location:
            location = self._get_manual_location()
        
        # 3순위: 기본 위치
        if not location:
            location = self._get_default_location()
        
        # 기본 위치는 좌표가 없으므로 geocoding 필요
        if location and (location.lat == 0.0 and location.lng == 0.0):
            if geocoder:
                geocoded = geocoder.address_to_coords(location.address)
                if geocoded:
                    # 사본으로 — 지오코더 캐시가 돌려준 객체의 source 를 바꾸면 그 캐시가 오염된다.
                    import dataclasses
                    location = dataclasses.replace(geocoded, source=LocationSource.DEFAULT)
            if location.lat == 0.0 and location.lng == 0.0:
                # 좌표를 끝내 못 얻었다 — (0,0)을 위치로 돌려주지 않는다. 예전엔 그대로 돌려주고 5분 캐시해서,
                # 날씨(지오코더 없이 부름)가 적도 기준으로 나오고 그 사이 길찾기 출발지도 (0,0)이 됐다(감사 실측).
                # 캐시하지도 않는다 — 다음 호출(지오코더 있는 길찾기)이 다시 시도할 수 있게.
                return None, ConfidenceLevel.LOW, "주소(%s)의 좌표를 아직 모릅니다" % location.address
        
        # 캐시 저장
        if location:
            self._current_location_cache = (location, time.time())
            return location, location.accuracy_level, location.address
        
        return None, ConfidenceLevel.LOW, "위치 정보 없음"
    
    def set_manual_location(self, address: str, lat: float, lng: float):
        """
        수동 위치 저장
        
        Args:
            address: 주소 또는 장소명
            lat: 위도
            lng: 경도
        """
        try:
            conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
            cursor = conn.cursor()
            
            cursor.execute("""
                INSERT INTO location_history (address, lat, lng, source, created_at)
                VALUES (?, ?, ?, 'MANUAL', ?)
            """, (address, lat, lng, datetime.now().isoformat()))
            
            conn.commit()
            conn.close()
            
            # 캐시 무효화
            self._current_location_cache = None
            
            logger.info(f"수동 위치 저장 완료: {address}")
        except Exception as e:
            logger.error(f"수동 위치 저장 실패: {e}")
    
    def get_accuracy_warning_message(self, accuracy_level: ConfidenceLevel) -> Optional[str]:
        """
        정확도 레벨 기반 안내 메시지 생성
        
        Args:
            accuracy_level: 정확도 레벨
            
        Returns:
            안내 메시지 또는 None
        """
        if accuracy_level == ConfidenceLevel.LOW:
            return "현재 위치가 대략적이라 오차가 있을 수 있어요. 출발지를 '회사/집'으로 고정할까요?"
        return None


