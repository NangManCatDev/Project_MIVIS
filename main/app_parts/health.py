"""main/app_parts/health.py: Health 앱 브리지 — 기록·목표·AI 칼로리 추정·삼성헬스 가져오기·워치 감시.

MivisApp 이 상속한다(app.py). 메서드 이름·동작은 app.py 에 있을 때와 같다."""
import os
import threading


# Health 영양 추정 프롬프트. 캐릭터 말투 금지 — JSON 하나만.
# ⚠ **모르면 null 을 내라고 명시한다.** 지어낸 숫자가 '추정' 칩을 달고 합계에 들어가면
#   사용자는 그것을 자기 식단으로 믿는다. 모른다고 하는 편이 낫다.
HEALTH_NUTRITION_PROMPT = (
    "너는 영양 성분 추정기다. 한국 음식 기준으로 판단하고 아래 JSON 객체 하나만 출력한다.\n"
    "설명·단위·코드펜스를 붙이지 마라.\n"
    '{"kcal": 정수 또는 null, "carb": 그램수, "protein": 그램수, "fat": 그램수,\n'
    ' "confidence": "low" | "mid" | "high"}\n'
    "규칙:\n"
    "- 분량이 비어 있으면 성인 1인분을 가정하고 confidence 를 낮춘다.\n"
    "- **모르는 음식이면 kcal 을 null 로 두고 confidence 를 low 로 한다.** 지어내지 마라.\n"
    "- 음식이 아니면 kcal 을 null 로 한다.\n"
)


# 운동 소모 칼로리 추정. 식단과 프롬프트를 나눈 이유는 판단 근거가 완전히 달라서다
# (음식은 성분표, 운동은 체중·강도·시간).
# ⚠ 소모 칼로리는 원래 개인차가 크다. confidence 를 높게 부르지 말라고 명시하고,
#   화면에서도 '약' 을 붙여 추정임을 드러낸다.
HEALTH_BURN_PROMPT = (
    "너는 운동 소모 칼로리 추정기다. 아래 JSON 객체 하나만 출력한다.\n"
    "설명·단위·코드펜스를 붙이지 마라.\n"
    '{"kcal": 정수 또는 null, "confidence": "low" | "mid" | "high"}\n'
    "규칙:\n"
    "- 성인 체중 70kg 을 가정한다. 강도가 주어지면 반영한다(가볍게/보통/힘들게).\n"
    "- **소모 칼로리는 개인차가 크다.** confidence 를 함부로 high 로 두지 마라.\n"
    "- 운동이 아니거나 모르면 kcal 을 null 로 한다. 지어내지 마라.\n"
)


class HealthMixin:
    """Health 앱 브리지 — 기록·목표·AI 칼로리 추정·삼성헬스 가져오기·워치 감시."""

    def _register_health_tools(self):
        """챗 AI 가 건강 기록을 **읽는** 도구. 쓰기 도구는 만들지 않는다.

        `agent_tools.py` 머리말 원칙 3 이 "쓰기/삭제는 구현하지 않는다 — 능력 부재로
        강제" 라고 계약한다. 건강 기록에 AI 가 쓰면 *"내가 안 먹은 게 먹었다고 적혀
        있다"* 가 되고, 그건 버그가 아니라 데이터 오염이다. 그 계약을 여기서 깨지 않는다.

        `group="health"` 를 주는 이유: 메인 대화는 `tool_groups=None`(전체)이라 그대로
        노출되지만, 범위가 지정된 백그라운드 Agent(예: calendar) 턴에는 안 새어 든다.
        `core` 로 두면 모든 Agent 턴에 실린다.
        """
        if not self.llm_client:
            return

        def get_health_summary(days: str = "7") -> str:
            """최근 N일의 운동·식단·체중·수면 요약."""
            # 브리지와 같은 지연 초기화를 쓴다 — 기동 순서에 의존하지 않게.
            if self._health_ready() is not None:
                return "건강 기록 저장소를 열지 못해 확인할 수 없습니다."
            store = self.health_store
            try:
                n = max(1, min(90, int(days)))
            except Exception:
                n = 7
            s = store.summary(n) or {}
            if not s or not s.get("total_entries"):
                # **없는 것을 있는 것처럼 말하지 않게** 명시한다(P-2).
                return ("최근 %d일간 기록된 건강 데이터가 없습니다. "
                        "Health 탭에서 직접 기록할 수 있습니다." % n)
            L = ["최근 %d일 (%s ~ %s)" % (n, s.get("from"), s.get("to"))]
            if s.get("exercise_days"):
                L.append("- 운동: %d일 · 총 %d분" % (s["exercise_days"],
                                                  int(s.get("exercise_min_total") or 0)))
            else:
                L.append("- 운동 기록 없음")
            if s.get("intake_kcal_avg") is not None:
                L.append("- 하루 평균 섭취: 약 %d kcal (기록한 날 기준)"
                         % int(s["intake_kcal_avg"]))
            if s.get("weight_last") is not None:
                first, last = s.get("weight_first"), s["weight_last"]
                if first is not None and abs(last - first) >= 0.1:
                    L.append("- 체중: %.1f kg → %.1f kg (%+.1f)" % (first, last, last - first))
                else:
                    L.append("- 체중: %.1f kg" % last)
            if s.get("sleep_avg") is not None:
                L.append("- 하루 평균 수면: %.1f시간" % s["sleep_avg"])
            # 목표를 정해 뒀으면 오늘 기준으로 어디쯤인지도 알린다. 목표가 있는데 AI 가
            # 그걸 모르면 "요즘 어때?" 에 반쪽만 답한다.
            try:
                from ..features.health_store import today_key as _tk
                prog = store.progress(_tk())
            except Exception:
                prog = {}
            named = {"hit": "달성", "over": "초과", "under": "부족", "ok": "여유 있음"}
            hits = [("%s %s" % (p["label"], named.get(p["state"], "")))
                    for p in prog.values() if p.get("state") in named]
            if hits:
                L.append("- 오늘 목표: " + ", ".join(hits))
            L.append("(칼로리는 사용자가 적었거나 AI 가 추정한 값입니다. 단정하지 마세요.)")
            return "\n".join(L)

        def get_health_day(day: str = "") -> str:
            """특정 날짜에 실제로 뭘 먹고 뭘 했는지. 요약이 아니라 **목록**이다."""
            if self._health_ready() is not None:
                return "건강 기록 저장소를 열지 못해 확인할 수 없습니다."
            from ..features.health_store import today_key
            import datetime as _dt
            raw = str(day or "").strip()
            # 모델은 오늘 날짜를 확실히 모른다. 그래서 **상대 일수도 받는다** —
            # '어제' 를 물었을 때 모델이 날짜를 지어내 엉뚱한 날을 조회하는 것을 막는다.
            if not raw:
                d = today_key()
            elif raw.isdigit():
                d = (_dt.date.today() - _dt.timedelta(days=int(raw))).isoformat()
            elif len(raw) == 10 and raw[4] == "-":
                d = raw
            else:
                return ("날짜를 알아듣지 못했습니다. 'YYYY-MM-DD' 또는 며칠 전인지를 "
                        "숫자로 주세요(0=오늘, 1=어제).")
            rows = self.health_store.day(d)
            if not rows:
                return "%s 에는 기록이 없습니다." % d
            names = {"exercise": "운동", "meal": "식단", "body": "체중",
                     "sleep": "수면", "water": "물"}
            slots = {"breakfast": "아침", "lunch": "점심", "dinner": "저녁", "snack": "간식"}
            L = ["%s 기록 %d건" % (d, len(rows))]
            for r in rows:
                t = (r.get("at") or "").split("T")[-1][:5]
                bits = []
                if r.get("amount") is not None:
                    bits.append("%g%s%s" % (r["amount"],
                                            " " if (r.get("unit") or "").isascii() else "",
                                            r.get("unit") or ""))
                if r.get("kcal") is not None:
                    bits.append(("약 " if r.get("estimated") else "") + "%d kcal" % r["kcal"])
                det = r.get("detail") or {}
                if isinstance(det, dict) and det.get("slot"):
                    bits.append(slots.get(det["slot"], det["slot"]))
                L.append("- %s %s %s%s" % (t, names.get(r["kind"], r["kind"]),
                                           r.get("title") or "",
                                           (" · " + " · ".join(bits)) if bits else ""))
            L.append("('약' 이 붙은 칼로리는 AI 추정치입니다.)")
            return "\n".join(L)

        self.llm_client.register_function(
            name="get_health_summary",
            description=(
                "사용자의 최근 운동·식단·체중·수면 기록 요약을 조회한다. "
                "'요즘 운동 어땠어', '이번 주 몇 번 뛰었지', '살 빠졌어?', "
                "'어제 뭐 먹었지' 처럼 건강·운동·식단·체중을 물으면 이 함수를 호출하라. "
                "기록이 없으면 없다고 답한다 — 추측하지 마라."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "days": {"type": "string", "description": "며칠치인지 (기본 7, 최대 90)"}
                },
                "required": [],
            },
            func=get_health_summary,
            group="health",
        )
        self.llm_client.register_function(
            name="get_health_day",
            description=(
                "특정 날짜에 사용자가 **실제로 먹고 한 것의 목록**을 조회한다. "
                "'어제 뭐 먹었지', '오늘 운동했나', '그저께 몇 시에 잤어' 처럼 "
                "특정 날의 내용을 물으면 이 함수를 쓴다(요약이 필요하면 "
                "get_health_summary 를 쓴다). "
                "day 에는 며칠 전인지를 숫자로 주는 편이 안전하다 — 0 이 오늘, 1 이 어제다. "
                "오늘 날짜를 확실히 알 때만 'YYYY-MM-DD' 를 써라."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "day": {"type": "string",
                            "description": "며칠 전인지 숫자(0=오늘, 1=어제) 또는 YYYY-MM-DD"}
                },
                "required": [],
            },
            func=get_health_day,
            group="health",
        )
        self.logger.info("Health 조회 함수 등록 완료")

    def _init_health_store(self):
        """Health 저장소를 열고 스키마를 올린다.

        **여기서 나는 어떤 예외도 앱을 세우지 못한다.** 실패하면 `self.health_store` 가
        None 이고 브리지가 `{"ok": False, "reason": …}` 를 돌려준다 — Health 탭만 못 쓰고
        나머지는 그대로 산다.
        """
        # 브리지의 지연 초기화와 기동 경로가 **다른 스레드에서** 동시에 들어올 수 있다.
        # 잠금이 없으면 저장소가 둘 열리고, 그 순간 RLock 의 상호배제가 무의미해진다.
        lock = getattr(self, "_health_init_lock", None)
        if lock is None:
            lock = self._health_init_lock = threading.Lock()
        with lock:
            if getattr(self, "health_store", None) is not None:
                return                   # 이미 열려 있다. 두 번 열면 RLock 이 무의미해진다.
            self._open_health_store()

    def _open_health_store(self):
        self.health_store = None
        self._health_job = None          # 화면의 수동 가져오기 손잡이
        self._health_watch_job = None    # 감시기의 것 — 둘을 섞지 않는다
        self._health_open_error = ""     # 왜 못 열었나 — 화면까지 실어 보낸다
        try:
            from ..features.health_store import HealthStore
            store = HealthStore(self.state_db_path())
            if not store.migrate():
                # **스키마가 안 올라간 저장소는 들고 있지 않는다.** 들고 있으면 이 세션
                # 내내 모든 질의가 'no such table' 로 죽고, 사용자는 앱을 다시 켜는 것
                # 말고는 방법이 없다(실측 2026-08-26). migrate 실패는 대개 기동 중
                # 겹친 쓰기 락 같은 **일시적** 사유라, 열지 못한 것으로 두면
                # `_health_ready` 가 다음 호출에서 그냥 다시 시도해 성공한다.
                store.close()
                self._health_open_error = "스키마를 만들지 못했습니다"
                self.logger.warning("Health 스키마 마이그레이션 실패 — 저장소를 열지 않는다"
                                    "(다음 호출에서 재시도)")
                return
            self.health_store = store
        except Exception as e:
            self._health_open_error = str(e)
            self.logger.warning("Health 저장소 초기화 실패(Health 탭만 비활성): %s", e,
                                exc_info=True)

    def _init_health_watch(self):
        """폴더 감시기. **여기서 나는 예외도 앱을 세우지 못한다.**"""
        if getattr(self, "health_watcher", None) is not None:
            # 기동 경로와 브리지의 지연 초기화가 겹치면 감시기가 둘 뜬다(실측: 스레드
            # 'health-watch' 2개). 이미 있으면 그걸 쓴다.
            self.health_watcher.start()
            return
        self.health_watcher = None
        try:
            from ..features.health_watch import HealthWatcher
            cfg = (self.config.get("health", {}) or {}).get("auto_import", {}) or {}
            w = HealthWatcher(os.path.dirname(self.state_db_path()),
                              on_file=self._health_auto_import)
            w.configure(enabled=cfg.get("enabled", False), folder=cfg.get("folder", ""),
                        interval_min=cfg.get("interval_min", 30))
            w.start()
            self.health_watcher = w
            if w.enabled and w.folder:
                self.logger.info("Health 폴더 감시: %s (%d분마다)", w.folder, w.interval_min)
        except Exception as e:
            self.logger.warning("Health 폴더 감시 초기화 실패(수동 가져오기는 그대로): %s", e,
                                exc_info=True)

    def _health_auto_import(self, path: str) -> None:
        """감시기가 새 파일을 찾았을 때. **여기서도 네 칸으로 말한다.**"""
        bad = self._health_ready()
        if bad:
            raise RuntimeError(bad.get("reason", "저장소를 열지 못했습니다"))
        from ..features.health_import import HealthImportJob
        # **`_health_job` 을 건드리지 않는다.** 그건 화면의 수동 가져오기 손잡이다.
        # 덮어쓰면 사용자의 '중단' 이 엉뚱한 작업을 가리키고("진행 중인 가져오기가
        # 없습니다"), 화면의 리포트가 고른 적 없는 파일 결과로 바뀐다.
        # emit 도 주지 않는다 — 진행률 push 가 수동 리포트 UI 를 가로챈다.
        job = HealthImportJob(path, {"dry_run": False}, store=self.health_store, emit=None)
        self._health_watch_job = job
        job.run()                       # 이미 감시 스레드 안이다 — 또 스레드를 만들지 않는다
        rep = job.report or {}
        res = rep.get("result") or {}
        name = os.path.basename(path)
        if job.state == "failed" or res.get("failed") or job.state == "cancelled":
            msg = rep.get("reason") or "저장 중 오류가 나서 아무것도 저장되지 않았습니다."
            if rep.get("needs_password"):
                msg = "비밀번호가 걸린 파일이라 자동 가져오기로는 열 수 없습니다."
            self._health_notify("err", "가져오기 실패", "%s — %s" % (name, msg))
            # **예외를 올린다.** 삼키면 감시기가 이 파일을 '처리 완료' 로 지문에 남겨
            # 그 스냅샷을 영영 다시 안 읽고, 상태줄도 정상 순회와 구분되지 않는다.
            raise RuntimeError(msg)
        if res.get("added"):
            extra = ""
            if rep.get("unsupported"):
                extra = " · 담을 곳 없음 %d" % len(rep["unsupported"])
            self._health_notify("ok", "건강 기록 가져옴",
                                "%s — 새로 %d건, 이미 있던 것 %d건%s"
                                % (name, res.get("added", 0), res.get("duplicated", 0), extra))
        else:
            # 새로 들어온 게 없다는 것도 사실이다. 다만 '실패' 처럼 보이지 않게 조용한 등급으로.
            why = ("담을 수 있는 기록이 없습니다"
                   if rep.get("unsupported") or rep.get("internals") else "새 기록이 없습니다")
            self._health_notify("info", "건강 기록 확인", "%s — %s" % (name, why))
        # 여기까지 왔으면 성공이다. 실패 분기는 위에서 예외로 빠졌다.
        if self.health_watcher:
            self.health_watcher.last_result = "%s: 새로 %d건" % (name, res.get("added", 0))

    def _health_notify(self, level: str, title: str, body: str) -> None:
        """알림 하나. 이름은 렌더러의 전역 함수 이름과 **글자 그대로** 같아야 한다.

        `push_js(fn)` 은 `window[fn]` 을 부른다. 렌더러가 정의한 것은
        `window.MivisNotify` 인데 여기서 `mivisNotify` 로 보내고 있었다 — 자바스크립트는
        대소문자를 가리므로 **알림이 통째로 사라졌다.** 자동 가져오기는 화면을 안 보는
        기능이라, 알림이 없으면 사용자는 그게 도는지조차 모른다.
        인자 순서도 렌더러와 같다: notify(level, title, sub) — level 은
        info | ok | warn | err.
        """
        try:
            fn = getattr(self.gui, "push_js", None)
            if fn:
                fn("MivisNotify", level, title, body)
        except Exception:
            pass
        # 폰 활동 피드에도 같은 사실을 남긴다 (설계서 F-4).
        # 이건 화면 앞에 사람이 없을 때를 위한 것이라 **PC 알림과 같은 값이 아니다** —
        # PC 토스트는 지나가면 끝이지만 피드는 나중에 폰을 켰을 때 남아 있어야 한다.
        # 실패(err)는 '시스템'이다. 사용자가 손을 대야 풀리는 종류이기 때문이다.
        self.publish_mobile_event(
            "시스템" if level == "err" else "작업", title, body,
        )

    # ⚠ 새 반환-메서드는 **네 곳**에 함께 넣어야 한다 — 여기(+register_callback) ·
    #   webview_gui.JsApi · ws_gui._WS_RETURN · electron_poc/preload.js
    #   WS_RETURN_METHODS. 하나라도 빠지면 렌더러에서 조용히 'not allowed' 가 된다.

    def _health_ready(self):
        """저장소가 살아 있나. 없으면 **여기서 한 번 더 열어 본다.**

        기동 시 초기화(`_init_health_store`)는 `_initialize_proactive_conversation` 블록
        안에 있어서, 그 블록이 일찍 빠지거나(능동적 대화 비활성) 앞에서 예외가 나면
        Health 저장소도 함께 안 열린다 — **실측으로 그렇게 됐다.** 이 앱과 아무 상관 없는
        설정 하나가 Health 를 통째로 죽이면 안 되므로, 순서 의존을 여기서 끊는다.

        그래도 안 열리면 **왜 없는지**를 실어 보낸다(P-2) — 화면이 '기록이 없습니다' 로
        뭉개면 사용자는 저장소가 죽은 걸 영영 모른다.
        """
        if not getattr(self, "health_store", None):
            self._init_health_store()
        if not getattr(self, "health_store", None):
            why = getattr(self, "_health_open_error", "") or ""
            return {"ok": False,
                    "reason": "건강 기록 저장소를 열지 못했습니다." + (" — %s" % why if why else "")}
        return None

    def _health_day(self, day: str = "") -> dict:
        bad = self._health_ready()
        if bad:
            return bad
        try:
            from ..features.health_store import today_key
            d = str(day or "").strip() or today_key()
            # 목표·진행을 같은 응답에 실어 보낸다 — 따로 부르면 화면이 두 번 왕복하고,
            # 그 사이에 요약과 진행바가 서로 다른 날을 가리키는 순간이 생긴다.
            return {"ok": True, "day": d,
                    "entries": self.health_store.day(d),
                    "totals": self.health_store.totals(d),
                    "goals": self.health_store.goals(),
                    "progress": self.health_store.progress(d)}
        except Exception as e:
            self.logger.error("_health_day 오류: %s", e, exc_info=True)
            return {"ok": False, "reason": str(e)}

    def _health_add(self, entry: dict = None) -> dict:
        bad = self._health_ready()
        if bad:
            return bad
        e = entry if isinstance(entry, dict) else {}
        kind = str(e.get("kind") or "")
        try:
            row = self.health_store.add(
                kind, day=e.get("day"), at=e.get("at"), title=e.get("title") or "",
                amount=e.get("amount"), unit=e.get("unit"), kcal=e.get("kcal"),
                estimated=bool(e.get("estimated")), detail=e.get("detail"),
                note=e.get("note"))
            if not row:
                # 종류가 틀렸거나 값이 범위 밖이다. 어느 쪽인지 화면이 말할 수 있어야 한다.
                return {"ok": False, "reason": "기록을 저장하지 못했습니다(값을 확인해 주세요)."}
            return {"ok": True, "entry": row}
        except Exception as ex:
            self.logger.error("_health_add 오류: %s", ex, exc_info=True)
            return {"ok": False, "reason": str(ex)}

    def _health_update(self, entry_id: int = 0, fields: dict = None) -> dict:
        bad = self._health_ready()
        if bad:
            return bad
        try:
            fields = fields if isinstance(fields, dict) else {}
            ok = self.health_store.update(int(entry_id or 0), **fields)
            entry = self.health_store.get(int(entry_id or 0))
            out = {"ok": bool(ok), "entry": entry}
            if not ok and entry and "amount" in fields:
                from ..features.health_store import range_error, _num
                why = range_error(entry.get("kind"), _num(fields.get("amount")))
                if why:
                    out["reason"] = why
            return out
        except Exception as e:
            self.logger.error("_health_update 오류: %s", e, exc_info=True)
            return {"ok": False, "reason": str(e)}

    def _health_delete(self, entry_id: int = 0) -> dict:
        bad = self._health_ready()
        if bad:
            return bad
        try:
            return {"ok": bool(self.health_store.delete(int(entry_id or 0)))}
        except Exception as e:
            self.logger.error("_health_delete 오류: %s", e, exc_info=True)
            return {"ok": False, "reason": str(e)}

    def _health_range(self, from_day: str = "", to_day: str = "") -> dict:
        bad = self._health_ready()
        if bad:
            return bad
        try:
            return {"ok": True, "days": self.health_store.range_totals(from_day, to_day)}
        except Exception as e:
            self.logger.error("_health_range 오류: %s", e, exc_info=True)
            return {"ok": False, "reason": str(e)}

    def _health_set_goals(self, fields: dict = None) -> dict:
        """목표 저장. 빈 값은 그 목표를 **지운다** — 칸을 비웠는데 옛 목표가 남으면
        화면이 유령 분모로 달성률을 그린다."""
        bad = self._health_ready()
        if bad:
            return bad
        try:
            return {"ok": True,
                    "goals": self.health_store.set_goals(
                        fields if isinstance(fields, dict) else {})}
        except Exception as e:
            self.logger.error("_health_set_goals 오류: %s", e, exc_info=True)
            return {"ok": False, "reason": str(e)}

    # 세 메서드 모두 **즉시 반환**한다. 실제 작업은 데몬 스레드가 하고 진행은
    # push(`healthImport`)로 흘린다 — 렌더러 Promise 는 15초에 끊긴다(preload.js).
    def _health_import_emit(self, payload: dict) -> None:
        """시각화 실패가 가져오기를 멈추면 안 된다 — 전부 삼킨다."""
        try:
            fn = getattr(self.gui, "push_js", None)
            if fn:
                fn("healthImport", payload)
        except Exception:
            pass

    def _health_import_start(self, path: str = "", opts: dict = None) -> dict:
        bad = self._health_ready()
        if bad:
            return bad
        job = getattr(self, "_health_job", None)
        if job is not None and job.alive():
            return {"ok": False, "reason": "이미 가져오는 중입니다."}
        if not path:
            return {"ok": False, "reason": "가져올 폴더나 파일을 먼저 골라 주세요."}
        try:
            from ..features.health_import import HealthImportJob
            job = HealthImportJob(path, opts or {}, store=self.health_store,
                                  emit=self._health_import_emit)
            self._health_job = job
            job.start()                       # join 하지 않는다
            return {"ok": True, "job": job.id,
                    "dry_run": bool((opts or {}).get("dry_run", True))}
        except Exception as e:
            self.logger.error("_health_import_start 오류: %s", e, exc_info=True)
            return {"ok": False, "reason": str(e)}

    def _health_watch(self, fields: dict = None) -> dict:
        """감시 설정 읽기/쓰기. `fields` 가 없으면 읽기만 한다."""
        w = getattr(self, "health_watcher", None)
        if w is None:
            self._init_health_watch()
            w = getattr(self, "health_watcher", None)
        if w is None:
            return {"ok": False, "reason": "폴더 감시를 시작하지 못했습니다."}
        try:
            if isinstance(fields, dict) and fields:
                st = w.configure(enabled=fields.get("enabled"), folder=fields.get("folder"),
                                 interval_min=fields.get("interval_min"))
                health = self.config.setdefault("health", {})
                health["auto_import"] = {"enabled": st["enabled"], "folder": st["folder"],
                                         "interval_min": st["interval_min"]}
                self._write_config()
                w.start()
            return {"ok": True, "watch": w.status()}
        except Exception as e:
            self.logger.error("_health_watch 오류: %s", e, exc_info=True)
            return {"ok": False, "reason": str(e)}

    def _health_import_status(self, job_id: str = "") -> dict:
        job = getattr(self, "_health_job", None)
        if job is None:
            return {"ok": True, "job": None}
        return {"ok": True, "job": job.id, "state": job.state, "report": job.report}

    def _health_import_cancel(self, job_id: str = "") -> dict:
        job = getattr(self, "_health_job", None)
        if job is None or not job.alive():
            return {"ok": False, "reason": "진행 중인 가져오기가 없습니다."}
        job.cancel.set()                      # 신호만. 실제 정지는 다음 배치 경계에서.
        return {"ok": True}

    def _health_estimate(self, kind: str = "meal", text: str = "",
                         amount=None) -> dict:
        """음식의 칼로리·영양소를 LLM 으로 추정한다.

        **저장과는 별개 호출이다.** 추정이 실패해도 이미 저장된 기록은 그대로 남는다 —
        하나로 묶으면 추정 실패가 "먹은 걸 기록 못 함" 이 된다.
        """
        bad = self._health_ready()
        if bad:
            return bad
        if not (self.config.get("health", {}) or {}).get("nutrition_estimate", True):
            return {"ok": False, "reason": "설정에서 자동 추정이 꺼져 있습니다."}
        food = str(text or "").strip()
        if not food:
            return {"ok": False,
                    "reason": ("운동 종목이 필요합니다." if kind == "exercise"
                               else "음식 이름이 필요합니다.")}
        if not self.llm_client:
            return {"ok": False, "reason": "LLM 이 연결되지 않았습니다."}
        burn = (kind == "exercise")
        try:
            raw = self.llm_client.complete(
                system_prompt=(HEALTH_BURN_PROMPT if burn else HEALTH_NUTRITION_PROMPT),
                user_content=(("운동: %s / 시간: %s분" % (food[:120], str(amount or "30")[:20]))
                              if burn else
                              ("음식: %s / 분량: %s" % (food[:120], str(amount or "1인분")[:40]))),
                max_tokens=200, temperature=0.1,
                # 말투가 필요 없는 구조화 추출이라 내부 처리용(싼) 모델을 쓴다.
                model=getattr(self.llm_client, "aux_model", None))
            data = self._parse_json_object(raw) or {}
            kcal = data.get("kcal")
            if kcal is None or not isinstance(kcal, (int, float)) or not (0 <= kcal <= 5000):
                # **0 을 채워 넣지 않는다** — "0 kcal 먹었다"가 되어 합계가 거짓말을 한다.
                return {"ok": False, "reason": "칼로리를 추정하지 못했습니다."}
            out = {"ok": True, "estimated": True, "kcal": int(kcal),
                   "confidence": str(data.get("confidence") or "low")}
            if not burn:                        # 탄단지는 식단에만 있다
                for k in ("protein", "carb", "fat"):
                    v = data.get(k)
                    if isinstance(v, (int, float)) and 0 <= v <= 300:
                        out[k] = round(float(v), 1)
            return out
        except Exception as e:
            self.logger.warning("_health_estimate 실패: %s", e)
            return {"ok": False, "reason": "칼로리를 추정하지 못했습니다."}
