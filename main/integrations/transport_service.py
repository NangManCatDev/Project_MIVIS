"""
교통 정보 서비스 모듈
경로 정보 조회, 일정 연동, auto 모드 추천, 출발 시간 역산
"""
import logging
from collections import OrderedDict
from typing import Optional, List, Dict, Any
from datetime import datetime, timedelta

from .transport_dto import (
    TransportResultDTO, LocationDTO,
    TransportMode, ConfidenceLevel, LocationSource
)
from .location_service import LocationService

logger = logging.getLogger(__name__)


class TransportService:
    """교통 정보 서비스"""
    
    # 지도에 그릴 경로를 담아 두는 고리의 크기. 대화가 길어져도 옛 말풍선의 지도가
    # 다시 그려질 수 있어야 해서(스크롤·탭 전환) 몇 개는 남긴다.
    ROUTE_REGISTRY_MAX = 20

    # 사용자에게 보이는 교통편 이름. enum 값(transit/driving)은 영어라 그대로 쓰면
    # "transit 모드 추천" 처럼 답변에 영어가 섞여 나간다.
    _MODE_LABELS = {
        TransportMode.DRIVING: "🚗 자동차",
        TransportMode.TRANSIT: "🚇 대중교통",
        TransportMode.WALK: "🚶 도보",
    }

    def __init__(self, map_client, location_service: LocationService,
                 calendar_service=None, config: Optional[Dict[str, Any]] = None,
                 transit_client=None):
        """
        Args:
            map_client: 장소 검색(지오코딩) + 자동차·도보 경로 클라이언트.
                address_to_coords / get_driving_route / get_walking_route 세 메서드를
                제공하면 된다(현재 KakaoMapClient). 이 클래스는 어느 구현인지 모른다 —
                공급자 교체 지점은 app._build_kakao_clients 한 곳이다.
            location_service: 위치 서비스
            calendar_service: 캘린더 서비스 (선택적)
            config: 설정 딕셔너리
            transit_client: 대중교통 클라이언트 (선택적).
                get_transit_route(start, end, departure_time, arrival_time) 계약만
                지키면 된다(현재 KakaoTransitClient).
                None 이면 대중교통은 아예 후보에 오르지 않는다.
        """
        self.map_client = map_client
        self.location_service = location_service
        self.calendar_service = calendar_service
        self.transit_client = transit_client

        # route_id → 지도 렌더링용 데이터. chat.js 가 [[ROUTE:id]] 를 보고 되받아 간다.
        self._route_registry: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
        self._route_seq = 0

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
                location_dto = self.map_client.address_to_coords(location_str)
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
        current_location, _, _ = self.location_service.get_current_location(self.map_client)
        if current_location:
            return current_location
        
        # 3순위: 기본 위치 (home/work)
        default_location = self.location_service._get_default_location()
        if default_location:
            # 좌표 변환
            geocoded = self.map_client.address_to_coords(default_location.address)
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
                    location_dto = self.map_client.address_to_coords(location_str)
                    if location_dto:
                        location_dto.source = LocationSource.CALENDAR
                        return location_dto
        except Exception as e:
            logger.error(f"일정에서 목적지 추출 실패: {e}")
        
        return None
    
    def calculate_departure_time(self, arrival_time: datetime,
                                 origin: LocationDTO, destination: LocationDTO,
                                 buffer_minutes: int = None,
                                 mode: TransportMode = TransportMode.DRIVING) -> Optional[datetime]:
        """도착 시각에서 출발 시각을 역산한다.

        고정점 문제다 — 자동차는 **언제 출발하느냐가 얼마나 걸리는지를 바꾼다**(교통량).
        그래서 추정 출발시각으로 조회 → 나온 소요시간으로 출발시각을 다시 계산 →
        1분 이내로 수렴할 때까지 반복한다.

        (예전엔 이 함수의 반복 루프 본문이 `pass` 뿐이라 언제나 `도착 - 40분` 이라는
         상수를 돌려줬다. 대중교통 모드가 이 함수를 타고 있어서, 거리와 무관하게 늘
         40분 전이라는 가짜 출발시각이 나가고 있었다.)

        Args:
            arrival_time: 목표 도착 시각
            origin: 출발지
            destination: 목적지
            buffer_minutes: 여유 시간 (분)
            mode: 교통편 모드

        Returns:
            권장 출발 시각. 경로를 못 찾으면 None.
        """
        if buffer_minutes is None:
            buffer_minutes = self.default_buffer_minutes

        # 대중교통은 시각표를 반영하지 않는다(카카오가 출발시각 파라미터를 안 받는다).
        # 언제 물어도 같은 평균 소요시간이 오므로 반복은 순수한 낭비다 — 한 번이면 끝.
        if mode == TransportMode.TRANSIT:
            if not self.transit_client:
                return None
            result = self.transit_client.get_transit_route(origin, destination)
            if not result:
                return None
            return arrival_time - timedelta(
                minutes=result.get_duration_minutes() + buffer_minutes)

        # 자동차: 30분 가정으로 시작해 실측 소요시간으로 수렴시킨다.
        departure_time = arrival_time - timedelta(minutes=30 + buffer_minutes)

        for _ in range(self.max_iterations):
            result = self.map_client.get_driving_route(origin, destination, departure_time)
            if not result:
                return None

            new_departure = arrival_time - timedelta(
                minutes=result.get_duration_minutes() + buffer_minutes)

            if abs((new_departure - departure_time).total_seconds()) < 60:
                return new_departure          # 수렴
            departure_time = new_departure

        return departure_time

    # ─── 출발지·목적지 확정 ──────────────────────────────────────────────────
    def _resolve_destination(self, destination: Optional[str],
                             arrival_time: Optional[datetime],
                             use_calendar: bool) -> Optional[LocationDTO]:
        """목적지 확정. **사용자가 말한 목적지가 언제나 캘린더보다 우선한다.**

        예전엔 순서가 반대였다 — use_calendar 가 기본 True 라서 캘린더 일정 장소를 먼저
        잡고, `if not dest_location and destination` 이라 사용자가 준 destination 이
        통째로 무시됐다. "일정 장소에서 혜화역까지" 처럼 **일정이 출발지인** 질문에서
        목적지가 일정 장소로 뒤바뀌어, 방향이 정반대인 경로가 나갔다.
        캘린더는 목적지를 아예 말하지 않았을 때의 폴백이다.
        """
        if destination:
            resolved = self.map_client.address_to_coords(destination)
            if resolved:
                return resolved
            logger.warning("목적지 '%s' 를 좌표로 변환하지 못했습니다.", destination)
            return None

        if use_calendar and self.calendar_service:
            return self._get_destination_from_calendar(arrival_time)

        return None

    def _resolve_origin(self, origin: Optional[str],
                        arrival_time: Optional[datetime]) -> LocationDTO:
        """출발지 확정. 명시 출발지가 최우선, 없으면 기존 우선순위."""
        if origin:
            resolved = self.map_client.address_to_coords(origin)
            if resolved:
                resolved.source = LocationSource.MANUAL
                return resolved
            logger.warning("출발지 '%s' 를 좌표로 변환하지 못해 자동 추정으로 넘어갑니다.", origin)

        return self._get_origin(arrival_time)

    # ─── 지도 렌더링용 경로 보관 ────────────────────────────────────────────
    def _register_route(self, result: TransportResultDTO) -> str:
        """결과를 고리에 넣고 route_id 를 붙인다.

        좌표열을 LLM 답변에 실어 보내지 않기 위한 우회다 — 자동차 경로 하나가 좌표
        900쌍이 넘어서 토큰으로도 못 나르고, LLM 이 그걸 정확히 옮겨 적을 리도 없다.
        답변에는 짧은 [[ROUTE:r3]] 만 싣고, 실제 좌표는 chat.js 가 이 id 로 받아 간다.
        """
        self._route_seq += 1
        route_id = f"r{self._route_seq}"

        coords = result.route_info.path_coords or []
        self._route_registry[route_id] = {
            "route_id": route_id,
            "mode": result.mode.value,
            "coords": [[lat, lng] for lat, lng in coords],
            "origin": {
                "lat": result.origin.lat, "lng": result.origin.lng,
                "label": result.origin.address,
            },
            "destination": {
                "lat": result.destination.lat, "lng": result.destination.lng,
                "label": result.destination.address,
            },
            "duration_minutes": result.get_duration_minutes(),
            "distance_km": round(result.get_distance_km(), 1),
            "departure_time": result.departure_time.strftime("%H:%M") if result.departure_time else None,
            "arrival_time": result.arrival_time.strftime("%H:%M") if result.arrival_time else None,
            "transfer_count": result.route_info.transfer_count,
            "fare": result.route_info.fare,
            "steps": list(result.route_info.steps or []),
            # 카드가 줄로 그리는 구조화 단계(동작/부연/거리). 없으면 chat.js 가
            # steps(문자열)로 떨어진다 — 네이버 클라이언트 등 구형 경로 대비.
            "steps_detail": list(result.route_info.steps_detail or []),
            # '지도에서 보기' — 없으면 chat.js 가 버튼을 숨긴다.
            "landing_url": result.landing_url,

            # ── 경로 카드용 ──────────────────────────────────────────────
            "mode_label": self._MODE_LABELS.get(result.mode, result.mode.value),
            "traffic": result.route_info.traffic or None,
            "toll_gates": result.route_info.toll_gates,
            "main_roads": [[n, m] for n, m in (result.route_info.main_roads or [])],
            "alternatives": result.alternatives or [],
            "buffer_minutes": result.buffer_minutes,
            # 출발지가 IP 추정이면 카드 하단에 그 사실을 적는다(정확도 안내).
            "origin_estimated": result.origin.source == LocationSource.IP
                                or result.origin_confidence == ConfidenceLevel.LOW,
        }

        while len(self._route_registry) > self.ROUTE_REGISTRY_MAX:
            self._route_registry.popitem(last=False)   # 가장 오래된 것부터 버린다

        result.route_id = route_id
        return route_id

    def get_route_geometry(self, route_id: str) -> Optional[Dict[str, Any]]:
        """route_id 로 지도 렌더링 데이터를 돌려준다(JsApi → chat.js)."""
        return self._route_registry.get(route_id)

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
    
    def _route_for_mode(self, mode: TransportMode,
                        origin: LocationDTO, dest: LocationDTO,
                        arrival_time: Optional[datetime],
                        departure_time: Optional[datetime],
                        buffer_minutes: int) -> Optional[TransportResultDTO]:
        """한 가지 교통편으로 경로를 구한다. 시각 계산 규칙을 여기 한 곳에만 둔다.

        시각 필드의 뜻(format_route_info 와 반드시 같아야 한다):
          departure_time = 권장 출발 시각 = 목표 도착 - 소요시간 - 버퍼
          arrival_time   = 목표 도착 시각(사용자가 준 값). 출발시각만 주어졌으면 예상 도착.
        즉 버퍼만큼 일찍 도착하도록 출발시각을 당긴다 — 그게 "넉넉하게" 의 정의다.
        """
        if mode == TransportMode.TRANSIT:
            if not self.transit_client:
                return None
            result = self.transit_client.get_transit_route(
                origin, dest, departure_time=departure_time, arrival_time=arrival_time)
            if result and arrival_time and not departure_time:
                # 공급자는 버퍼를 모른다(도착 - 소요시간까지만 계산해 준다). 여기서 당긴다.
                # ⚠ 출발시각만 당기고 끝내면 arrival_time 에 **목표** 도착이 남는다.
                #   자동차 쪽은 같은 자리에 **예상** 도착이 들어가 있어서, 같은 필드가
                #   교통편에 따라 다른 뜻이 된다("예상 도착 시각" 이라고 찍히는데 실제로는
                #   버퍼만큼 일찍 도착). 두 모드가 같은 뜻을 갖도록 여기서 다시 맞춘다.
                duration = timedelta(seconds=result.route_info.duration_seconds)
                result.departure_time = arrival_time - duration - timedelta(minutes=buffer_minutes)
                result.arrival_time = result.departure_time + duration
            return result

        if mode == TransportMode.WALK:
            # 카카오는 실제로 준다. 네이버 클라이언트가 꽂혀 있으면 늘 None 이 온다.
            return self.map_client.get_walking_route(origin, dest)

        if mode != TransportMode.DRIVING:
            return None

        # 자동차: 도착시각이 주어졌으면 출발시각을 수렴시켜 구한 뒤 그 시각으로 재조회한다.
        if arrival_time and not departure_time:
            departure_time = self.calculate_departure_time(
                arrival_time, origin, dest, buffer_minutes, TransportMode.DRIVING)
            if departure_time is None:
                return None

        # arrival_time 을 여기서 덮어쓰지 않는다. DTO 의 arrival_time 은 **예상 도착**이고
        # (departure + 소요시간 = 목표 - 버퍼), 목표 도착 시각으로 덮으면 _calculate_route_score
        # 의 지각 위험 항이 모든 후보에 대해 항상 0 이 되어 AUTO 비교가 무의미해진다.
        return self.map_client.get_driving_route(origin, dest, departure_time)

    def get_route_info(self, destination: Optional[str] = None,
                      origin: Optional[str] = None,
                      arrival_time: Optional[datetime] = None,
                      departure_time: Optional[datetime] = None,
                      mode: TransportMode = TransportMode.AUTO,
                      buffer_minutes: Optional[int] = None,
                      use_calendar: bool = True) -> Optional[TransportResultDTO]:
        """
        경로 정보 조회

        Args:
            destination: 목적지 (주소 또는 장소명). 주면 캘린더보다 **우선**한다.
            origin: 출발지 (주소 또는 장소명). 없으면 직전 일정 → 현재 위치 → 집/회사 순.
            arrival_time: 목표 도착 시각
            departure_time: 출발 시각
            mode: 교통편 모드
            buffer_minutes: 여유 시간 (분)
            use_calendar: 목적지를 말하지 않았을 때 캘린더 일정을 목적지로 쓸지

        Returns:
            TransportResultDTO 또는 None
        """
        if buffer_minutes is None:
            buffer_minutes = self.default_buffer_minutes

        dest_location = self._resolve_destination(destination, arrival_time, use_calendar)
        if not dest_location:
            logger.warning("목적지를 찾을 수 없습니다.")
            return None

        origin_location = self._resolve_origin(origin, arrival_time)

        # 버퍼는 '도착 시각에서 역산할 때' 만 의미가 있다. 출발 시각을 직접 준 경우엔
        # 당길 것이 없으므로 None 으로 둬서 답변에 "여유 N분" 이 붙지 않게 한다.
        applied_buffer = buffer_minutes if (arrival_time and not departure_time) else None

        if mode != TransportMode.AUTO:
            result = self._route_for_mode(
                mode, origin_location, dest_location, arrival_time, departure_time, buffer_minutes)
            if result:
                # 도보는 도착·출발 시각을 계산하지 않는다 — 그런데 여유만 붙어 '권장 출발' 없이 '여유 10분 포함'이
                # 나왔다(감사). 시각을 안 셌으면 여유도 없다.
                result.buffer_minutes = None if mode == TransportMode.WALK else applied_buffer
                self._annotate_unavailable(result)
                self._attach_alternatives(result)
                self._register_route(result)
            return result

        # AUTO: 가능한 교통편을 모두 구해 점수로 고른다.
        candidates: List[TransportResultDTO] = []

        driving = self._route_for_mode(
            TransportMode.DRIVING, origin_location, dest_location,
            arrival_time, departure_time, buffer_minutes)
        if driving:
            candidates.append(driving)

        transit = self._route_for_mode(
            TransportMode.TRANSIT, origin_location, dest_location,
            arrival_time, departure_time, buffer_minutes)
        if transit:
            candidates.append(transit)

        # 도보는 가까울 때만 후보다. 5km 를 걸어가라는 답은 아무도 원하지 않는다.
        # (네이버 클라이언트가 꽂혀 있으면 여기서 항상 None 이 온다 — 도보 미제공.)
        walking = self._route_for_mode(
            TransportMode.WALK, origin_location, dest_location,
            arrival_time, departure_time, buffer_minutes)
        if walking and walking.get_distance_km() < 5:
            candidates.append(walking)

        if not candidates:
            return None

        scored = [(self._calculate_route_score(c, arrival_time), c) for c in candidates]
        scored.sort(key=lambda x: x[0], reverse=True)
        best_result = scored[0][1]

        reason_parts = []
        if arrival_time:
            reason_parts.append("지각 위험 최소화")
        if best_result.route_info.transfer_count == 0:
            reason_parts.append("환승 없음")
        if best_result.origin_confidence == ConfidenceLevel.HIGH:
            reason_parts.append("출발지 정확도 높음")

        # ⚠ 예전엔 이 대입이 `f"..." + ", ".join(...) if reason_parts else f"..."` 였다.
        #    조건식이 문자열 결합 **전체**를 삼켜서 괄호 없이는 우선순위가 뒤집힌다.
        #    (라벨도 enum 값 그대로라 "transit 모드 추천" 처럼 영어가 섞여 나갔다.)
        label = self._MODE_LABELS.get(best_result.mode, best_result.mode.value)
        if reason_parts:
            best_result.recommendation = f"{label} 추천: " + ", ".join(reason_parts)
        else:
            best_result.recommendation = f"{label}이 가장 적합합니다."

        best_result.buffer_minutes = applied_buffer
        self._annotate_unavailable(best_result)
        self._attach_alternatives(best_result)
        self._register_route(best_result)
        return best_result

    def _attach_alternatives(self, result: TransportResultDTO):
        """자동차 경로에 대안(최단거리·무료도로)을 붙인다. 카드의 탭이 이걸 쓴다.

        **고른 뒤에** 부르는 게 핵심이다 — AUTO 에서 대중교통이 이기면 자동차 대안은
        화면에 나올 일이 없는데, 미리 불러 두면 경로 질문마다 호출이 3배가 된다.
        """
        if result.mode != TransportMode.DRIVING:
            return
        fetch = getattr(self.map_client, "get_alternatives", None)
        if not callable(fetch):
            return          # 네이버 클라이언트는 대안을 제공하지 않는다
        try:
            result.alternatives = fetch(
                result.origin, result.destination,
                result.route_info.distance_meters, result.route_info.fare or 0) or None
        except Exception as e:
            logger.warning("대안 경로 조회 실패(무시하고 진행): %s", e)

    def _annotate_unavailable(self, result: TransportResultDTO):
        """대중교통을 아예 못 불렀으면 결과에 적어 둔다.

        조용히 자동차만 돌려주면 LLM 이 "이게 최선" 인 줄 알고 단정한다. 실제로는
        대중교통 키가 없어서 후보에조차 못 올랐을 뿐일 수 있다 — 그 차이를 남긴다.
        """
        if result.mode != TransportMode.TRANSIT and not self.transit_client:
            result.warnings.append(
                "대중교통 경로는 조회하지 못했습니다(카카오 REST 키 미설정). "
                "지하철·버스 안내가 필요하면 설정 → 위치 · 길찾기 에서 키를 넣어 주세요."
            )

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
        mode_label = self._MODE_LABELS.get(result.mode, result.mode.value)

        lines = []

        # 기본 정보
        lines.append(f"📍 출발지: {result.origin.address}")
        lines.append(f"🎯 목적지: {result.destination.address}")
        lines.append(f"교통편: {mode_label}")

        if result.departure_time:
            lines.append(f"⏰ 권장 출발 시각: {result.departure_time.strftime('%Y-%m-%d %H:%M')}")
        if result.arrival_time:
            lines.append(f"⏰ 예상 도착 시각: {result.arrival_time.strftime('%Y-%m-%d %H:%M')}")
        # 버퍼를 밝혀 둔다 — "왜 이렇게 일찍 나가라는지" 가 설명되지 않으면 LLM 이
        # 제멋대로 시간을 더 깎거나 늘린다.
        # ⚠ 설정 기본값이 아니라 **이번 호출에 실제로 쓴 값**을 찍어야 한다. 기본값을
        #   찍으면 "넉넉하게"(buffer 30) 요청에도 "여유 10분" 이라는 거짓말이 나간다.
        if result.buffer_minutes is not None:
            lines.append(f"🧷 여유 시간: {result.buffer_minutes}분 포함")

        lines.append(f"⏱️ 소요 시간: {result.get_duration_minutes()}분")
        lines.append(f"📏 거리: {result.get_distance_km():.1f}km")

        if result.mode == TransportMode.TRANSIT:
            if result.route_info.transfer_count is not None:
                lines.append(f"🔄 환승 횟수: {result.route_info.transfer_count}회")
            if result.route_info.fare:
                lines.append(f"💰 요금: {result.route_info.fare:,}원")

        # 구간별 안내. 대중교통은 이게 답변의 핵심이다("몇 호선 타고 어디서 갈아타라") —
        # 예전엔 만들어 놓고 한 줄도 내보내지 않아 LLM 이 볼 수 없었다.
        if result.route_info.steps:
            lines.append("🧭 구간 안내:")
            for step in result.route_info.steps:
                lines.append(f"  - {step}")

        # 추천 이유
        if result.recommendation:
            lines.append(f"💡 {result.recommendation}")

        # 경고 메시지
        for warning in result.warnings:
            lines.append(f"⚠️ {warning}")

        # 정확도 안내
        if result.origin_confidence == ConfidenceLevel.LOW:
            warning_msg = self.location_service.get_accuracy_warning_message(ConfidenceLevel.LOW)
            if warning_msg:
                lines.append(f"ℹ️ {warning_msg}")

        # ⚠ 지도 마커를 여기 넣지 않는다. 예전엔 [[ROUTE:id]] 토큰을 이 문자열에 실어
        #   LLM 이 답변으로 옮겨 적게 했는데, 고리가 셋(LLM 이 뱉고 → 턴 상태가 유지되고
        #   → 렌더러가 파싱)이라 하나만 어긋나도 지도가 조용히 사라졌다. 지금은
        #   app._push_route_map 이 좌표를 렌더러로 직접 보낸다 — 이 텍스트와 무관하다.
        return "\n".join(lines)

