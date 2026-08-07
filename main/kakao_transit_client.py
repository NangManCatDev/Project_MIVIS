"""
카카오맵 대중교통 길찾기 API 클라이언트

TransportService 에 get_transit_route 를 제공한다.

2026-08-07 ODsay 를 걷어내고 이것만 남겼다. ODsay Basic 은 앱 등록 후 6개월 무료이고
그 뒤로는 유료 사용이 원칙인 반면, 카카오맵 API 는 무료 쿼터 안에서 기간 제한 없이
쓸 수 있고 심사도 없다(2026-07-21 대중교통·도보·자전거·정적지도 4종 공개).

경계(호출부가 알아야 할 것):
  - **출발/도착 시각 파라미터가 없다.** 그래서 출발시각 역산은
    `도착 - 소요시간 - 버퍼` 한 번이면 끝이다.
  - **출발지→첫 승차지점, 최종 하차지점→목적지의 도보를 주지 않는다.** 카카오 지도팀
    공식 답변대로 대중교통 API 의 범위 밖이다(steps 안의 WALKING 은 환승 도보다).
    그래서 도보 API 를 따로 불러 앞뒤를 채운다 — 경로 1건당 호출 3회가 되므로,
    쿼터가 아까우면 include_access_walk=False 로 끌 수 있다.
  - 실패를 HTTP 200 + status 문자열로 준다(NO_RESULTS 등). 본문을 봐야 한다.
  - 시간 단위가 **초**다 — 분으로 착각하면 60배 틀린다.
"""
import logging
import re
import time
from math import atan2, cos, radians, sin, sqrt
from typing import Optional, Dict, Any, List, Tuple
from datetime import datetime, timedelta

import requests

from .transport_dto import (
    LocationDTO, TransportResultDTO, RouteInfoDTO, TransportMode,
)

logger = logging.getLogger(__name__)


class KakaoTransitClient:
    """카카오맵 대중교통 길찾기 클라이언트"""

    TRANSIT_URL = "https://dapi.kakao.com/v2/routing/publictraffic"
    WALK_URL = "https://dapi.kakao.com/v2/routing/walk"

    # steps[].properties.type → (표시명, 아이콘)
    _STEP_TYPES = {
        "SUBWAY": ("지하철", "🚇"),
        "BUS": ("버스", "🚌"),
        "WALKING": ("도보", "🚶"),
    }

    # 환승 1회를 몇 분어치 손해로 칠지. 카카오는 후보를 15개까지 주는데 소요시간만 보고
    # 고르면 **환승을 완전히 무시**한다 — 실측에서 78분/2환승 이 83분/1환승 을 이겼다.
    # 5분을 아끼려고 환승을 하나 더 하는 건 손해다(놓칠 위험과 대기 편차가 함께 는다).
    TRANSFER_PENALTY_MINUTES = 5

    def __init__(self, rest_api_key: str, timeout_sec: int = 10, retry: int = 3,
                 include_access_walk: bool = True):
        """
        Args:
            rest_api_key: 카카오 REST API 키 (Authorization: KakaoAK <key>)
            timeout_sec: API 호출 타임아웃 (초)
            retry: 재시도 횟수
            include_access_walk: 출발/도착 양 끝 도보 구간을 별도 호출로 채울지.
                끄면 호출이 1/3 로 줄지만 "역까지 몇 분 걸어야 하는지" 가 빠진다.
        """
        self.api_key = (rest_api_key or "").strip()
        self.timeout = timeout_sec
        self.retry = retry
        self.include_access_walk = include_access_walk

        self._route_cache: Dict[str, Tuple[TransportResultDTO, float]] = {}
        self._cache_ttl = 300  # 5분

    # ─── 내부 유틸 ──────────────────────────────────────────────────────────
    def _headers(self) -> Dict[str, str]:
        return {"Authorization": f"KakaoAK {self.api_key}"}

    @staticmethod
    def _f(value: Any) -> Optional[float]:
        try:
            if value is None or value == "":
                return None
            return float(value)
        except (TypeError, ValueError):
            return None

    def _request(self, url: str, params: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """API 요청 실행(재시도 포함)."""
        for attempt in range(self.retry):
            try:
                response = requests.get(url, params=params, headers=self._headers(),
                                        timeout=self.timeout)
                # 401/403 은 키 문제라 재시도해도 같다. 429 는 쿼터 소진 — 역시 즉시 끊는다.
                # (데브톡의 code -10 사례가 이것 — 테스트앱 일일 쿼터 소진이었다.)
                if response.status_code in (401, 403, 429):
                    logger.warning("카카오 대중교통 %s — 키/쿼터를 확인하세요: %s",
                                   response.status_code, response.text[:200])
                    return None
                response.raise_for_status()
                return response.json()
            except requests.exceptions.RequestException as e:
                if attempt == self.retry - 1:
                    logger.error("카카오 요청 실패(최대 재시도 초과): %s", e)
                    return None
                logger.warning("카카오 요청 실패(재시도 %d/%d): %s", attempt + 1, self.retry, e)
                time.sleep(0.5 * (attempt + 1))
        return None

    @staticmethod
    def _points_to_coords(path: Any) -> List[Tuple[float, float]]:
        """path.points([[x, y], ...]) 를 (lat, lng) 목록으로.

        카카오는 (x=경도, y=위도) 순서다. DTO 계약은 (lat, lng) 라 여기서 한 번만 뒤집는다.
        """
        points = (path or {}).get("points") if isinstance(path, dict) else None
        coords: List[Tuple[float, float]] = []
        for pt in points or []:
            if not isinstance(pt, (list, tuple)) or len(pt) < 2:
                continue
            try:
                coords.append((float(pt[1]), float(pt[0])))
            except (TypeError, ValueError):
                continue
        return coords

    @staticmethod
    def _dedup_consecutive(chunks: List[List[Tuple[float, float]]]) -> List[Tuple[float, float]]:
        """좌표 묶음들을 순서대로 이어 붙이며 **연달아 같은 점**만 지운다.

        구간 경계에서는 앞 구간의 끝점과 뒤 구간의 시작점이 같은 좌표로 온다. 전역
        중복 제거를 하면 안 된다 — 왕복이나 되돌아가는 경로에서 진짜로 같은 점을 두 번
        지날 수 있고, 그걸 지우면 선이 엉뚱하게 이어진다. 인접한 중복만 지운다.
        """
        merged: List[Tuple[float, float]] = []
        for chunk in chunks:
            for c in chunk:
                if merged and merged[-1] == c:
                    continue
                merged.append(c)
        return merged

    @staticmethod
    def _lane_label(props: Dict[str, Any], step_type: str) -> str:
        """탑승 수단 이름. 지하철은 노선명("4호선"), 버스는 번호+등급("273(간선)").

        _format_step(문장)과 _detail_step(카드)이 **같은 규칙**을 쓰도록 한 곳에 둔다.
        따로 두면 한쪽만 고쳐져 화면과 답변의 노선 표기가 갈린다.
        """
        vehicles = props.get("vehicles") or []
        if not vehicles:
            return ""
        v = vehicles[0] or {}
        lane = (v.get("name") or "").strip()
        # 버스는 등급(간선/지선/광역)이 노선번호만큼 중요하다 — 273(간선) 처럼.
        v_type = (v.get("type") or "").strip()
        if step_type == "BUS" and v_type and v_type not in lane:
            lane = f"{lane}({v_type})" if lane else v_type
        return lane

    def _detail_step(self, step: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """steps 하나를 카드 줄로. 자동차 쪽 _build_steps_detail 과 같은 형식이다
        (kind/action/detail/distance_m) — 카드가 한 가지 모양만 알면 되도록.

        ⚠ 여기 필드는 **카카오** 것이다(properties.type 이 "BUS"/"SUBWAY"/"WALKING"
          문자열, 시간은 초).
        """
        props = step.get("properties") or {}
        step_type = props.get("type")
        minutes = int(round((props.get("time") or 0) / 60.0))
        distance = int(props.get("distance") or 0)

        if step_type == "WALKING":
            if not minutes and not distance:
                return None
            detail = f"{minutes}분"
            exit_no = re.search(r"(\d+번\s*출구)", props.get("guidance") or "")
            if exit_no:
                detail += f" · {exit_no.group(1)}"
            return {"kind": "walk", "action": "도보",
                    "detail": detail, "distance_m": distance}

        lane = self._lane_label(props, step_type)
        stops = props.get("stops") or []
        start = ((stops[0] or {}).get("name") or "").strip() if stops else ""
        end = ((stops[-1] or {}).get("name") or "").strip() if stops else ""
        unit = "개 역" if step_type == "SUBWAY" else "개 정류장"

        bits = []
        if start and end:
            bits.append(f"{start} → {end}")
        if len(stops) > 1:
            bits.append(f"{len(stops) - 1}{unit}")
        bits.append(f"{minutes}분")

        return {
            "kind": "subway" if step_type == "SUBWAY" else "bus",
            "action": lane or ("지하철" if step_type == "SUBWAY" else "버스"),
            "detail": " · ".join(bits),
            "distance_m": distance,
            "highlight": True,          # 탑승 구간은 도보보다 눈에 띄어야 한다
        }

    def _format_step(self, step: Dict[str, Any]) -> Optional[str]:
        """steps 하나를 사람이 읽는 한 줄로."""
        props = step.get("properties") or {}
        step_type = props.get("type")
        name, icon = self._STEP_TYPES.get(step_type, ("이동", "➡️"))

        minutes = int(round((props.get("time") or 0) / 60.0))
        distance = int(props.get("distance") or 0)

        if step_type == "WALKING":
            if not minutes and not distance:
                return None
            text = f"{icon} 도보 {distance}m ({minutes}분)"
            # 환승 도보의 guidance 에 "(4번 출구)" 가 들어 있다. 지하철에서 이건
            # 실제로 헤매느냐 마느냐를 가르는 정보라 살려 둔다. guidance 전체를 쓰지
            # 않는 이유는 실측에서 "남태령남태령역까지…" 처럼 역명이 겹쳐 오기 때문.
            exit_no = re.search(r"(\d+번\s*출구)", props.get("guidance") or "")
            if exit_no:
                text += f" · {exit_no.group(1)}"
            return text

        lane = self._lane_label(props, step_type)

        stops = props.get("stops") or []
        start = ((stops[0] or {}).get("name") or "").strip() if stops else ""
        end = ((stops[-1] or {}).get("name") or "").strip() if stops else ""
        # stops 는 양 끝을 포함하므로 '지나는 정거장 수' 는 하나 적다.
        stop_count = max(0, len(stops) - 1)
        unit = "개 역" if step_type == "SUBWAY" else "개 정류장"

        head = f"{icon} {lane}" if lane else f"{icon} {name}"
        if start and end:
            return f"{head} · {start} → {end} ({stop_count}{unit}, {minutes}분)"

        # stops 가 비면 안내 문구라도 쓴다(빈 줄보다 낫다).
        guidance = (props.get("guidance") or "").strip()
        return f"{head} · {guidance} ({minutes}분)" if guidance else f"{head} ({minutes}분)"

    # ─── 양 끝 도보 보완 ────────────────────────────────────────────────────
    def _walk_leg(self, from_lat: float, from_lng: float,
                  to_lat: float, to_lng: float) -> Optional[Dict[str, Any]]:
        """도보 경로 한 구간. {'seconds','meters','coords'} 또는 None."""
        data = self._request(self.WALK_URL, {
            "start_x": from_lng, "start_y": from_lat,
            "end_x": to_lng, "end_y": to_lat,
        })
        if not data or data.get("status") != "OK":
            return None

        route = data.get("route") or {}
        props = route.get("properties") or {}
        seconds = int(props.get("totalTime") or 0)
        meters = int(props.get("totalDistance") or 0)
        if seconds <= 0 and meters <= 0:
            return None

        coords: List[Tuple[float, float]] = []
        for leg in route.get("legs") or []:
            for step in leg.get("steps") or []:
                coords.extend(self._points_to_coords(step.get("path")))

        return {"seconds": seconds, "meters": meters, "coords": coords}

    @staticmethod
    def _haversine_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
        """두 점 사이 직선거리(m)."""
        r = 6371000.0
        p1, p2 = radians(lat1), radians(lat2)
        dp, dl = radians(lat2 - lat1), radians(lng2 - lng1)
        a = sin(dp / 2) ** 2 + cos(p1) * cos(p2) * sin(dl / 2) ** 2
        return 2 * r * atan2(sqrt(a), sqrt(1 - a))

    def _estimate_access_walk_minutes(self, route: Dict[str, Any],
                                      start: LocationDTO, end: LocationDTO) -> float:
        """양 끝 도보를 좌표만으로 어림한다(도보 API 를 부르지 않고).

        순위를 매길 때 route.totalTime 만 보면 **승차지점이 얼마나 먼지가 빠진다.**
        실측에서 그 차이가 컸다 — 같은 출발지에서 한 후보는 첫 정류장까지 334m(5분),
        다른 후보는 718m(11분)였다. 이걸 빼고 비교하면 '노선만 빠른' 후보가 실제로는
        10분 더 걸리면서도 1위가 된다.

        후보마다 도보 API 를 부르면 정확하지만 호출이 15배가 된다(일 쿼터가 1,000건이다).
        직선거리에 우회 계수를 곱해 어림하고, **고른 뒤에만** 실제 도보를 조회한다.
        """
        boarding = alighting = None
        for step in route.get("steps") or []:
            if ((step.get("properties") or {}).get("type")) == "WALKING":
                continue
            coords = self._points_to_coords(step.get("path"))
            if not coords:
                continue
            if boarding is None:
                boarding = coords[0]
            alighting = coords[-1]

        meters = 0.0
        if boarding:
            meters += self._haversine_m(start.lat, start.lng, boarding[0], boarding[1])
        if alighting:
            meters += self._haversine_m(alighting[0], alighting[1], end.lat, end.lng)

        # 직선 × 우회계수 ÷ 도보속도. 실측 도보 구간이 65~67 m/분이었고, 실제 보행
        # 경로는 직선보다 3할쯤 길다 — 합쳐서 분당 50m 로 본다. 정밀할 필요는 없다,
        # 후보 사이의 '차이'만 잡으면 되는 값이다.
        return meters / 50.0

    def _route_rank(self, route: Dict[str, Any],
                    start: LocationDTO, end: LocationDTO) -> Tuple[float, int, int]:
        """후보 경로 정렬 키. 작을수록 좋다.

        1순위: (노선 소요시간 + 양 끝 도보 추정 + 환승 페널티). 2순위: 환승. 3순위: 요금.
        요금을 1순위에 섞지 않는 이유는, "얼마까지 더 내고 몇 분을 아낄지" 가 사람마다
        다른 취향이라 코드가 대신 정할 일이 아니어서다. 환승은 취향이 아니라 위험이다.

        totalTime 이 없는 항목은 inf 로 밀어 뒤로 보낸다(비교 중 죽지 않게).
        """
        props = route.get("properties") or {}
        total_time = props.get("totalTime") or 0
        if not total_time:
            return (float("inf"), 0, 0)

        minutes = total_time / 60.0 + self._estimate_access_walk_minutes(route, start, end)
        transfers = int(props.get("transfers") or 0)
        fare = int((props.get("fare") or {}).get("value") or 0)
        return (minutes + transfers * self.TRANSFER_PENALTY_MINUTES, transfers, fare)

    @staticmethod
    def _boarding_points(steps: List[Dict[str, Any]],
                         coords_by_step: List[List[Tuple[float, float]]]):
        """첫 승차지점과 최종 하차지점 좌표. 못 찾으면 (None, None)."""
        first = last = None
        for step, coords in zip(steps, coords_by_step):
            if ((step.get("properties") or {}).get("type")) == "WALKING":
                continue
            if not coords:
                continue
            if first is None:
                first = coords[0]
            last = coords[-1]
        return first, last

    # ─── 공개 API ───────────────────────────────────────────────────────────
    def get_transit_route(self, start: LocationDTO, end: LocationDTO,
                          departure_time: Optional[datetime] = None,
                          arrival_time: Optional[datetime] = None) -> Optional[TransportResultDTO]:
        """대중교통 경로 조회."""
        if not self.api_key:
            logger.info("카카오 REST 키가 없어 대중교통 경로를 건너뜁니다.")
            return None

        cache_key = f"{start.lat:.5f},{start.lng:.5f}:{end.lat:.5f},{end.lng:.5f}"
        cached = self._route_cache.get(cache_key)
        if cached and time.time() - cached[1] < self._cache_ttl:
            return self._with_times(cached[0], departure_time, arrival_time)

        data = self._request(self.TRANSIT_URL, {
            "start_x": start.lng, "start_y": start.lat,
            "end_x": end.lng, "end_y": end.lat,
            "s_name": start.address, "e_name": end.address,
        })
        if not data:
            return None

        status = data.get("status")
        if status != "OK":
            # NO_RESULTS / STARTNODES_NULL 등. 도보권이거나 서비스 지역 밖이다.
            logger.info("카카오 대중교통: 경로 없음 (status=%s)", status)
            return None

        routes = data.get("routes") or []
        if not routes:
            return None

        route = min(routes, key=lambda r: self._route_rank(r, start, end))

        props = route.get("properties") or {}
        steps = route.get("steps") or []

        total_seconds = int(props.get("totalTime") or 0)   # ⚠ 초 단위
        if total_seconds <= 0:
            return None

        distance_m = int(props.get("totalDistance") or 0)
        transfers = int(props.get("transfers") or 0)
        fare = ((props.get("fare") or {}).get("value")) or None

        coords_by_step = [self._points_to_coords(s.get("path")) for s in steps]
        step_texts = [t for t in (self._format_step(s) for s in steps) if t]
        step_rows = [r for r in (self._detail_step(s) for s in steps) if r]

        # 양 끝 도보 — 카카오 대중교통 응답에는 없다. 있어야 "몇 시에 나가야 하는지" 가 맞는다.
        head_coords: List[Tuple[float, float]] = []
        tail_coords: List[Tuple[float, float]] = []

        if self.include_access_walk:
            board, alight = self._boarding_points(steps, coords_by_step)

            if board:
                leg = self._walk_leg(start.lat, start.lng, board[0], board[1])
                if leg:
                    total_seconds += leg["seconds"]
                    distance_m += leg["meters"]
                    mins = int(round(leg["seconds"] / 60.0))
                    step_texts.insert(0, f"🚶 도보 {leg['meters']}m ({mins}분)")
                    step_rows.insert(0, {"kind": "walk", "action": "도보",
                                         "detail": f"{mins}분", "distance_m": leg["meters"]})
                    head_coords = leg["coords"]

            if alight:
                leg = self._walk_leg(alight[0], alight[1], end.lat, end.lng)
                if leg:
                    total_seconds += leg["seconds"]
                    distance_m += leg["meters"]
                    mins = int(round(leg["seconds"] / 60.0))
                    step_texts.append(f"🚶 도보 {leg['meters']}m ({mins}분)")
                    step_rows.append({"kind": "walk", "action": "도보",
                                      "detail": f"{mins}분", "distance_m": leg["meters"]})
                    tail_coords = leg["coords"]

        # 좌표를 **한 곳에서** 이어 붙인다. 예전엔 구간 사이만 중복 제거하고 도보를
        # 앞뒤로 리스트 결합(leg + path)해서, 이음매의 겹친 점이 그대로 남았다
        # (도보 끝점 == 첫 승차지점이라 반드시 겹친다).
        path_coords = self._dedup_consecutive(
            [head_coords] + coords_by_step + [tail_coords])

        route_info = RouteInfoDTO(
            distance_meters=distance_m,
            duration_seconds=total_seconds,
            steps=step_texts,
            transfer_count=transfers,
            fare=int(fare) if fare else None,
            path_coords=path_coords,
            steps_detail=step_rows,
        )

        warnings = ["대중교통 소요시간은 평균값입니다(실시간 시각표 미반영)."]
        if not self.include_access_walk:
            warnings.append("출발지·목적지 양 끝의 도보 시간은 포함되지 않았습니다.")

        # 응답이 카카오맵 길찾기 화면 URL 을 그대로 준다. '지도에서 보기' 에 쓴다 —
        # 우리가 만든 것보다 정확하다(출발지·목적지 이름까지 카카오가 인코딩해 준다).
        landing = ((data.get("properties") or {}).get("landingURL") or "").strip() or None

        result = TransportResultDTO(
            origin=start,
            destination=end,
            mode=TransportMode.TRANSIT,
            departure_time=None,
            arrival_time=None,
            route_info=route_info,
            origin_confidence=start.accuracy_level,
            destination_confidence=end.accuracy_level,
            data_source="kakao_transit",
            warnings=warnings,
            landing_url=landing,
        )

        self._route_cache[cache_key] = (result, time.time())
        return self._with_times(result, departure_time, arrival_time)

    def _with_times(self, result: TransportResultDTO,
                    departure_time: Optional[datetime],
                    arrival_time: Optional[datetime]) -> TransportResultDTO:
        """캐시된 경로에 이번 호출의 시각을 얹은 사본."""
        duration = timedelta(seconds=result.route_info.duration_seconds)

        if arrival_time and not departure_time:
            departure, arrival = arrival_time - duration, arrival_time
        elif departure_time:
            departure, arrival = departure_time, departure_time + duration
        else:
            departure = arrival = None

        return TransportResultDTO(
            origin=result.origin,
            destination=result.destination,
            mode=result.mode,
            departure_time=departure,
            arrival_time=arrival,
            route_info=result.route_info,
            origin_confidence=result.origin_confidence,
            destination_confidence=result.destination_confidence,
            data_source=result.data_source,
            warnings=list(result.warnings),
            landing_url=result.landing_url,
        )
