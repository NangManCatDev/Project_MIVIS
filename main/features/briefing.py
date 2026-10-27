"""
main/features/briefing.py — 아침 브리핑: 날씨·오늘 일정·할 일을 정한 시각에 한 번에 말해 준다.

왜 이렇게 만들었나
  · **모으기는 코드가, 말하기만 AI 가.** 예약 작업(LLM 이 도구로 알아서 모으기)으로도 되지만,
    매일 아침 도는 고리는 도구 왕복이 한 번 헛돌면 그날 브리핑이 없다. 모을 것이 정해져 있으니
    코드가 확실히 모으고, AI 는 캐릭터 말투로 몇 문장 엮기만 한다(도구 없음 · 1회 호출).
  · **빠진 것이 있어도 끊기지 않는다.** 구글이 끊기면 "일정은 못 봤어요" 한 마디로 넘어가고
    날씨·할 일은 그대로 말한다. AI 호출이 실패하면 틀(fallback_text)로 말한다.
  · **없는 것을 지어내지 않는다.** AI 에게는 모은 사실만 주고, 거기 없는 일정·수치를 만들지
    말라고 못박는다. 음성으로 읽히니 목록 기호·마크다운은 쓰지 않는다.

gather(app) → 사실 dict, facts_text(f) → AI 에게 줄 글, compose(app) → 말할 문장.
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

_DOW = "월화수목금토일"
MAX_EVENTS = 6
MAX_TASKS = 5

STYLE_RULES = """

[아침 브리핑 — 지금 할 일]
아래 [오늘의 사실]만 가지고 사용자에게 아침 브리핑을 **말로** 전한다.
- 3~6문장. 인사 한 마디로 시작하고, 날씨 → 일정 → 할 일 순서로, 중요한 것부터.
- 음성으로 읽힌다: 목록 기호(-, •, 1.)·마크다운·이모지·괄호 설명을 쓰지 않는다. 시각은 '오전 10시 반'처럼.
- [오늘의 사실]에 없는 일정·수치·날씨를 절대 만들지 않는다. '못 봤음'으로 적힌 것은 짧게 그렇다고만 한다.
- 우산(강수확률 50% 이상)·미세먼지 나쁨·첫 일정까지 시간이 빠듯함 같은 **챙길 것**이 있으면 꼭 말한다.
- 캐릭터 말투를 지킨다. 도구는 쓰지 않는다."""


def _hm(iso: str) -> str:
    try:
        dt = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone()
        return dt.strftime("%H:%M")
    except Exception:
        return ""


def gather(app, now: Optional[datetime] = None) -> Dict[str, Any]:
    """출처마다 따로 모은다 — 하나가 죽어도 나머지는 산다. 각 출처: {ok, …} 또는 {ok: False, reason}."""
    now = now or datetime.now()
    f: Dict[str, Any] = {"date": "%d월 %d일 %s요일" % (now.month, now.day, _DOW[now.weekday()]),
                         "time": now.strftime("%H:%M")}

    # 날씨
    try:
        w = app._weather() if hasattr(app, "_weather") else {"ok": False, "reason": "날씨 기능 없음"}
    except Exception as e:
        w = {"ok": False, "reason": "날씨를 가져오지 못했습니다(%s)" % type(e).__name__}
    f["weather"] = w if isinstance(w, dict) else {"ok": False, "reason": "날씨 형식 이상"}

    # 오늘 일정
    try:
        c = app._calendar_today() if hasattr(app, "_calendar_today") else {"ok": False, "reason": "일정 기능 없음"}
    except Exception as e:
        c = {"ok": False, "reason": "일정을 읽지 못했습니다(%s)" % type(e).__name__}
    if c.get("ok") and c.get("connected", True):
        evs = []
        for e in (c.get("today") or [])[:MAX_EVENTS]:
            evs.append({"title": e.get("title") or "(제목 없음)", "all_day": bool(e.get("all_day")),
                        "time": "" if e.get("all_day") else _hm(e.get("start", "")),
                        "location": e.get("location") or ""})
        evs.sort(key=lambda e: (not e["all_day"], e["time"]))
        f["calendar"] = {"ok": True, "events": evs, "more": max(0, len(c.get("today") or []) - MAX_EVENTS)}
    else:
        f["calendar"] = {"ok": False, "reason": c.get("reason") or "캘린더가 연결되지 않았습니다"}

    # 할 일(Google Tasks) — 안 끝난 것만, 마감 지난 것·오늘 마감 먼저
    try:
        t = app._tasks_list(False) if hasattr(app, "_tasks_list") else {"ok": False, "reason": "할 일 기능 없음"}
    except Exception as e:
        t = {"ok": False, "reason": "할 일을 읽지 못했습니다(%s)" % type(e).__name__}
    if t.get("ok") and t.get("connected"):
        today = now.strftime("%Y-%m-%d")
        open_items = [i for i in (t.get("items") or []) if not i.get("done")]
        rows = []
        for i in open_items:
            due = str(i.get("due") or "")[:10]
            rows.append({"title": i.get("title") or "(제목 없음)",
                         "due": "지남" if due and due < today else ("오늘" if due == today else (due or ""))})
        rank = {"지남": 0, "오늘": 1}
        rows.sort(key=lambda r: (rank.get(r["due"], 2), r["due"] or "9999"))
        f["tasks"] = {"ok": True, "items": rows[:MAX_TASKS], "total": len(rows)}
    else:
        f["tasks"] = {"ok": False, "reason": t.get("reason") or "할 일이 연결되지 않았습니다"}
    return f


def weather_line(w: Dict[str, Any]) -> str:
    """날씨 한 줄(브리핑 사실·get_weather 도구가 같이 쓴다)."""
    if not w.get("ok"):
        return "날씨: 못 봤음(%s)" % w.get("reason", "")
    s = "날씨%s: 지금 %s°C(체감 %s°C), %s" % (
        (" — " + w["place"]) if w.get("place") else "", _num(w.get("temp")), _num(w.get("feels")),
        w.get("condition") or "")
    if w.get("tmin") is not None and w.get("tmax") is not None:
        s += ", 오늘 %s~%s°C" % (_num(w["tmin"]), _num(w["tmax"]))
    if w.get("day_condition"):
        s += ", 하루 %s" % w["day_condition"]
    if w.get("rain_prob") is not None:
        s += ", 강수확률 %s%%" % _num(w["rain_prob"])
    if w.get("pm10_grade") or w.get("pm25_grade"):
        s += ", 미세먼지 %s · 초미세먼지 %s" % (w.get("pm10_grade") or "?", w.get("pm25_grade") or "?")
    return s


def facts_text(f: Dict[str, Any]) -> str:
    L: List[str] = ["[오늘의 사실] %s, 지금 %s" % (f["date"], f["time"])]
    L.append(weather_line(f.get("weather") or {}))
    c = f.get("calendar") or {}
    if c.get("ok"):
        if not c["events"]:
            L.append("오늘 일정: 없음")
        else:
            L.append("오늘 일정 %d개:" % (len(c["events"]) + c.get("more", 0)))
            for e in c["events"]:
                L.append("  %s %s%s" % ("종일" if e["all_day"] else say_time(e["time"]), e["title"],
                                       (" @" + e["location"]) if e["location"] else ""))
            if c.get("more"):
                L.append("  …외 %d개" % c["more"])
    else:
        L.append("오늘 일정: 못 봤음(%s)" % c.get("reason", ""))
    t = f.get("tasks") or {}
    if t.get("ok"):
        if not t["items"]:
            L.append("할 일: 남은 것 없음")
        else:
            L.append("할 일 %d개 남음:" % t["total"])
            for i in t["items"]:
                L.append("  %s%s" % (i["title"], (" (마감 %s)" % i["due"]) if i["due"] else ""))
    else:
        L.append("할 일: 못 봤음(%s)" % t.get("reason", ""))
    return "\n".join(L)


def say_time(hm: str) -> str:
    """'14:30' → '오후 2시 반'. 음성으로 읽힐 때 '14 30' 으로 들리지 않게."""
    try:
        h, m = (int(x) for x in str(hm).split(":")[:2])
    except Exception:
        return str(hm)
    ampm = "오전" if h < 12 else "오후"
    h12 = h % 12 or 12
    tail = "" if m == 0 else (" 반" if m == 30 else " %d분" % m)
    return "%s %d시%s" % (ampm, h12, tail)


def _num(v) -> str:
    try:
        x = float(v)
        return str(int(round(x)))
    except Exception:
        return "?"


def fallback_text(f: Dict[str, Any]) -> str:
    """AI 없이 말할 틀. 음성으로 읽혀도 어색하지 않게 문장으로."""
    parts = ["좋은 아침이에요. 오늘은 %s이에요." % f["date"]]
    w = f.get("weather") or {}
    if w.get("ok"):
        s = "지금 %s도, %s" % (_num(w.get("temp")), w.get("condition") or "")
        if w.get("tmin") is not None and w.get("tmax") is not None:
            s += ", 낮 최고 %s도 최저 %s도" % (_num(w["tmax"]), _num(w["tmin"]))
        parts.append(s + "예요.")
        try:
            if float(w.get("rain_prob")) >= 50:
                parts.append("비 올 확률이 %s퍼센트라 우산 챙기세요." % _num(w["rain_prob"]))
        except Exception:
            pass
        if (w.get("pm10_grade") or "") in ("나쁨", "매우 나쁨") or (w.get("pm25_grade") or "") in ("나쁨", "매우 나쁨"):
            parts.append("미세먼지가 나빠요.")
    else:
        parts.append("날씨는 못 봤어요.")
    c = f.get("calendar") or {}
    if c.get("ok"):
        evs = c["events"]
        if not evs:
            parts.append("오늘 일정은 없어요.")
        else:
            first = evs[0]
            head = ("종일 %s" % first["title"]) if first["all_day"] else ("%s %s" % (say_time(first["time"]), first["title"]))
            parts.append("오늘 일정은 %d개, 첫 일정은 %s." % (len(evs) + c.get("more", 0), head))
    t = f.get("tasks") or {}
    if not c.get("ok"):
        # 둘 다 구글이라 보통 함께 끊긴다 — 한 문장으로.
        parts.append("일정%s은 못 봤어요(%s)." % ("" if t.get("ok") else "과 할 일", c.get("reason", "연결 안 됨")))
    elif not t.get("ok"):
        parts.append("할 일은 못 봤어요.")
    if t.get("ok") and t["items"]:
        urgent = [i for i in t["items"] if i["due"] in ("지남", "오늘")]
        if urgent:
            parts.append("오늘까지 할 일은 %s%s." % (urgent[0]["title"],
                                                (" 외 %d개" % (len(urgent) - 1)) if len(urgent) > 1 else ""))
        else:
            parts.append("남은 할 일은 %d개예요." % t["total"])
    return " ".join(parts)


def compose(app, now: Optional[datetime] = None) -> Dict[str, Any]:
    """→ {text, facts, by: 'llm'|'fallback'}. AI 가 실패하거나 비어도 말할 것은 늘 있다."""
    f = gather(app, now)
    facts = facts_text(f)
    llm = getattr(app, "llm_client", None)
    text, by = "", "fallback"
    if llm is not None and hasattr(llm, "complete"):
        try:
            system = (getattr(llm, "system_prompt", "") or "") + STYLE_RULES
            text = (llm.complete(system, facts, max_tokens=500, temperature=0.7) or "").strip()
            by = "llm" if text else "fallback"
        except Exception as e:
            logger.warning("[브리핑] 말투 입히기 실패 — 틀로 말한다: %s", e)
            text = ""
    if not text:
        text = fallback_text(f)
    logger.info("[브리핑] %s · %d자", by, len(text))
    return {"text": text, "facts": facts, "by": by}
