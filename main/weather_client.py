"""날씨 · 대기질 조회 (설계서 §3.11 FR-WDG-01)

왜 Open-Meteo 인가
------------------
설계서는 지역·기온·상태·최고/최저·습도·미세먼지를 요구한다. 후보를 보면

    기상청(KMA)   한국 한정 · **API 키 발급 필요** · 격자 좌표 변환 필요
    OpenWeather   전세계 · **API 키 필요** · 무료 한도 있음
    Open-Meteo    전세계 · **키 불필요** · 상업적 사용 무료 · 대기질 별도 엔드포인트

앱에 새 키를 하나 더 들이면 사용자가 발급받아 넣어야 하고, 안 넣으면 위젯이 영영 빈다.
키가 필요 없는 쪽을 택하면 **설치 즉시 값이 뜬다.** 정확도는 위젯 용도에 충분하다.

캐싱
----
CalendarService 가 5분 캐싱을 백엔드에 두는 선례를 따른다. 화면이 폴링해도 외부 호출은
캐시 주기로만 나간다. 날씨는 15분이면 충분하다(기상 관측 자체가 그보다 자주 안 바뀐다).

실패 처리
---------
네트워크가 없거나 응답이 이상하면 **지어내지 않는다**. ok=False + 사유를 돌려주고
화면이 그 사유를 그대로 쓴다(P-2: 값 없는 필드는 빈 바로 두지 않는다).
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
AIR_URL = "https://air-quality-api.open-meteo.com/v1/air-quality"
CACHE_SEC = 15 * 60
TIMEOUT = 8

# WMO Weather interpretation code → 한국어 상태.
# https://open-meteo.com/en/docs 의 표를 필요한 만큼만 묶었다(설명이 아니라 한 눈에 읽을 라벨).
WMO = {
    0: "맑음",
    1: "대체로 맑음", 2: "구름 조금", 3: "흐림",
    45: "안개", 48: "짙은 안개",
    51: "이슬비 약함", 53: "이슬비", 55: "이슬비 강함",
    56: "언 이슬비", 57: "언 이슬비 강함",
    61: "비 약함", 63: "비", 65: "비 강함",
    66: "언 비", 67: "언 비 강함",
    71: "눈 약함", 73: "눈", 75: "눈 강함", 77: "싸락눈",
    80: "소나기 약함", 81: "소나기", 82: "소나기 강함",
    85: "소낙눈 약함", 86: "소낙눈 강함",
    95: "뇌우", 96: "뇌우·우박", 99: "뇌우·우박 강함",
}

# 한국 환경부 기준 (㎍/㎥). 색 단독으로 표현하지 않으므로 등급명을 함께 돌려준다(P-3).
PM10_GRADE = ((30, "좋음"), (80, "보통"), (150, "나쁨"), (10 ** 9, "매우 나쁨"))
PM25_GRADE = ((15, "좋음"), (35, "보통"), (75, "나쁨"), (10 ** 9, "매우 나쁨"))


def _grade(value: Optional[float], table) -> Optional[str]:
    if value is None:
        return None
    for limit, name in table:
        if value <= limit:
            return name
    return None


class WeatherClient:
    """좌표 → 현재 날씨 + 오늘 최고/최저 + 미세먼지. 15분 캐싱, 스레드 안전."""

    def __init__(self, cache_sec: int = CACHE_SEC):
        self._cache_sec = cache_sec
        self._lock = threading.Lock()
        self._cache: Optional[Dict[str, Any]] = None
        self._cache_at = 0.0
        self._cache_key: Optional[str] = None

    def get(self, lat: float, lng: float, place: str = "") -> Dict[str, Any]:
        key = f"{round(lat, 2)},{round(lng, 2)}"
        with self._lock:
            fresh = (self._cache is not None
                     and self._cache_key == key
                     and (time.time() - self._cache_at) < self._cache_sec)
            if fresh:
                return dict(self._cache, cached=True)

        data = self._fetch(lat, lng, place)
        if data.get("ok"):
            with self._lock:
                self._cache, self._cache_at, self._cache_key = data, time.time(), key
        return data

    # ── 내부 ────────────────────────────────────────────────────────────────

    def _fetch(self, lat: float, lng: float, place: str) -> Dict[str, Any]:
        try:
            import requests
        except ImportError:
            return {"ok": False, "reason": "requests 모듈이 없습니다"}

        out: Dict[str, Any] = {"ok": True, "place": place or "", "cached": False}

        try:
            r = requests.get(FORECAST_URL, timeout=TIMEOUT, params={
                "latitude": lat, "longitude": lng,
                "current": "temperature_2m,relative_humidity_2m,weather_code,apparent_temperature",
                # 강수확률·하루 날씨는 아침 브리핑의 '우산' 판단용(briefing.py).
                "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max,weather_code",
                "timezone": "auto", "forecast_days": 1,
            })
            r.raise_for_status()
            j = r.json()
            cur = j.get("current") or {}
            daily = j.get("daily") or {}
            code = cur.get("weather_code")
            out.update({
                "temp": cur.get("temperature_2m"),
                "feels": cur.get("apparent_temperature"),
                "humidity": cur.get("relative_humidity_2m"),
                "code": code,
                "condition": WMO.get(code, "—" if code is None else f"코드 {code}"),
                "tmax": (daily.get("temperature_2m_max") or [None])[0],
                "tmin": (daily.get("temperature_2m_min") or [None])[0],
                "rain_prob": (daily.get("precipitation_probability_max") or [None])[0],
                "day_condition": WMO.get((daily.get("weather_code") or [None])[0], ""),
            })
        except Exception as e:
            logger.info("weather: 예보 조회 실패 — %s", e)
            return {"ok": False, "reason": "날씨를 가져오지 못했습니다"}

        # 대기질은 **있으면 좋은 것**이다. 여기서 실패해도 날씨는 살려서 돌려준다.
        try:
            r = requests.get(AIR_URL, timeout=TIMEOUT, params={
                "latitude": lat, "longitude": lng,
                "current": "pm10,pm2_5", "timezone": "auto",
            })
            r.raise_for_status()
            air = (r.json().get("current") or {})
            pm10, pm25 = air.get("pm10"), air.get("pm2_5")
            out.update({
                "pm10": pm10, "pm10_grade": _grade(pm10, PM10_GRADE),
                "pm25": pm25, "pm25_grade": _grade(pm25, PM25_GRADE),
            })
        except Exception as e:
            logger.debug("weather: 대기질 조회 실패(무시) — %s", e)
            out.update({"pm10": None, "pm10_grade": None, "pm25": None, "pm25_grade": None})

        return out
