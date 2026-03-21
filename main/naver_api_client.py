"""
네이버 지도 API 클라이언트
Geocoding, Local Search, Directions API 통신
"""
import logging
import requests
import time
from typing import Optional, Dict, Any, List, Tuple
from datetime import datetime, timedelta
from enum import Enum

from .transport_dto import LocationDTO, TransportResultDTO, RouteInfoDTO, TransportMode, ConfidenceLevel, LocationSource

logger = logging.getLogger(__name__)


class NaverAPIClient:
    """네이버 지도 API 클라이언트"""
    
    # API 엔드포인트
    GEOCODING_URL = "https://naveropenapi.apigw.ntruss.com/map-geocode/v2/geocode"
    LOCAL_SEARCH_URL = "https://openapi.naver.com/v1/search/local.json"
    DIRECTIONS_DRIVING_URL = "https://naveropenapi.apigw.ntruss.com/map-direction/v1/driving"
    DIRECTIONS_WALKING_URL = "https://naveropenapi.apigw.ntruss.com/map-direction/v1/walking"
    DIRECTIONS_TRANSIT_URL = "https://naveropenapi.apigw.ntruss.com/map-direction/v1/transit"
    
    def __init__(self, client_id: str, client_secret: str, 
                 search_client_id: Optional[str] = None, 
                 search_client_secret: Optional[str] = None,
                 timeout_sec: int = 10, retry: int = 3):
        """
        Args:
            client_id: 네이버 클라우드 플랫폼 Client ID (Maps API용)
            client_secret: 네이버 클라우드 플랫폼 Client Secret (Maps API용)
            search_client_id: 네이버 개발자 센터 Client ID (검색 API용, 선택적)
            search_client_secret: 네이버 개발자 센터 Client Secret (검색 API용, 선택적)
            timeout_sec: API 호출 타임아웃 (초)
            retry: 재시도 횟수
        """
        self.client_id = client_id
        self.client_secret = client_secret
        self.search_client_id = search_client_id
        self.search_client_secret = search_client_secret
        self.timeout = timeout_sec
        self.retry = retry
        
        # 캐시 (간단한 메모리 캐시)
        self._geocode_cache: Dict[str, Tuple[LocationDTO, float]] = {}  # query -> (result, timestamp)
        self._route_cache: Dict[str, Tuple[TransportResultDTO, float]] = {}  # key -> (result, timestamp)
        self._cache_ttl = 300  # 5분
    
    def _get_headers(self) -> Dict[str, str]:
        """API 요청 헤더 생성"""
        return {
            "X-NCP-APIGW-API-KEY-ID": self.client_id,
            "X-NCP-APIGW-API-KEY": self.client_secret
        }
    
    def _get_local_search_headers(self) -> Dict[str, str]:
        """Local Search API 요청 헤더 생성 (네이버 개발자 센터 API)"""
        if not self.search_client_id or not self.search_client_secret:
            logger.warning("검색 API 키가 설정되지 않아 Local Search를 사용할 수 없습니다.")
            return {}
        return {
            "X-Naver-Client-Id": self.search_client_id,
            "X-Naver-Client-Secret": self.search_client_secret
        }
    
    def _normalize_query(self, query: str) -> str:
        """쿼리 정규화 (캐시 키용)"""
        return query.strip().lower()
    
    def _get_time_bucket(self, dt: Optional[datetime], bucket_minutes: int = 5) -> int:
        """시간 버킷 계산 (캐시 키용)"""
        if dt is None:
            return 0
        # 5분 단위로 버킷팅
        total_minutes = dt.hour * 60 + dt.minute
        return (total_minutes // bucket_minutes) * bucket_minutes
    
    def _make_request(self, url: str, params: Dict[str, Any], headers: Dict[str, str], 
                     use_local_search_headers: bool = False) -> Optional[Dict[str, Any]]:
        """API 요청 실행 (재시도 로직 포함)"""
        request_headers = self._get_local_search_headers() if use_local_search_headers else self._get_headers()
        request_headers.update(headers)
        
        for attempt in range(self.retry):
            try:
                response = requests.get(url, params=params, headers=request_headers, timeout=self.timeout)
                response.raise_for_status()
                return response.json()
            except requests.exceptions.RequestException as e:
                if attempt == self.retry - 1:
                    logger.error(f"API 요청 실패 (최대 재시도 초과): {url}, {e}")
                    return None
                logger.warning(f"API 요청 실패 (재시도 {attempt + 1}/{self.retry}): {url}, {e}")
                time.sleep(0.5 * (attempt + 1))  # 지수 백오프
        return None
    
    def geocode(self, address: str) -> Optional[LocationDTO]:
        """
        주소를 좌표로 변환 (Geocoding API)
        
        Args:
            address: 주소 문자열
            
        Returns:
            LocationDTO 또는 None
        """
        # 캐시 확인
        cache_key = self._normalize_query(address)
        if cache_key in self._geocode_cache:
            result, timestamp = self._geocode_cache[cache_key]
            if time.time() - timestamp < self._cache_ttl:
                return result
        
        params = {"query": address}
        data = self._make_request(self.GEOCODING_URL, params, {})
        
        if not data or "addresses" not in data or not data["addresses"]:
            return None
        
        addr = data["addresses"][0]
        lat = float(addr.get("y", 0))
        lng = float(addr.get("x", 0))
        
        if lat == 0 and lng == 0:
            return None
        
        location = LocationDTO(
            lat=lat,
            lng=lng,
            address=addr.get("roadAddress") or addr.get("jibunAddress") or address,
            accuracy_level=ConfidenceLevel.HIGH,  # Geocoding은 일반적으로 높은 정확도
            source=LocationSource.MANUAL,
            geocode_source="geocode"
        )
        
        # 캐시 저장
        self._geocode_cache[cache_key] = (location, time.time())
        
        return location
    
    def local_search(self, query: str, current_location: Optional[LocationDTO] = None) -> List[LocationDTO]:
        """
        장소명/POI 검색 (Local Search API)
        
        Args:
            query: 검색어 (장소명, 역명 등)
            current_location: 현재 위치 (거리 기반 랭킹용)
            
        Returns:
            LocationDTO 리스트 (랭킹 적용)
        """
        params = {
            "query": query,
            "display": 10  # 최대 10개 결과
        }
        
        data = self._make_request(self.LOCAL_SEARCH_URL, params, {}, use_local_search_headers=True)
        
        if not data or "items" not in data:
            return []
        
        candidates = []
        for item in data.get("items", []):
            try:
                # Naver Local Search API는 좌표를 1e7배 정수로 반환 → 실수 변환
                lat = float(item.get("mapy", 0)) / 1e7
                lng = float(item.get("mapx", 0)) / 1e7
                
                if lat == 0 and lng == 0:
                    continue
                
                # 랭킹 점수 계산
                score = 0
                title = item.get("title", "").replace("<b>", "").replace("</b>", "")
                
                # 정확히 일치하는 이름 우선
                if query.lower() in title.lower():
                    score += 100
                
                # category가 지하철역/교통시설이면 가중치
                category = item.get("category", "")
                if "지하철역" in category or "교통시설" in category:
                    score += 50
                
                # 현재 위치와 가까우면 가중치
                if current_location:
                    # 간단한 거리 계산 (하버사인 공식 대신 간단한 유클리드 거리)
                    distance = ((lat - current_location.lat) ** 2 + (lng - current_location.lng) ** 2) ** 0.5
                    score += max(0, 30 - int(distance * 100))  # 거리가 가까울수록 높은 점수
                
                location = LocationDTO(
                    lat=lat,
                    lng=lng,
                    address=title,
                    accuracy_level=ConfidenceLevel.MEDIUM,  # Local Search는 중간 정확도
                    source=LocationSource.MANUAL,
                    geocode_source="local_search"
                )
                
                candidates.append((score, location))
            except (ValueError, KeyError) as e:
                logger.debug(f"Local Search 결과 파싱 오류: {e}")
                continue
        
        # 점수 순으로 정렬
        candidates.sort(key=lambda x: x[0], reverse=True)
        
        # 상위 2개 점수 차이 확인 (재질문 트리거용)
        if len(candidates) >= 2:
            score_diff_percent = abs(candidates[0][0] - candidates[1][0]) / max(candidates[0][0], 1) * 100
            if score_diff_percent < 10:  # 10% 미만 차이면 애매함
                logger.info(f"POI 후보 간 점수 차이가 작음: {score_diff_percent:.1f}%")
        
        return [loc for _, loc in candidates]
    
    def address_to_coords(self, address: str, current_location: Optional[LocationDTO] = None) -> Optional[LocationDTO]:
        """
        주소/장소명을 좌표로 변환 (하이브리드 접근)
        
        Args:
            address: 주소 또는 장소명
            current_location: 현재 위치 (Local Search 랭킹용)
            
        Returns:
            LocationDTO 또는 None
        """
        # 1차: Geocoding API 시도 (주소형 판별 기반)
        # 간단한 판별: 주소 형식 패턴 (시/도, 구/군, 동/읍/면 등 포함)
        is_likely_address = any(keyword in address for keyword in ["시", "도", "구", "군", "동", "읍", "면", "로", "길"])
        
        if is_likely_address:
            result = self.geocode(address)
            if result:
                return result
        
        # 2차: Local Search API 시도 (Geocoding 실패 시 또는 장소명 판별 시)
        candidates = self.local_search(address, current_location)
        if candidates:
            return candidates[0]  # 최고 점수 후보 반환
        
        # Geocoding을 아직 시도하지 않았다면 시도
        if not is_likely_address:
            result = self.geocode(address)
            if result:
                return result
        
        return None
    
    def get_driving_route(self, start: LocationDTO, end: LocationDTO, 
                         departure_time: Optional[datetime] = None) -> Optional[TransportResultDTO]:
        """
        자동차 경로 조회
        
        Args:
            start: 출발지
            end: 목적지
            departure_time: 출발 시간
            
        Returns:
            TransportResultDTO 또는 None
        """
        # 캐시 키 생성
        time_bucket = self._get_time_bucket(departure_time)
        cache_key = f"driving:{start.lat},{start.lng}:{end.lat},{end.lng}:{time_bucket}"
        
        if cache_key in self._route_cache:
            result, timestamp = self._route_cache[cache_key]
            if time.time() - timestamp < self._cache_ttl:
                return result
        
        params = {
            "start": f"{start.lng},{start.lat}",
            "goal": f"{end.lng},{end.lat}",
            "option": "trafast"  # 최단 시간
        }
        
        if departure_time:
            params["departure_time"] = departure_time.strftime("%Y%m%d%H%M")
        
        data = self._make_request(self.DIRECTIONS_DRIVING_URL, params, {})
        
        if not data or "route" not in data or not data["route"]["traoptimal"]:
            return None
        
        route = data["route"]["traoptimal"][0]
        summary = route["summary"]
        
        distance = summary.get("distance", 0)
        duration = summary.get("duration", 0)
        
        # 경로 단계 추출
        steps = []
        for leg in route.get("path", []):
            for step in leg:
                steps.append(f"({step[0]}, {step[1]})")
        
        route_info = RouteInfoDTO(
            distance_meters=distance,
            duration_seconds=duration // 1000,  # 밀리초를 초로 변환
            steps=steps[:10]  # 최대 10개만
        )
        
        result = TransportResultDTO(
            origin=start,
            destination=end,
            mode=TransportMode.DRIVING,
            departure_time=departure_time,
            arrival_time=departure_time + timedelta(seconds=route_info.duration_seconds) if departure_time else None,
            route_info=route_info,
            origin_confidence=start.accuracy_level,
            destination_confidence=end.accuracy_level,
            data_source="driving+geocode" if start.geocode_source == "geocode" else "driving+local_search",
            warnings=[]
        )
        
        # 캐시 저장
        self._route_cache[cache_key] = (result, time.time())
        
        return result
    
    def get_walking_route(self, start: LocationDTO, end: LocationDTO) -> Optional[TransportResultDTO]:
        """
        도보 경로 조회
        
        Args:
            start: 출발지
            end: 목적지
            
        Returns:
            TransportResultDTO 또는 None
        """
        params = {
            "start": f"{start.lng},{start.lat}",
            "goal": f"{end.lng},{end.lat}"
        }
        
        data = self._make_request(self.DIRECTIONS_WALKING_URL, params, {})
        
        if not data or "route" not in data or not data["route"]["traoptimal"]:
            return None
        
        route = data["route"]["traoptimal"][0]
        summary = route["summary"]
        
        distance = summary.get("distance", 0)
        duration = summary.get("duration", 0)
        
        steps = []
        for leg in route.get("path", []):
            for step in leg:
                steps.append(f"({step[0]}, {step[1]})")
        
        route_info = RouteInfoDTO(
            distance_meters=distance,
            duration_seconds=duration // 1000,
            steps=steps[:10]
        )
        
        return TransportResultDTO(
            origin=start,
            destination=end,
            mode=TransportMode.WALK,
            departure_time=None,
            arrival_time=None,
            route_info=route_info,
            origin_confidence=start.accuracy_level,
            destination_confidence=end.accuracy_level,
            data_source="walk+geocode" if start.geocode_source == "geocode" else "walk+local_search",
            warnings=[]
        )
    
    def get_transit_route(self, start: LocationDTO, end: LocationDTO,
                         departure_time: Optional[datetime] = None) -> Optional[TransportResultDTO]:
        """
        대중교통 경로 조회
        
        Args:
            start: 출발지
            end: 목적지
            departure_time: 출발 시간 (arrival_time은 역산으로 변환 후 호출)
            
        Returns:
            TransportResultDTO 또는 None
        """
        params = {
            "start": f"{start.lng},{start.lat}",
            "goal": f"{end.lng},{end.lat}",
            "option": "fastest"  # 최단 시간
        }
        
        if departure_time:
            params["departure_time"] = departure_time.strftime("%Y%m%d%H%M")
        
        data = self._make_request(self.DIRECTIONS_TRANSIT_URL, params, {})
        
        if not data or "route" not in data or not data["route"]["transit"]:
            return None
        
        route = data["route"]["transit"][0]
        summary = route["summary"]
        
        distance = summary.get("distance", 0)
        duration = summary.get("duration", 0)
        fare = summary.get("fare", {}).get("regular", {}).get("totalFare", 0)
        transfer_count = summary.get("transferCount", 0)
        
        # 경로 단계 추출
        steps = []
        for leg in route.get("path", []):
            if "subPath" in leg:
                for subpath in leg["subPath"]:
                    if "lane" in subpath:
                        lane = subpath["lane"][0]
                        steps.append(f"{lane.get('name', '')} {lane.get('type', '')}")
        
        route_info = RouteInfoDTO(
            distance_meters=distance,
            duration_seconds=duration // 1000,
            steps=steps[:10],
            transfer_count=transfer_count,
            fare=fare
        )
        
        return TransportResultDTO(
            origin=start,
            destination=end,
            mode=TransportMode.TRANSIT,
            departure_time=departure_time,
            arrival_time=departure_time + timedelta(seconds=route_info.duration_seconds) if departure_time else None,
            route_info=route_info,
            origin_confidence=start.accuracy_level,
            destination_confidence=end.accuracy_level,
            data_source="transit+geocode" if start.geocode_source == "geocode" else "transit+local_search",
            warnings=[]
        )

