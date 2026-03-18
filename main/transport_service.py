"""
교통 정보 서비스 모듈
경로 정보 조회, 일정 연동, auto 모드 추천, 출발 시간 역산
"""
import logging
from typing import Optional, List, Dict, Any
from datetime import datetime, timedelta

from .transport_dto import (
    TransportResultDTO, LocationDTO, RouteCandidateDTO,
    TransportMode, ConfidenceLevel, LocationSource
)
from .naver_api_client import NaverAPIClient
from .location_service import LocationService

logger = logging.getLogger(__name__)


class TransportService:
    """교통 정보 서비스"""
    
    def __init__(self, naver_client: NaverAPIClient, location_service: LocationService,
                 calendar_service=None, config: Optional[Dict[str, Any]] = None):
        """
        Args:
            naver_client: 네이버 API 클라이언트
            location_service: 위치 서비스
            calendar_service: 캘린더 서비스 (선택적)
            config: 설정 딕셔너리
        """
        self.naver_client = naver_client
        self.location_service = location_service
        self.calendar_service = calendar_service
        
        # 설정 기본값
        self.config = config or {}
        transport_config = self.config.get("transport", {})
        
        self.default_buffer_minutes = transport_config.get("default_buffer_minutes", 10)
        self.max_iterations = transport_config.get("max_departure_calculation_iterations", 3)
        self.default_all_day_time = transport_config.get("default_departure_time_for_all_day", "09:00")
        self.previous_event_window_hours = transport_config.get("previous_event_time_window_hours", 3)
        self.enable_continuous_movement = transport_config.get("enable_continuous_movement", False)
        
        # auto 모드 우선순위 가중치
        auto_priority = transport_config.get("auto_mode_priority", {})
        self.arrival_time_risk_weight = auto_priority.get("arrival_time_risk_weight", 1.0)
        self.duration_stability_weight = auto_priority.get("duration_stability_weight", 0.8)
        self.confidence_weight = auto_priority.get("confidence_weight", 0.6)
        self.transfer_count_weight = auto_priority.get("transfer_count_weight", 0.4)
        self.user_preference_weight = auto_priority.get("user_preference_weight", 0.2)
        
        # 재질문 임계값
        reask_config = transport_config.get("reask_thresholds", {})
        self.poi_score_diff_percent = reask_config.get("poi_score_diff_percent", 10)
        self.low_confidence_always_reask = reask_config.get("low_confidence_always_reask", True)
        self.impossible_time_always_reask = reask_config.get("impossible_time_always_reask", True)
    
    def _get_origin_from_previous_event(self, target_event_time: datetime) -> Optional[LocationDTO]:
        """
        직전 일정의 location을 출발지로 사용
        
        Args:
            target_event_time: 목표 일정 시간
            
        Returns:
            LocationDTO 또는 None
        """
        if not self.calendar_service:
            return None
        
        try:
            # 같은 날 또는 시간 간격 내 일정 조회
            time_min = target_event_time - timedelta(hours=self.previous_event_window_hours)
            time_max = target_event_time
            
            events = self.calendar_service.get_events(time_min, time_max)
            
            # 시간 순으로 정렬하여 가장 가까운 이전 일정 찾기
            previous_event = None
            for event in sorted(events, key=lambda e: self._parse_event_time(e) or datetime.min, reverse=True):
                event_time = self._parse_event_time(event)
                if event_time and event_time < target_event_time:
                    location = event.get('location', '')
                    if location:
                        previous_event = event
                        break
            
            if previous_event:
                location_str = previous_event.get('location', '')
                # 네이버 API로 좌표 변환
                location_dto = self.naver_client.address_to_coords(location_str)
                if location_dto:
                    location_dto.source = LocationSource.CALENDAR
                    return location_dto
        except Exception as e:
            logger.error(f"직전 일정 location 조회 실패: {e}")
        
        return None
    
    def _parse_event_time(self, event: Dict[str, Any]) -> Optional[datetime]:
        """이벤트 시간 파싱"""
        try:
            start = event.get('start', {})
            if 'dateTime' in start:
                event_time = datetime.fromisoformat(start['dateTime'].replace('Z', '+00:00'))
                if event_time.tzinfo:
                    event_time = event_time.astimezone()
                return event_time.replace(tzinfo=None)
            elif 'date' in start:
                event_time = datetime.fromisoformat(start['date'])
                return event_time
        except Exception as e:
            logger.debug(f"이벤트 시간 파싱 실패: {e}")
        return None
    
    def _get_origin(self, target_event_time: Optional[datetime] = None) -> LocationDTO:
        """
        출발지 결정 (우선순위 적용)
        
        Args:
            target_event_time: 목표 일정 시간 (직전 일정 조회용)
            
        Returns:
            LocationDTO
        """
        # 1순위: 직전 일정의 location (시간 간격 필터 적용)
        if target_event_time:
            origin = self._get_origin_from_previous_event(target_event_time)
            if origin:
                return origin
        
        # 2순위: 현재 위치
        current_location, _, _ = self.location_service.get_current_location(self.naver_client)
        if current_location:
            return current_location
        
        # 3순위: 기본 위치 (home/work)
        default_location = self.location_service._get_default_location()
        if default_location:
            # 좌표 변환
            geocoded = self.naver_client.address_to_coords(default_location.address)
            if geocoded:
                return geocoded
        
        # 최후: 기본값 (서울시청)
        return LocationDTO(
            lat=37.5665,
            lng=126.9780,
            address="서울특별시 중구 세종대로 110",
            accuracy_level=ConfidenceLevel.LOW,
            source=LocationSource.DEFAULT
        )
    
    def _get_destination_from_calendar(self, event_time: Optional[datetime] = None) -> Optional[LocationDTO]:
        """
        일정에서 목적지 추출
        
        Args:
            event_time: 일정 시간 (None이면 오늘 일정)
            
        Returns:
            LocationDTO 또는 None
        """
        if not self.calendar_service:
            return None
        
        try:
            target_event = None  # 초기화
            
            if event_time:
                # 특정 시간의 일정 조회
                time_min = event_time.replace(hour=0, minute=0, second=0)
                time_max = event_time.replace(hour=23, minute=59, second=59)
                events = self.calendar_service.get_events(time_min, time_max)
                
                # 가장 가까운 일정 찾기
                min_diff = timedelta.max
                for event in events:
                    event_time_parsed = self._parse_event_time(event)
                    if event_time_parsed:
                        diff = abs((event_time_parsed - event_time).total_seconds())
                        if diff < min_diff.total_seconds():
                            min_diff = timedelta(seconds=diff)
                            target_event = event
            else:
                # 오늘 일정
                events = self.calendar_service.get_today_events()
                if events:
                    target_event = events[0]  # 첫 번째 일정
            
            if target_event:
                location_str = target_event.get('location', '')
                if location_str:
                    location_dto = self.naver_client.address_to_coords(location_str)
                    if location_dto:
                        location_dto.source = LocationSource.CALENDAR
                        return location_dto
        except Exception as e:
            logger.error(f"일정에서 목적지 추출 실패: {e}")
        
        return None
    
    def calculate_departure_time(self, arrival_time: datetime, buffer_minutes: int = None,
                                mode: TransportMode = TransportMode.DRIVING) -> Optional[datetime]:
        """
        출발 시간 역산 (고정점 문제 해결)
        
        Args:
            arrival_time: 도착 시간
            buffer_minutes: 여유 시간 (분)
            mode: 교통편 모드
            
        Returns:
            출발 시간 또는 None
        """
        if buffer_minutes is None:
            buffer_minutes = self.default_buffer_minutes
        
        # 초기 추정: 30분 소요 가정
        estimated_duration_minutes = 30
        departure_time = arrival_time - timedelta(minutes=estimated_duration_minutes + buffer_minutes)
        
        # 반복 계산 (최대 max_iterations회)
        for iteration in range(self.max_iterations):
            # 임시 출발지/목적지 (실제로는 나중에 결정)
            # 여기서는 단순화를 위해 None 반환하고 실제 경로 조회 시 계산
            pass
        
        return departure_time
    
    def _calculate_route_score(self, result: TransportResultDTO, arrival_time: Optional[datetime] = None) -> float:
        """
        경로 점수 계산 (auto 모드 추천용)
        
        Args:
            result: 경로 결과
            arrival_time: 목표 도착 시간
            
        Returns:
            점수 (높을수록 좋음)
        """
        score = 0.0
        
        # 1. arrival_time 있는 경우 → 지각 위험 최소화
        if arrival_time and result.arrival_time:
            time_diff = (result.arrival_time - arrival_time).total_seconds() / 60  # 분
            if time_diff <= 0:
                # 지각 위험 없음
                score += 100 * self.arrival_time_risk_weight
            elif time_diff <= 10:
                # 10분 이내 여유
                score += (10 - time_diff) * 10 * self.arrival_time_risk_weight
            else:
                # 여유가 많음 (점수 감소)
                score += max(0, 50 - time_diff) * self.arrival_time_risk_weight
        
        # 2. 소요 시간 ± 여유 버퍼 안정성
        duration_minutes = result.get_duration_minutes()
        # 안정적인 소요 시간 (너무 짧거나 길지 않음)
        if 10 <= duration_minutes <= 120:
            score += 50 * self.duration_stability_weight
        elif duration_minutes < 10:
            score += 30 * self.duration_stability_weight
        else:
            score += max(0, 50 - (duration_minutes - 120) / 10) * self.duration_stability_weight
        
        # 3. 신뢰도
        confidence_score = {
            ConfidenceLevel.HIGH: 100,
            ConfidenceLevel.MEDIUM: 50,
            ConfidenceLevel.LOW: 10
        }
        score += confidence_score.get(result.origin_confidence, 0) * self.confidence_weight
        score += confidence_score.get(result.destination_confidence, 0) * self.confidence_weight
        
        # 4. 환승 횟수 (transit 모드)
        if result.mode == TransportMode.TRANSIT and result.route_info.transfer_count is not None:
            transfer_penalty = result.route_info.transfer_count * 20
            score += max(0, 100 - transfer_penalty) * self.transfer_count_weight
        
        # 5. 사용자 선호 (설정 기반, 여기서는 간단히 처리)
        # 실제로는 사용자 설정에서 선호 교통편을 가져와야 함
        score += 10 * self.user_preference_weight
        
        return score
    
    def get_route_info(self, destination: Optional[str] = None,
                      arrival_time: Optional[datetime] = None,
                      departure_time: Optional[datetime] = None,
                      mode: TransportMode = TransportMode.AUTO,
                      buffer_minutes: Optional[int] = None,
                      use_calendar: bool = True) -> Optional[TransportResultDTO]:
        """
        경로 정보 조회
        
        Args:
            destination: 목적지 (주소 또는 장소명)
            arrival_time: 도착 시간
            departure_time: 출발 시간
            mode: 교통편 모드
            buffer_minutes: 여유 시간 (분)
            use_calendar: 일정 연동 여부
            
        Returns:
            TransportResultDTO 또는 None
        """
        # 목적지 결정
        dest_location = None
        
        if use_calendar and self.calendar_service:
            # 일정에서 목적지 추출 시도
            dest_location = self._get_destination_from_calendar(arrival_time)
        
        if not dest_location and destination:
            # 사용자 입력 목적지
            dest_location = self.naver_client.address_to_coords(destination)
        
        if not dest_location:
            logger.warning("목적지를 찾을 수 없습니다.")
            return None
        
        # 출발지 결정
        origin = self._get_origin(arrival_time)
        
        # arrival_time 기반 출발 시간 역산
        if arrival_time and not departure_time:
            # 초기 추정
            estimated_duration_minutes = 30
            if buffer_minutes is None:
                buffer_minutes = self.default_buffer_minutes
            
            departure_time = arrival_time - timedelta(minutes=estimated_duration_minutes + buffer_minutes)
            
            # 반복 계산 (고정점 문제 해결)
            for iteration in range(self.max_iterations):
                # 경로 조회 (임시로 driving 모드 사용)
                temp_result = self.naver_client.get_driving_route(origin, dest_location, departure_time)
                if temp_result:
                    actual_duration_minutes = temp_result.get_duration_minutes()
                    new_departure_time = arrival_time - timedelta(minutes=actual_duration_minutes + buffer_minutes)
                    
                    # 수렴 확인 (1분 이내 차이)
                    if abs((new_departure_time - departure_time).total_seconds()) < 60:
                        departure_time = new_departure_time
                        break
                    
                    departure_time = new_departure_time
        
        # 교통편별 경로 조회
        if mode == TransportMode.AUTO:
            # 모든 교통편 조회 후 추천
            candidates = []
            
            # 자동차
            driving_result = self.naver_client.get_driving_route(origin, dest_location, departure_time)
            if driving_result:
                candidates.append(driving_result)
            
            # 대중교통 (arrival_time을 departure_time으로 변환)
            if arrival_time and not departure_time:
                # 역산으로 departure_time 계산
                transit_departure = self.calculate_departure_time(arrival_time, buffer_minutes, TransportMode.TRANSIT)
            else:
                transit_departure = departure_time
            
            transit_result = self.naver_client.get_transit_route(origin, dest_location, transit_departure)
            if transit_result:
                candidates.append(transit_result)
            
            # 도보 (짧은 거리만)
            walking_result = self.naver_client.get_walking_route(origin, dest_location)
            if walking_result and walking_result.get_distance_km() < 5:  # 5km 이하만
                candidates.append(walking_result)
            
            # 점수 계산 및 추천
            if candidates:
                scored_candidates = [(self._calculate_route_score(c, arrival_time), c) for c in candidates]
                scored_candidates.sort(key=lambda x: x[0], reverse=True)
                
                best_result = scored_candidates[0][1]
                best_score = scored_candidates[0][0]
                
                # 추천 이유 생성
                reason_parts = []
                if arrival_time:
                    reason_parts.append("지각 위험 최소화")
                if best_result.route_info.transfer_count and best_result.route_info.transfer_count == 0:
                    reason_parts.append("환승 없음")
                if best_result.origin_confidence == ConfidenceLevel.HIGH:
                    reason_parts.append("출발지 정확도 높음")
                
                best_result.recommendation = f"{best_result.mode.value} 모드 추천: " + ", ".join(reason_parts) if reason_parts else f"{best_result.mode.value} 모드가 가장 적합합니다."
                
                return best_result
            
            return None
        elif mode == TransportMode.DRIVING:
            return self.naver_client.get_driving_route(origin, dest_location, departure_time)
        elif mode == TransportMode.TRANSIT:
            # arrival_time을 departure_time으로 변환
            if arrival_time and not departure_time:
                transit_departure = self.calculate_departure_time(arrival_time, buffer_minutes, TransportMode.TRANSIT)
            else:
                transit_departure = departure_time
            return self.naver_client.get_transit_route(origin, dest_location, transit_departure)
        elif mode == TransportMode.WALK:
            return self.naver_client.get_walking_route(origin, dest_location)
        
        return None
    
    def should_reask(self, result: Optional[TransportResultDTO], 
                    destination_candidates: Optional[List[LocationDTO]] = None) -> bool:
        """
        재질문 필요 여부 판단
        
        Args:
            result: 경로 결과
            destination_candidates: 목적지 후보 리스트 (여러 개인 경우)
            
        Returns:
            재질문 필요 여부
        """
        # 목적지 confidence가 LOW이고 재질문 설정이 켜져 있으면
        if result and result.destination_confidence == ConfidenceLevel.LOW:
            if self.low_confidence_always_reask:
                return True
        
        # POI 후보가 여러 개이고 점수 차이가 작으면
        if destination_candidates and len(destination_candidates) >= 2:
            # 간단히 첫 번째와 두 번째의 거리 차이로 판단
            # 실제로는 점수 차이를 확인해야 하지만 여기서는 간단히 처리
            pass
        
        # 시간이 논리적으로 불가능하면
        if result and result.departure_time and result.arrival_time:
            if result.departure_time > result.arrival_time:
                if self.impossible_time_always_reask:
                    return True
        
        return False
    
    def format_route_info(self, result: TransportResultDTO) -> str:
        """
        경로 정보를 자연어로 포맷팅
        
        Args:
            result: 경로 결과
            
        Returns:
            포맷팅된 문자열
        """
        lines = []
        
        # 기본 정보
        lines.append(f"📍 출발지: {result.origin.address}")
        lines.append(f"🎯 목적지: {result.destination.address}")
        lines.append(f"🚗 교통편: {result.mode.value}")
        
        if result.departure_time:
            lines.append(f"⏰ 출발 시간: {result.departure_time.strftime('%Y-%m-%d %H:%M')}")
        if result.arrival_time:
            lines.append(f"⏰ 도착 시간: {result.arrival_time.strftime('%Y-%m-%d %H:%M')}")
        
        lines.append(f"⏱️ 소요 시간: {result.get_duration_minutes()}분")
        lines.append(f"📏 거리: {result.get_distance_km():.1f}km")
        
        if result.mode == TransportMode.TRANSIT:
            if result.route_info.transfer_count is not None:
                lines.append(f"🔄 환승 횟수: {result.route_info.transfer_count}회")
            if result.route_info.fare:
                lines.append(f"💰 요금: {result.route_info.fare:,}원")
        
        # 추천 이유
        if result.recommendation:
            lines.append(f"💡 {result.recommendation}")
        
        # 경고 메시지
        if result.warnings:
            for warning in result.warnings:
                lines.append(f"⚠️ {warning}")
        
        # 정확도 안내
        if result.origin_confidence == ConfidenceLevel.LOW:
            warning_msg = self.location_service.get_accuracy_warning_message(ConfidenceLevel.LOW)
            if warning_msg:
                lines.append(f"ℹ️ {warning_msg}")
        
        return "\n".join(lines)

