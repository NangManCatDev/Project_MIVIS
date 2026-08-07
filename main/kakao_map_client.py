"""
카카오 지도 클라이언트 — 장소 검색(지오코딩) + 자동차 경로 + 도보 경로

TransportService·LocationService 에 address_to_coords / get_driving_route /
get_walking_route 세 메서드를 제공한다.

2026-08-07 길찾기를 카카오 하나로 통합했다(네이버·ODsay 제거). 네이버는 대중교통·도보를
아예 제공하지 않아 어차피 카카오 키가 필요했고, 지오코딩 품질도 카카오가 나았으며
('성균관대학교 자연과학캠퍼스' 를 네이버는 '…약학대학' 으로 돌려줬다), 자동차 길찾기까지
별도 승인 없이 같은 REST 키로 된다.

⚠ 좌표·단위에서 헷갈리기 쉬운 곳:
  - 카카오는 (x=경도, y=위도). DTO 계약은 (lat, lng) 라 담을 때 뒤집는다.
  - 자동차 duration 은 **초**다.
  - roads[].vertexes 는 [x, y, x, y, …] 로 **평평하게** 늘어선 배열이라
    두 개씩 끊어 읽어야 한다.
"""
import logging
import time
from typing import Optional, Dict, Any, List, Tuple
from datetime import datetime, timedelta
from urllib.parse import quote

import requests

from .transport_dto import (
    LocationDTO, TransportResultDTO, RouteInfoDTO,
    TransportMode, ConfidenceLevel, LocationSource,
)

logger = logging.getLogger(__name__)


class KakaoMapClient:
    """카카오 장소 검색 + 자동차/도보 경로"""

    LOCAL_KEYWORD_URL = "https://dapi.kakao.com/v2/local/search/keyword.json"
    LOCAL_ADDRESS_URL = "https://dapi.kakao.com/v2/local/search/address.json"
    DIRECTIONS_URL = "https://apis-navi.kakaomobility.com/v1/directions"
    WALK_URL = "https://dapi.kakao.com/v2/routing/walk"

    # 지도에 그릴 좌표 상한(네이버 클라이언트와 같은 이유 — 수백 점을 더 그려도
    # 눈에 보이는 차이는 없는데 브리지로 나르는 JSON 만 커진다).
    MAX_PATH_POINTS = 150

    # 교통 상황 코드(roads[].traffic_state). 실측으로 확인한 값들.
    _TRAFFIC_STATE = {0: "정보없음", 1: "정체", 2: "지체", 3: "서행", 4: "원활", 6: "일시정체"}

    # 안내 유형(guides[].type) 중 톨게이트 진입. 실측에서 "톨게이트 진입" 문구와 1:1.
    _GUIDE_TOLLGATE = 84

    # 대안 경로 정의: (키, 라벨, priority, 추가 파라미터)
    # 실측(안산→부산역): 추천 319분/395km/22,200원 · 최단거리 391분/379km/17,700원 ·
    # 무료도로 439분/413km/0원 — 셋이 실제로 다른 답이라 탭으로 보여줄 값어치가 있다.
    # (TIME 은 RECOMMEND 와 1분 차이라 뺀다 — 탭만 늘고 정보가 없다.)
    ALTERNATIVES = (
        ("shortest", "최단 거리", "DISTANCE", None),
        ("free", "무료 도로", "RECOMMEND", {"avoid": "toll"}),
    )

    def __init__(self, rest_api_key: str, timeout_sec: int = 10, retry: int = 3):
        self.api_key = (rest_api_key or "").strip()
        self.timeout = timeout_sec
        self.retry = retry

        self._geocode_cache: Dict[str, Tuple[Optional[LocationDTO], float]] = {}
        self._route_cache: Dict[str, Tuple[TransportResultDTO, float]] = {}
        self._cache_ttl = 300  # 5분

    # ─── 공통 ───────────────────────────────────────────────────────────────
    def _headers(self) -> Dict[str, str]:
        return {"Authorization": f"KakaoAK {self.api_key}"}

    def _request(self, url: str, params: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        for attempt in range(self.retry):
            try:
                response = requests.get(url, params=params, headers=self._headers(),
                                        timeout=self.timeout)
                # 키/쿼터 문제는 재시도해도 같다 — 즉시 끊고 이유를 남긴다.
                if response.status_code in (401, 403, 429):
                    logger.warning("카카오 %s — 키/쿼터 확인 필요: %s",
                                   response.status_code, response.text[:200])
                    return None
                response.raise_for_status()
                return response.json()
            except requests.exceptions.RequestException as e:
                if attempt == self.retry - 1:
                    logger.error("카카오 요청 실패(최대 재시도 초과): %s — %s", url, e)
                    return None
                logger.warning("카카오 요청 실패(재시도 %d/%d): %s", attempt + 1, self.retry, e)
                time.sleep(0.5 * (attempt + 1))
        return None

    @staticmethod
    def _f(value: Any) -> Optional[float]:
        try:
            if value is None or value == "":
                return None
            return float(value)
        except (TypeError, ValueError):
            return None

    # ─── 장소 검색(지오코딩) ─────────────────────────────────────────────────
    # 행정구역 접미사. 이걸로 끝나는 토큰만 있으면 지명이 아니라 '지역' 이다.
    _ADMIN_SUFFIX = ("시", "도", "구", "군", "읍", "면", "동", "리", "가")

    @classmethod
    def _looks_like_address(cls, query: str) -> bool:
        """주소(도로명·지번·행정구역)처럼 보이는가 → 주소 검색을 먼저 쓴다.

        두 가지를 본다.
          ① '세종대로 110' 처럼 **숫자가 붙은 도로명/지번**.
          ② '안산시 단원구' 처럼 **행정구역 이름만으로 이루어진** 질의.
             ②를 빼먹었더니 키워드 검색으로 가서 '안산시 단원구' → '대부도'(그 구 안의
             유명 관광지)가 1순위로 나왔다. 구청 소재지도 아닌 섬이 출발지가 되면
             경로가 통째로 어긋난다.
        숫자 없이 '안양대교' 같은 건 지명이라 키워드 검색이 맞다(접미사와 무관).
        """
        tokens = query.split()
        if not tokens:
            return False

        if any(ch.isdigit() for ch in query):
            has_road = any(k in query for k in ("로", "길", "번지", "가길"))
            has_region = any(t.endswith(cls._ADMIN_SUFFIX) for t in tokens)
            if has_road or has_region:
                return True

        # 모든 토큰이 행정구역 접미사로 끝나면 '지역' 질의로 본다.
        return all(t.endswith(cls._ADMIN_SUFFIX) for t in tokens)

    def _pick_place(self, docs: List[Dict[str, Any]], query: str) -> Optional[LocationDTO]:
        """검색 결과에서 하나를 고른다.

        카카오의 기본 정렬이 이미 좋다(실측에서 '안양대교' 를 1순위로 줬다 — 같은 질의로
        네이버는 광명의 흑염소 식당을 1순위로 줬다). 그래서 순서를 갈아엎지 않고,
        **이름이 정확히 일치하는 항목이 뒤에 있을 때만** 끌어올린다.
        """
        if not docs:
            return None

        def norm(s: str) -> str:
            return "".join((s or "").lower().split())

        q = norm(query)
        chosen = docs[0]
        for doc in docs:
            if norm(doc.get("place_name") or doc.get("address_name") or "") == q:
                chosen = doc
                break

        lat = self._f(chosen.get("y"))
        lng = self._f(chosen.get("x"))
        if lat is None or lng is None:
            return None

        name = chosen.get("place_name") or chosen.get("address_name") or query
        return LocationDTO(
            lat=lat, lng=lng, address=name,
            accuracy_level=ConfidenceLevel.HIGH if chosen.get("address_name") else ConfidenceLevel.MEDIUM,
            source=LocationSource.MANUAL,
            geocode_source="kakao_address" if chosen.get("address_type") else "kakao_keyword",
        )

    def address_to_coords(self, address: str,
                          current_location: Optional[LocationDTO] = None) -> Optional[LocationDTO]:
        """주소 또는 장소명을 좌표로."""
        if not self.api_key or not address:
            return None

        cache_key = address.strip().lower()
        cached = self._geocode_cache.get(cache_key)
        if cached and time.time() - cached[1] < self._cache_ttl:
            return cached[0]

        # 주소형이면 주소 검색을, 아니면 키워드(장소) 검색을 먼저. 둘 다 실패하면 교차 시도.
        if self._looks_like_address(address):
            order = [(self.LOCAL_ADDRESS_URL, {"query": address}),
                     (self.LOCAL_KEYWORD_URL, {"query": address, "size": 5})]
        else:
            order = [(self.LOCAL_KEYWORD_URL, {"query": address, "size": 5}),
                     (self.LOCAL_ADDRESS_URL, {"query": address})]

        result = None
        for url, params in order:
            data = self._request(url, params)
            result = self._pick_place((data or {}).get("documents") or [], address)
            if result:
                break

        if not result:
            logger.info("카카오 장소 검색: '%s' 결과 없음", address)

        self._geocode_cache[cache_key] = (result, time.time())
        return result

    # ─── 경로 좌표 ──────────────────────────────────────────────────────────
    def _thin(self, coords: List[Tuple[float, float]]) -> List[Tuple[float, float]]:
        if len(coords) <= self.MAX_PATH_POINTS:
            return coords
        step = len(coords) / float(self.MAX_PATH_POINTS)
        thinned = [coords[int(i * step)] for i in range(self.MAX_PATH_POINTS)]
        if thinned[-1] != coords[-1]:
            thinned.append(coords[-1])   # 도착점은 반드시 남긴다
        return thinned

    @staticmethod
    def _vertexes_to_coords(vertexes: Any) -> List[Tuple[float, float]]:
        """roads[].vertexes([x, y, x, y, …])를 (lat, lng) 목록으로.

        ⚠ 좌표 '쌍의 배열' 이 아니라 숫자가 **평평하게** 늘어선 배열이다. 두 개씩
        끊어 읽어야 하고, 앞이 경도·뒤가 위도다(DTO 는 반대 순서다).
        """
        if not isinstance(vertexes, list):
            return []
        coords = []
        for i in range(0, len(vertexes) - 1, 2):
            try:
                coords.append((float(vertexes[i + 1]), float(vertexes[i])))
            except (TypeError, ValueError):
                continue
        return coords

    # ─── 자동차 경로 상세(카드용) ───────────────────────────────────────────
    def _traffic_mix(self, roads: List[Dict[str, Any]]) -> Dict[str, float]:
        """구간별 교통 상황을 **거리 가중** 비율(%)로. 시간이 아니라 거리로 재는 이유는
        짧은 정체 구간이 전체를 '정체' 로 보이게 하지 않기 위해서다."""
        by_state: Dict[str, float] = {}
        total = 0.0
        for rd in roads:
            d = float(rd.get("distance") or 0)
            if d <= 0:
                continue
            name = self._TRAFFIC_STATE.get(rd.get("traffic_state"), "정보없음")
            by_state[name] = by_state.get(name, 0.0) + d
            total += d
        if total <= 0:
            return {}
        return {k: round(v / total * 100, 1)
                for k, v in sorted(by_state.items(), key=lambda x: -x[1])}

    @staticmethod
    def _main_roads(roads: List[Dict[str, Any]], top: int = 3) -> List[Tuple[str, int]]:
        """많이 타는 도로 상위. 같은 도로가 여러 구간으로 쪼개져 오므로 이름으로 합친다."""
        by_name: Dict[str, int] = {}
        for rd in roads:
            nm = (rd.get("name") or "").strip()
            if not nm:
                continue
            by_name[nm] = by_name.get(nm, 0) + int(rd.get("distance") or 0)
        return sorted(by_name.items(), key=lambda x: -x[1])[:top]

    def _count_tollgates(self, guides: List[Dict[str, Any]]) -> int:
        return sum(1 for g in guides if g.get("type") == self._GUIDE_TOLLGATE)

    # ─── 안내 단계를 카드용으로 구조화 ──────────────────────────────────────
    @staticmethod
    def _split_guidance(text: str) -> Tuple[str, str]:
        """안내 문구를 (동작, 부연)으로 가른다.

        카카오는 '<어디> 방면으로 <동작>' 순서로 준다("중앙역 수원,인천 방면으로 좌회전").
        카드는 동작을 굵게 먼저 보여 주므로 순서를 뒤집어 돌려준다.
        '방면으로' 가 없으면 통째로 동작이다("좌회전", "톨게이트 진입").
        """
        text = (text or "").strip()
        marker = " 방면으로 "
        idx = text.find(marker)
        if idx < 0:
            return text, ""
        detail = text[:idx].strip() + " 방면"
        action = text[idx + len(marker):].strip()
        return (action or text), detail

    def _build_steps_detail(self, roads: List[Dict[str, Any]], guides: List[Dict[str, Any]],
                            origin: LocationDTO, dest: LocationDTO) -> List[Dict[str, Any]]:
        """안내 단계를 카드 줄로. **고속도로 연속 구간은 한 줄로 합친다.**

        합치는 이유: 장거리 경로는 안내가 100단계를 넘는데(실측 105) 대부분이 고속도로
        위의 '12시 방향' 이다. 그대로 늘어놓으면 목록이 쓸모없어진다. 같은 고속도로를
        달리는 구간은 '경부고속도로 · 천안 방면 · 톨게이트 2회 / 286km' 한 줄로 접는다.
        """
        def road_name(g: Dict[str, Any]) -> str:
            i = g.get("road_index")
            if isinstance(i, int) and 0 <= i < len(roads):
                return (roads[i].get("name") or "").strip()
            return ""

        rows: List[Dict[str, Any]] = []
        i, n = 0, len(guides)
        while i < n:
            g = guides[i]
            gtype = g.get("type")
            text = (g.get("guidance") or "").strip()
            dist = int(g.get("distance") or 0)

            if gtype == 100 or text == "출발지":
                rows.append({"kind": "start", "action": "출발",
                             "detail": origin.address or "", "distance_m": 0})
                i += 1
                continue
            if gtype == 101 or text == "목적지":
                rows.append({"kind": "goal", "action": "도착",
                             "detail": dest.address or "", "distance_m": 0})
                i += 1
                continue

            name = road_name(g)
            if "고속도로" in name:
                # 같은 고속도로가 이어지는 동안 묶는다.
                total, tolls, j = 0, 0, i
                while j < n and road_name(guides[j]) == name:
                    total += int(guides[j].get("distance") or 0)
                    if guides[j].get("type") == self._GUIDE_TOLLGATE:
                        tolls += 1
                    j += 1
                # 진입 안내의 '방면' 을 부연으로 쓴다(어느 쪽으로 가는 길인지).
                _, entry_detail = self._split_guidance(text)
                bits = [b for b in (entry_detail,
                                    (f"톨게이트 {tolls}회" if tolls else "")) if b]
                rows.append({
                    "kind": "highway", "action": name,
                    "detail": " · ".join(bits), "distance_m": total,
                    "highlight": True,
                })
                i = j
                continue

            action, detail = self._split_guidance(text)
            rows.append({"kind": "turn", "action": action,
                         "detail": detail, "distance_m": dist})
            i += 1

        return rows

    def get_alternatives(self, start: LocationDTO, end: LocationDTO,
                         distance_meters: int, toll: int) -> List[Dict[str, Any]]:
        """카드 탭에 쓸 대안 경로들. 추천 경로와 사실상 같은 것은 뺀다.

        하나당 API 호출이 한 번씩 더 든다. 그래서 **고른 경로가 자동차일 때만** 부른다
        (AUTO 에서 대중교통이 이기면 자동차 대안은 화면에 나올 일이 없다).
        """
        alts = []
        for key, label, priority, extra in self.ALTERNATIVES:
            alt = self._alternative(start, end, key, label, priority, extra)
            if not alt:
                continue
            # 거리가 2% 이내이고 통행료도 같으면 사실상 같은 길 — 탭만 늘고 정보가 없다.
            if distance_meters and alt["toll"] == toll \
                    and abs(alt["distance_meters"] - distance_meters) <= distance_meters * 0.02:
                continue
            alts.append(alt)
        return alts

    def _alternative(self, start: LocationDTO, end: LocationDTO,
                     key: str, label: str, priority: str,
                     extra: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """대안 경로 하나. 카드 탭에 필요한 최소 정보 + 지도용 좌표."""
        params = {
            "origin": f"{start.lng},{start.lat}",
            "destination": f"{end.lng},{end.lat}",
            "priority": priority,
        }
        if extra:
            params.update(extra)

        data = self._request(self.DIRECTIONS_URL, params)
        route = ((data or {}).get("routes") or [{}])[0]
        if not data or route.get("result_code") != 0:
            return None

        summary = route.get("summary") or {}
        coords: List[Tuple[float, float]] = []
        for section in route.get("sections") or []:
            for road in section.get("roads") or []:
                for c in self._vertexes_to_coords(road.get("vertexes")):
                    if coords and coords[-1] == c:
                        continue
                    coords.append(c)

        return {
            "key": key,
            "label": label,
            "duration_seconds": int(summary.get("duration") or 0),
            "distance_meters": int(summary.get("distance") or 0),
            "toll": int((summary.get("fare") or {}).get("toll") or 0),
            "coords": [[lat, lng] for lat, lng in self._thin(coords)],
        }

    # ─── 자동차 경로 ────────────────────────────────────────────────────────
    def get_driving_route(self, start: LocationDTO, end: LocationDTO,
                          departure_time: Optional[datetime] = None,
                          with_alternatives: bool = False) -> Optional[TransportResultDTO]:
        """자동차 경로.

        카카오내비는 출발 시각 파라미터를 받지 않는다 — 현재 교통 상황 기준이다.
        네이버는 받았으므로, 도착 시각 역산의 '반복 수렴' 은 여기서 의미가 없다
        (TransportService 가 몇 번을 물어도 같은 소요시간이 온다. 낭비지만 틀리진 않는다).
        """
        if not self.api_key:
            return None

        # 대안 포함 여부를 캐시 키에 넣는다 — 안 그러면 대안 없이 담긴 결과가
        # 대안을 원하는 호출에 그대로 나가 카드의 탭이 비어 버린다.
        cache_key = (f"drive{'+alt' if with_alternatives else ''}:"
                     f"{start.lat:.5f},{start.lng:.5f}:{end.lat:.5f},{end.lng:.5f}")
        cached = self._route_cache.get(cache_key)
        if cached and time.time() - cached[1] < self._cache_ttl:
            return self._with_times(cached[0], departure_time)

        data = self._request(self.DIRECTIONS_URL, {
            "origin": f"{start.lng},{start.lat}",
            "destination": f"{end.lng},{end.lat}",
            "priority": "RECOMMEND",
        })
        if not data:
            return None

        routes = data.get("routes") or []
        if not routes:
            return None

        route = routes[0]
        if route.get("result_code") != 0:
            logger.info("카카오 자동차 경로 실패: %s", route.get("result_msg"))
            return None

        summary = route.get("summary") or {}
        distance_m = int(summary.get("distance") or 0)
        duration_s = int(summary.get("duration") or 0)     # ⚠ 초 (네이버는 ms 였다)
        if duration_s <= 0:
            return None

        toll = int((summary.get("fare") or {}).get("toll") or 0)

        steps: List[str] = []
        coords: List[Tuple[float, float]] = []
        all_roads: List[Dict[str, Any]] = []
        all_guides: List[Dict[str, Any]] = []
        for section in route.get("sections") or []:
            roads = section.get("roads") or []
            guides = section.get("guides") or []
            all_roads.extend(roads)
            all_guides.extend(guides)
            for road in roads:
                for c in self._vertexes_to_coords(road.get("vertexes")):
                    if coords and coords[-1] == c:
                        continue
                    coords.append(c)
            for guide in guides:
                text = (guide.get("guidance") or "").strip()
                if not text:
                    continue
                d = guide.get("distance")
                steps.append(f"{text} ({d}m)" if isinstance(d, (int, float)) and d else text)

        route_info = RouteInfoDTO(
            distance_meters=distance_m,
            duration_seconds=duration_s,
            # ⚠ 자르지 않는다. 카드가 '전체 N단계 보기' 로 접어서 보여 주므로 전부 필요하다
            #   (예전엔 [:10] 로 잘라 105단계 경로가 10단계로만 남았다).
            #   답변 텍스트로 나가는 쪽은 format_route_info 가 따로 줄인다.
            steps=steps,
            fare=toll or None,          # 통행료(택시 요금은 우리 맥락이 아니라 버린다)
            path_coords=self._thin(coords),
            traffic=self._traffic_mix(all_roads),
            toll_gates=self._count_tollgates(all_guides),
            main_roads=self._main_roads(all_roads),
            steps_detail=self._build_steps_detail(all_roads, all_guides, start, end),
        )

        result = TransportResultDTO(
            origin=start, destination=end,
            mode=TransportMode.DRIVING,
            departure_time=None, arrival_time=None,
            route_info=route_info,
            origin_confidence=start.accuracy_level,
            destination_confidence=end.accuracy_level,
            data_source="kakao_driving",
            warnings=[],
            landing_url=self.landing_url(start, end, TransportMode.DRIVING),
        )

        # 대안 경로(카드 탭)는 여기서 부르지 않는다 — 고른 경로가 자동차일 때만
        # TransportService 가 get_alternatives 로 따로 채운다(호출 낭비 방지).
        if with_alternatives:
            result.alternatives = self.get_alternatives(start, end, distance_m, toll) or None

        self._route_cache[cache_key] = (result, time.time())
        return self._with_times(result, departure_time)

    # ─── 도보 경로 ──────────────────────────────────────────────────────────
    def get_walking_route(self, start: LocationDTO, end: LocationDTO) -> Optional[TransportResultDTO]:
        """도보 경로. **네이버와 달리 카카오는 실제로 제공한다.**"""
        if not self.api_key:
            return None

        data = self._request(self.WALK_URL, {
            "start_x": start.lng, "start_y": start.lat,
            "end_x": end.lng, "end_y": end.lat,
        })
        if not data or data.get("status") != "OK":
            return None

        route = data.get("route") or {}
        props = route.get("properties") or {}
        duration_s = int(props.get("totalTime") or 0)
        distance_m = int(props.get("totalDistance") or 0)
        if duration_s <= 0 and distance_m <= 0:
            return None

        steps: List[str] = []
        coords: List[Tuple[float, float]] = []
        for leg in route.get("legs") or []:
            for step in leg.get("steps") or []:
                sp = step.get("properties") or {}
                text = (sp.get("guidance") or "").strip()
                if text:
                    steps.append(text)
                points = (step.get("path") or {}).get("points") or []
                for pt in points:
                    if not isinstance(pt, (list, tuple)) or len(pt) < 2:
                        continue
                    try:
                        c = (float(pt[1]), float(pt[0]))
                    except (TypeError, ValueError):
                        continue
                    if coords and coords[-1] == c:
                        continue
                    coords.append(c)

        return TransportResultDTO(
            origin=start, destination=end,
            mode=TransportMode.WALK,
            departure_time=None, arrival_time=None,
            route_info=RouteInfoDTO(
                distance_meters=distance_m,
                duration_seconds=duration_s,
                steps=steps[:10],
                path_coords=self._thin(coords),
            ),
            origin_confidence=start.accuracy_level,
            destination_confidence=end.accuracy_level,
            data_source="kakao_walk",
            warnings=[],
            landing_url=self.landing_url(start, end, TransportMode.WALK),
        )

    # ─── 카카오맵 딥링크 ────────────────────────────────────────────────────
    _LINK_MODE = {
        TransportMode.DRIVING: "car",
        TransportMode.TRANSIT: "traffic",
        TransportMode.WALK: "walk",
    }

    @classmethod
    def landing_url(cls, start: LocationDTO, end: LocationDTO, mode: TransportMode) -> str:
        """'지도에서 보기' 링크. 실제 카카오맵 길찾기 화면을 그대로 연다.

        웹페이지를 자동 조작(검색창 입력·클릭)할 필요가 없는 이유가 이것이다 —
        출발지·목적지가 URL 에 다 들어간다. 대중교통은 응답이 landingURL 을 직접 주므로
        그쪽을 우선 쓰고, 이건 자동차·도보용이다.
        """
        kind = cls._LINK_MODE.get(mode, "traffic")

        def part(loc: LocationDTO) -> str:
            name = quote((loc.address or "").replace(",", " ").strip() or "지점")
            return f"{name},{loc.lat},{loc.lng}"

        return f"https://map.kakao.com/link/by/{kind}/{part(start)}/{part(end)}"

    # ─── 시각 얹기 ──────────────────────────────────────────────────────────
    def _with_times(self, result: TransportResultDTO,
                    departure_time: Optional[datetime]) -> TransportResultDTO:
        """캐시된 경로에 이번 호출의 출발 시각을 얹은 사본.

        사본을 만드는 이유는 KakaoTransitClient._with_times 와 같다 — 캐시 안의 DTO 를
        제자리에서 고치면 다음 호출이 남의 시각을 물려받는다.
        """
        duration = timedelta(seconds=result.route_info.duration_seconds)
        departure = departure_time
        arrival = departure_time + duration if departure_time else None

        return TransportResultDTO(
            origin=result.origin, destination=result.destination,
            mode=result.mode,
            departure_time=departure, arrival_time=arrival,
            route_info=result.route_info,
            origin_confidence=result.origin_confidence,
            destination_confidence=result.destination_confidence,
            data_source=result.data_source,
            warnings=list(result.warnings),
            landing_url=result.landing_url,
            alternatives=result.alternatives,   # 빠뜨리면 캐시 재사용 시 탭이 사라진다
        )
