"""main/app_parts/bridges.py: 화면 브리지 — 상태 DB 위치·사용 기록·구글/할 일·경로 카드·날씨·기억 그래프·일정·세컨드 화면.

MivisApp 이 상속한다(app.py). 메서드 이름·동작은 app.py 에 있을 때와 같다."""
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

from ..conversation.memory_graph import build_graph as _build_memory_graph
from ..core import state_paths
from ..features.usage_tracker import UsageTracker


def _calendar_available() -> bool:
    """app.py 가 캘린더 모듈을 불러왔는가 — 실행할 때 읽는다(app.py 가 이 모듈을 먼저 import 하고,
    시험은 main.app.CALENDAR_AVAILABLE 을 바꿔 쓴다)."""
    from .. import app as _app
    return bool(getattr(_app, "CALENDAR_AVAILABLE", False))


class ScreenBridgesMixin:
    """화면 브리지 — 상태 DB 위치·사용 기록·구글/할 일·경로 카드·날씨·기억 그래프·일정·세컨드 화면."""

    def state_db_path(self) -> str:
        """앱 상태 SQLite 의 절대경로. 모든 추적기가 이걸 쓴다.

        **사용자 데이터 폴더 고정**이다(Windows: %APPDATA%/MIVIS/state.db).
        config.json 옆에 두면 실행 형태(배포 exe 등)마다 위치가 바뀌어 같은 사람의
        기록이 갈라진다. 상대경로는 더 위험했다 — 옛 TTS 엔진이 프로세스 cwd 를 자기
        폴더로 바꿔서 DB 가 거기 생긴 적이 있다. 자세한 근거는 main/core/state_paths.py.

        첫 호출 때 옛 위치에 기록이 있으면 한 번 복사해 온다(원본은 남긴다).
        """
        if getattr(self, "_state_db", None):
            return self._state_db
        try:
            state_paths.migrate_if_needed(self._legacy_db_hints())
            self._state_db = str(state_paths.state_db_path())
        except Exception as e:
            # 고정 위치를 못 쓰면(권한 등) config.json 옆으로 폴백 — 앱은 계속 돌아야 한다.
            try:
                self.logger.warning(f"고정 상태 폴더 사용 실패 — config 옆으로 폴백: {e}")
            except Exception:
                pass
            self._state_db = str(Path(self.config_path).resolve().parent / "jarvis_state.db")
        return self._state_db

    def _legacy_db_hints(self) -> list:
        """옛 위치 후보 — 고정 위치가 비어 있을 때만 여기서 한 번 가져온다."""
        out = []
        try:
            base = Path(self.config_path).resolve().parent
            out.append(base / "jarvis_state.db")
        except Exception:
            pass
        try:
            out.append(Path(__file__).resolve().parents[2] / "jarvis_state.db")   # main/app_parts → 프로젝트 루트
        except Exception:
            pass
        return out

    def _init_usage_tracker(self) -> None:
        """사용 기록 추적기 생성 + 설정 폴더로 시드."""
        try:
            self.usage = UsageTracker(self.state_db_path())
            # 'AI 파일 접근' 허용 루트로 시드 — 사용자가 직접 지정한 폴더라
            # '내 작업 폴더' 신호로 가장 확실하다. 첫 실행에도 패널이 비지 않는다.
            roots = (self.config.get("agent_fs", {}) or {}).get("allowed_roots", []) or []
            if roots:
                self.usage.seed_projects(roots)
        except Exception as e:
            try:
                self.logger.warning(f"사용 기록 추적기 초기화 실패(계속 진행): {e}")
            except Exception:
                pass
            self.usage = None

    def _usage_note(self, kind: str, path: str, name: str = "") -> None:
        if self.usage:
            self.usage.note(kind, path, name)

    def _usage_list(self, limit: int = 6) -> dict:
        return self.usage.snapshot(limit) if self.usage else {"projects": [], "frequent": []}

    def _usage_clear(self, kind: str = "") -> None:
        if self.usage:
            self.usage.clear(kind)

    def _resolve_data_path(self, filename: str) -> Path:
        """상대 경로를 앱 데이터 기준으로 푼다(credentials.json 등).

        **여러 곳을 찾는다.** 실행 형태에 따라 config.json 옆이 정답이 아니기 때문이다 —
        예전엔 백엔드가 별도 배포 폴더 안에서 돌았고, 그 폴더에는 config.json 사본만
        있지 credentials.json(비밀)은 없었다. 배포 exe 도 같은 문제를 갖는다.

        찾는 순서:
          1. 절대경로면 그대로
          2. %APPDATA%/MIVIS/  ← **권장 위치**. 팩 재빌드에도 안 지워지고 배포본에 안 섞인다
          3. config.json 옆   (기존 동작)
          4. frozen 이면 exe 폴더 / 아니면 레포 루트

        하나도 없으면 2번을 돌려준다 — '어디에 두면 되는지' 를 가리키는 경로가 낫다.
        """
        p = Path(filename)
        if p.is_absolute():
            return p

        candidates = [state_paths.state_dir() / filename,
                      self.config_path.parent / filename]
        if getattr(sys, "frozen", False):
            candidates.append(Path(sys.executable).parent / filename)
        else:
            candidates.append(Path(__file__).resolve().parents[2] / filename)   # main/app_parts → 프로젝트 루트

        for c in candidates:
            try:
                if c.exists():
                    return c
            except Exception:
                pass
        return candidates[0]

    # 캘린더와 스코프를 합쳐 **한 번만** 인증한다. 토큰은 DPAPI 로 암호화해 상태 폴더에 둔다.
    # 인증은 블로킹이라 절대 자동으로 시작하지 않는다 — 사용자가 '연결' 을 눌러야 한다.

    def _google(self):
        if getattr(self, "_google_auth", None) is None:
            from ..integrations.google_auth import GoogleAuth
            cal = self.config.get("calendar", {}) or {}
            self._google_auth = GoogleAuth(
                credentials_file=str(self._resolve_data_path(cal.get("credentials_file", "credentials.json"))),
                legacy_token_file=str(self._resolve_data_path(cal.get("token_file", "token.json"))),
            )
        return self._google_auth

    def _tasks(self):
        if getattr(self, "_tasks_client", None) is None:
            from ..integrations.tasks_client import TasksClient
            self._tasks_client = TasksClient(self._google())
        return self._tasks_client

    def _google_status(self) -> dict:
        try:
            return dict(self._google().status(), ok=True)
        except Exception as e:
            self.logger.error("google_status 오류: %s", e)
            return {"ok": False, "connected": False, "error": str(e)}

    def _google_connect(self) -> dict:
        """동의 화면을 연다(시스템 브라우저). 즉시 반환하고 끝나면 렌더러에 알린다."""
        try:
            def done(st):
                # 연결됐으면 캘린더를 지금 붙인다. 예전엔 할 일만 살고 캘린더는 재시작까지 비어 있었다.
                # 사용자가 화면에서 캘린더를 직접 끈 경우(enabled=False + enabled_by_user)는 존중한다.
                try:
                    if (st or {}).get("connected") and _calendar_available():
                        cal = self.config.setdefault("calendar", {})
                        if not (cal.get("enabled") is False and cal.get("enabled_by_user") is True):
                            if not cal.get("enabled"):
                                cal["enabled"] = True
                                self._write_config()
                            self._reattach_calendar()
                    from ..features import service_check
                    service_check._cache["result"] = None      # 다음 점검은 새로
                except Exception as e:
                    self.logger.warning("구글 연결 후 캘린더 붙이기 실패: %s", e)
                try:
                    self.gui.push_js("mivisGoogleAuthDone", st)
                except Exception:
                    pass
            return self._google().start_auth(on_done=done)
        except Exception as e:
            self.logger.error("google_connect 오류: %s", e)
            return {"ok": False, "reason": str(e)}

    def _google_signout(self) -> dict:
        try:
            self._tasks_client = None
            return self._google().sign_out()
        except Exception as e:
            return {"ok": False, "reason": str(e)}

    def _tasks_list(self, force: bool = False) -> dict:
        try:
            return self._tasks().list(force=bool(force))
        except Exception as e:
            self.logger.error("tasks_list 오류: %s", e)
            return {"ok": False, "connected": False, "items": [], "reason": str(e)}

    def _tasks_set_done(self, task_id: str = "", done: bool = True) -> dict:
        try:
            return self._tasks().set_done(str(task_id), bool(done))
        except Exception as e:
            return {"ok": False, "reason": str(e)}

    def _tasks_add(self, title: str = "", due: str = "") -> dict:
        try:
            return self._tasks().add(str(title), due or None)
        except Exception as e:
            return {"ok": False, "reason": str(e)}

    # 좌표는 이미 있는 LocationService 에서 얻고, 값은 키가 필요 없는 Open-Meteo 에서
    # 받는다(15분 캐싱은 WeatherClient 안). 실패하면 사유를 그대로 올려 보낸다 — P-2.

    @staticmethod
    def _fmt_minutes(minutes) -> str:
        """분 → '5시간 22분' / '47분'. 기억 문장에 쓴다."""
        m = int(minutes or 0)
        if m < 60:
            return f"{m}분"
        return f"{m // 60}시간 {m % 60}분" if m % 60 else f"{m // 60}시간"

    def _set_home_location(self, address: str) -> dict:
        """'출발지를 집으로 고정' — location.home_location 에 저장한다.

        다음부터 출발지를 안 밝히면 IP 추정 대신 이 주소가 쓰인다
        (LocationService 의 기본 위치 우선순위). 카드 하단의 정확도 안내와 짝이다.
        """
        addr = (address or "").strip()
        if not addr:
            return {"ok": False, "reason": "주소가 비었습니다"}
        try:
            self.config.setdefault("location", {})["home_location"] = addr
            # 좌표 캐시는 지운다 — 주소가 바뀌었는데 옛 좌표가 남으면 조용히 어긋난다.
            self.config["location"].pop("home_lat", None)
            self.config["location"].pop("home_lng", None)
            self._write_config()              # 원자적 쓰기(직접 open 금지 — 주석 참고)
            self._initialize_transport()      # LocationService 를 새 주소로 다시 만든다
            self.logger.info("집 주소 고정: %s", addr)
            return {"ok": True}
        except Exception as e:
            self.logger.error("집 주소 고정 실패: %s", e)
            return {"ok": False, "reason": str(e)}

    def _remember_route(self, route_id: str) -> dict:
        """'기억에 저장' — 경로 요약을 이 대화의 Belief(사실)로 남긴다.

        이 앱의 '기억' 패널은 session_state 의 beliefs:<cid> 를 읽어 그린다
        (memory_graph._add_beliefs). 그래서 별도 저장소를 만들지 않고 거기 얹는다.
        """
        cid = self._active_cid
        if not (self.state_tracker and cid):
            return {"ok": False, "reason": "대화 세션이 없습니다"}

        geo = self._route_geometry(route_id)
        if not geo:
            return {"ok": False, "reason": "경로를 찾을 수 없습니다"}

        fact = "%s → %s: %s %s·%skm%s" % (
            geo["origin"]["label"], geo["destination"]["label"],
            geo.get("mode_label") or "", self._fmt_minutes(geo.get("duration_minutes")),
            geo.get("distance_km"),
            ("·%s원" % format(geo["fare"], ",")) if geo.get("fare") else "",
        )
        try:
            prev = self.state_tracker.get_beliefs(cid) or {}
            facts = self._norm_belief_facts(prev.get("facts"))
            if any(f.get("text") == fact for f in facts):
                return {"ok": True, "reason": "이미 저장돼 있습니다"}
            # source='route' 로 남겨야 자동추출의 재생성 대상에서 빠진다.
            # ('kind' 는 _norm_belief_fact 가 모르는 키라 category/source 가 기본값으로
            #  뭉개졌고, 그 결과 source='ai' 가 되어 다음 추출 때 밀려났다.)
            facts.append({"text": fact, "category": "long", "source": "route"})
            self.state_tracker.set_beliefs(cid, {
                "facts": facts,
                "updated_at": datetime.now().isoformat(),
                # prev 에 turn 이 없으면 .get 은 None 을 준다. 그대로 저장하면 다음
                # 추출의 int(prev.get("turn", 0)) 이 '키가 있으므로' 기본값을 안 쓰고
                # int(None) 으로 죽는다 → B→D→I 데몬이 통째로 멈춘다.
                "turn": int(prev.get("turn") or 0),
            })
            self._push_bdi_update(cid)
            self.logger.info("경로를 기억에 저장: %s", fact)
            return {"ok": True}
        except Exception as e:
            self.logger.error("경로 기억 저장 실패: %s", e)
            return {"ok": False, "reason": str(e)}

    # 본문에 심는 복원용 열쇠. chat.js 가 이 패턴을 지도로 바꾼다(글자로 노출되지 않음).
    _ROUTE_KEY_RE = re.compile(r"\[\[ROUTE:[A-Za-z0-9_-]+\]\]")

    def _with_route_keys(self, text: str) -> str:
        """저장할 본문 끝에 이번 턴의 [[ROUTE:id]] 를 붙인다(없으면 그대로)."""
        ids = getattr(self._turn_local, "route_ids", None) or []
        if not ids:
            return text
        keys = " ".join(f"[[ROUTE:{rid}]]" for rid in ids)
        return f"{text}\n\n{keys}".strip()

    @classmethod
    def _strip_route_keys(cls, text: str) -> str:
        """LLM 컨텍스트에 넣기 전 열쇠를 지운다.

        안 지우면 모델이 이전 답변을 흉내 내며 없는 id 를 지어내고, 화면에는
        '경로를 찾을 수 없습니다' 상자만 남는다.
        """
        return cls._ROUTE_KEY_RE.sub("", text or "").strip()

    def _push_route_map(self, route_id: Optional[str]):
        """계산된 경로의 좌표를 렌더러로 바로 밀어 넣는다(chat.js window.routeMap).

        답변 텍스트에 [[ROUTE:id]] 를 심고 렌더러가 되받아 오던 왕복을 대신한다.
        그 방식은 고리가 셋(LLM 이 토큰을 뱉고 → 턴 상태가 유지되고 → 렌더러가 파싱)이라
        어느 하나만 어긋나도 지도가 조용히 사라졌다. 여기서는 좌표가 텍스트를 거치지 않아
        LLM 의 말투와도, 턴 상태와도 무관하다.
        """
        if not route_id or not self.transport_service:
            return
        try:
            geo = self.transport_service.get_route_geometry(route_id)
            if not geo:
                return

            # 좌표를 DB 에 남긴다 — 메모리 고리는 최근 20건뿐이라 재시작하면 사라진다.
            # 대화는 복원되는데 지도만 빈칸이 되던 것을 막는다.
            # 그 턴의 대화(앞에 떠 있는 탭 아님) — 저장도 화면 카드도.
            cid = self._turn_cid()
            if self.state_tracker:
                self.state_tracker.save_route_geometry(route_id, cid, geo)

            # 이번 턴에 그릴 지도 id — 저장할 답변 본문에 [[ROUTE:id]] 로 남겨
            # 재시작 후 복원 때 같은 지도를 다시 찾을 수 있게 한다(화면에는 지도로 렌더).
            ids = getattr(self._turn_local, "route_ids", None)
            if ids is not None:
                ids.append(route_id)

            # 사람이 없는 작업(예약·BDI)은 화면 카드를 밀지 않는다 — 붙을 답변 말풍선이 없어서
            # 예전엔 활성 탭의 마지막 답 아래에 출근길 지도가 붙었다(감사).
            if getattr(self._turn_local, "background", False):
                return
            if self.gui and hasattr(self.gui, "_send"):
                self.gui._send("routeMap", dict(geo, cid=cid))
                self.logger.info("경로 지도 푸시: %s (좌표 %d개)",
                                 route_id, len(geo.get("coords") or []))
        except Exception as e:
            self.logger.error("경로 지도 푸시 실패: %s", e)

    def _route_geometry(self, route_id: str):
        """route_id → 지도 렌더링 데이터(JsApi.route_geometry 콜백).

        교통 서비스가 없거나(키 미설정) 경로가 고리에서 밀려났으면 None 을 준다 —
        JsApi 가 그걸 {ok:False} 로 바꿔 화면에 '지도를 불러올 수 없습니다' 를 띄운다.
        """
        # 메모리 고리(이번 실행에서 만든 것) → DB(재시작 전에 만든 것) 순으로 찾는다.
        # 복원된 대화의 지도는 메모리에 없으므로 DB 가 유일한 출처다.
        try:
            svc = getattr(self, "transport_service", None)
            if svc:
                geo = svc.get_route_geometry(route_id)
                if geo:
                    return geo
            if self.state_tracker:
                return self.state_tracker.get_route_geometry(route_id)
        except Exception as e:
            self.logger.error("route_geometry 조회 오류: %s", e)
        return None

    def _weather(self) -> dict:
        try:
            lat = lng = None
            place = ""
            svc = getattr(self, "location_service", None)
            if svc:
                try:
                    loc, _acc, addr = svc.get_current_location()
                    if loc:
                        lat, lng, place = loc.lat, loc.lng, (addr or loc.address or "")
                except Exception as e:
                    self.logger.debug("weather: 위치 조회 실패 — %s", e)
            if lat is None:
                # 위치 서비스가 없거나 실패 — 설정의 기본 좌표로 폴백
                loc_cfg = self.config.get("location", {}) or {}
                # ⚠ 0 은 '안 정함'이다(설정 기본값이 0,0). 예전엔 0 을 좌표로 받아 적도 앞바다
                #   (위도 0·경도 0) 날씨를 말했다 — 실측: 10월 새벽 서울에서 "지금 27도"(2026-10-27).
                #   _initialize_transport 의 `or None` 과 같은 규칙.
                lat = loc_cfg.get("default_lat") or None
                lng = loc_cfg.get("default_lng") or None
                place = loc_cfg.get("default_location") or ""
            if lat is None or lng is None:
                return {"ok": False, "reason": "위치를 알 수 없습니다 — 설정에서 기본 위치를 지정하세요"}

            if getattr(self, "_weather_client", None) is None:
                from ..integrations.weather_client import WeatherClient
                self._weather_client = WeatherClient()
            return self._weather_client.get(float(lat), float(lng), place)
        except Exception as e:
            self.logger.error("weather 오류: %s", e)
            return {"ok": False, "reason": "날씨를 가져오지 못했습니다"}

    # 노드/관계는 이미 쌓여 있는 상태 DB(대화·belief·desire·사용 기록)에서 만든다.
    # Neo4j 를 세우면 config.memory_graph.neo4j.uri 만 채우면 그쪽이 정본이 된다.

    def _memory_graph(self) -> dict:
        try:
            return _build_memory_graph(self.state_db_path(), self.config)
        except Exception as e:
            self.logger.error("memory_graph 오류: %s", e)
            return {"ok": False, "source": "none", "nodes": [], "edges": [],
                    "reason": "기억을 읽지 못했습니다"}

    # CalendarService 는 이미 5분 캐싱으로 돌고 있었지만 LLM function 으로만 노출돼
    # 있어 화면이 쓸 수 없었다. 읽기 전용 조회 하나만 브리지에 올린다.

    @staticmethod
    def _event_brief(ev: dict) -> dict:
        """Google 이벤트 → 화면이 쓰는 최소 형태. 종일 일정은 start.date, 시간 일정은
        start.dateTime 으로 온다(§5.4 주의) — 둘을 구분해 all_day 로 표시한다."""
        start = (ev or {}).get("start", {}) or {}
        iso = start.get("dateTime") or start.get("date") or ""
        return {
            "title": (ev.get("summary") or "(제목 없음)"),
            "start": iso,
            "all_day": ("dateTime" not in start),
            "location": ev.get("location") or "",
        }

    def _calendar_today(self) -> dict:
        """오늘 일정 + 다가오는 일정. 연동 안 됐으면 그 사실을 그대로 알린다
        (화면이 빈 바 대신 사유를 쓸 수 있도록 — P-2)."""
        svc = getattr(self, "calendar_service", None)
        if not svc:
            return {"ok": True, "connected": False, "today": [], "upcoming": [],
                    "reason": "캘린더가 연결되지 않았습니다"}
        try:
            # 못 읽고 있는 중이면 빈 목록 대신 사유를 올린다 — 위젯이 "오늘 일정이
            # 없습니다" 라고 쓰면 사용자는 API 가 꺼진 걸 영영 모른다(P-2).
            why = getattr(svc, "last_error", None)
            if why:
                return {"ok": False, "connected": True, "today": [], "upcoming": [],
                        "reason": why}
            # ⚠ **한 번도 받아온 적이 없으면** 빈 캐시를 '일정 0건' 이라고 하면 안 된다.
            #   서비스 객체는 initialize() 전에 이미 대입되므로, 그 사이(≈0.8초)에 화면이
            #   물으면 "오늘 일정이 없습니다" 로 굳어 버린다 — 위젯은 5분 뒤에나 다시 묻는다.
            #   실측으로 이 창에 정확히 걸렸다.
            if getattr(svc, "last_update", None) is None:
                return {"ok": False, "connected": True, "syncing": True,
                        "today": [], "upcoming": [], "reason": "캘린더 동기화 중…"}
            today = [self._event_brief(e) for e in (svc.get_today_events() or [])]
            upcoming = [self._event_brief(e) for e in (svc.get_upcoming_events(3) or [])]
            return {"ok": True, "connected": True, "today": today, "upcoming": upcoming}
        except Exception as e:
            self.logger.error("calendar_today 오류: %s", e)
            return {"ok": False, "connected": False, "today": [], "upcoming": [],
                    "reason": "캘린더를 읽지 못했습니다"}

    def _on_second_event(self, event: dict) -> None:
        """세컨드 스크린에서 기기를 조작/감지한 결과를 받아 둔다.

        여기서 LLM 을 부르지 않는다 — 조작 한 번에 발화가 튀어나오면 상주 화면이
        시끄러워진다(D-6). 다음 사용자 턴의 system_suffix 로만 실려 간다.
        """
        try:
            name = str(event.get("deviceName") or event.get("deviceId") or "").strip()
            msg = str(event.get("message") or "").strip()
            if not msg:
                return
            self._second_events.append({
                "ts": time.time(),
                "device": name,
                "level": str(event.get("level") or "INFO"),
                "message": msg,
            })
            if len(self._second_events) > self._second_events_max:
                del self._second_events[:-self._second_events_max]
            self.logger.debug("세컨드 기기 이벤트: %s / %s", name, msg)
        except Exception as e:
            self.logger.debug("second_event 처리 오류: %s", e)

    def _format_second_events_block(self) -> str:
        """다음 턴 system_suffix 로 붙일 세컨드 스크린 기기 이벤트 블록.

        세션별이 아니라 전역이다 — 기기 상태는 대화 세션이 아니라 집에 속한 사실이라
        어느 세션에서 물어도 같은 답이 나와야 한다.
        """
        if not self._second_events:
            return ""
        recent = self._second_events[-5:]
        lines = "\n".join(
            "- " + (e["device"] + ": " if e["device"] else "") + e["message"]
            for e in recent
        )
        return ("\n\n[세컨드 스크린에서 방금 일어난 일]\n" + lines +
                "\n(기기 상태 참고용입니다. 묻지 않으면 굳이 먼저 나열하지 마세요. "
                "말투·성격은 당신의 캐릭터를 유지하세요.)")
