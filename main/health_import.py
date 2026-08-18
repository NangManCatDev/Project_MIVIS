# -*- coding: utf-8 -*-
"""삼성헬스·갤럭시워치 내보내기 가져오기 — 형식을 모르는 채로 쓴 임포터.

**이 파일은 실물 export 를 한 번도 보지 못한 상태에서 쓰였다.** 그래서 파일 이름도, 컬럼
이름도, 폰 안의 저장 경로도 코드에 박지 않는다. 전부 *관측*하고 관측 결과를 리포트에 문자열로
실어 사람이 보게 한다. 조사에서 확인된 것만 적어두면:

  - 폰 안 저장 경로가 최소 4가지로 문서화돼 있다(비압축 폴더 / 암호 ZIP, 부모 폴더 순서까지
    뒤집힌 기록이 있다). → 그래서 **경로를 우리가 알 필요가 없게** 만들었다. 사용자가 고른
    것 하나만 받는다.
  - 파일명 접두사가 `com.samsung.health.` 와 `com.samsung.shealth.` 두 갈래이고 뒤에 export
    타임스탬프가 붙는다. → 그래서 **파일명 정확 일치로 찾지 않는다.**
  - CSV 첫 줄이 프리앰블인 파일이 있고 아닌 파일이 있다. → 그래서 `skiprows=1` 을 상수로 두지
    않고 파일마다 판정한다.
  - 인용된 오픈소스 파서 자신이 "app version, locale and device 에 따라 달라진다"고 적어 놓았다.

그래서 이 파일의 계약은 하나다: **"0건 가져왔습니다" 라고 말하지 않는다.**
언제나 네 칸의 합으로 말한다 — 가져올 것 / 못 담는 것 / 못 알아본 것 / 안 읽은 것.
못 알아본 파일은 컬럼 목록과 함께 리포트에 올라간다. 그 리포트가 곧 우리의 탐침이라서,
실물을 처음 만나는 날 이 화면 하나로 매핑표를 확정할 수 있다.

원본은 절대 건드리지 않는다. 쓰기는 `state.db` 한 곳뿐이다.
"""
from __future__ import annotations

import csv
import datetime
import hashlib
import io
import json
import logging
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import zipfile
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from .health_store import KCAL_MAX, LIMITS

logger = logging.getLogger(__name__)

# ── 안전 상한 ────────────────────────────────────────────────────────────────
# 236MB/23,000 파일이라는 관측치가 블로그에 하나 있지만 그건 참고치이지 상한이 아니다.
# 여기 숫자는 "폴더를 잘못 골랐다" 를 잡는 용도라 한참 위에 둔다.
MAX_FILES = 200_000
MAX_DEPTH = 12
HEAD_BYTES = 64 * 1024          # 지문 뜨는 데 쓰는 앞부분
SAMPLE_ROWS = 3
DETAIL_MAX = 2000               # health_store 의 절단 한계. JSON 을 잘리게 두지 않는다.
EXT_ID_MAX = 120

# 인코딩은 이 순서로만 시도한다. 뒤집으면 mojibake 가 예외 없이 통과해 버린다.
ENCODINGS = ("utf-8-sig", "utf-8", "cp949")

# CSV 한 칸의 기본 상한은 131,072자다. base64 로 박아 넣은 컬럼이 그걸 넘으면
# csv.Error 가 나고 **그 지점부터 파일 나머지가 통째로 사라진다.** 상한을 올리되
# 무제한은 아니다 — 손상 파일 하나가 메모리를 다 먹는 걸 막아야 한다.
csv.field_size_limit(8 * 1024 * 1024)

CSV_EXT = (".csv",)
SQLITE_EXT = (".db", ".sqlite", ".sqlite3")


# ═══ 관측 대상 — 여기 있는 것은 전부 '후보'지 '정답'이 아니다 ═══════════════════

# 종류 추론 점수표. 파일명 신호는 3점, 컬럼 신호는 1점.
# 정확 일치를 쓰지 않는 이유: 접두사 두 갈래 × 타임스탬프 × 지역/버전 차이 때문에
# 이름을 맞히려는 시도 자체가 진다.
SIGNS: Dict[str, Dict[str, List[str]]] = {
    "exercise": {"name": ["exercise", "workout"],
                 "cols": ["exercise_type", "duration", "calorie", "distance", "start_time"]},
    "sleep":    {"name": ["sleep"],
                 "cols": ["sleep_duration", "bedtime", "wakeup_time", "sleep_stage",
                          "start_time", "end_time"]},
    "body":     {"name": ["weight", "body_composition"],
                 "cols": ["weight", "body_fat", "skeletal_muscle", "bmi", "height"]},
    "meal":     {"name": ["nutrition", "food_intake", "food_info"],
                 "cols": ["calorie", "meal_type", "carbohydrate", "protein", "total_fat"]},
    "water":    {"name": ["water_intake"],
                 "cols": ["amount", "unit"]},
}
SCORE_MIN = 4                   # 이 아래면 unknown 으로 보고한다 (조용히 버리지 않는다)

# 한 기록을 여러 행으로 쪼갠 '조각' 파일의 신호. 이걸 독립 기록으로 받으면 같은 밤이
# 조각 수만큼 더해지고, 조각마다 datauuid 가 달라 **중복 방지로는 원리적으로 못 막는다.**
FRAGMENT_NAME = ("sleep_stage", "_stage", "segment", "live_data", "location_data")
FRAGMENT_COLS = ("sleep_id", "exercise_id", "parent_id", "stage")

# 참고표(사전)는 **이름이 아니라 구조로** 가른다. 같은 `food_info` 라도 실측 픽스처에서
# 한쪽은 start_time·meal_type·datauuid 를 갖춘 진짜 식사 기록이었고 다른 쪽은 시각이 없는
# 음식 사전이었다. 이름으로 판정했다가 멀쩡한 기록 14건을 통째로 버릴 뻔했다.
# → 시각 칸이 아예 없으면 그건 로그가 아니다.

# Health Connect 가 자기 살림에 쓰는 표. **실물 내보내기에서 직접 확인한 이름만** 적었다.
# 이걸 안 걸러내면 매일 '못 알아본 것' 에 6~9줄이 뜨고, 사용자는 그 칸을 무시하게 된다 —
# 정작 진짜 문제가 그 칸에 뜨는 날 못 알아본다. 그래서 조용히 세되 숨기지는 않는다.
HC_INTERNAL = (
    "application_info_table", "device_info_table", "preference_table",
    "change_log_request_table", "change_logs_table", "activity_date_table",
    "health_data_category_priority_table", "device_data_sources_table",
    "device_data_provider_metadata_table", "android_metadata",
)

# 알아보되 담을 곳이 없는 것들. **일부러** 인식한다 — "못 담는다"와 "못 알아봤다"는 다른 말이고,
# 둘 다 "0건"과 다른 말이다.
UNSUPPORTED_SIGNS = {
    "step": "걸음수", "pedometer": "걸음수", "heart_rate": "심박수", "stress": "스트레스",
    "oxygen_saturation": "혈중산소", "blood_pressure": "혈압", "blood_glucose": "혈당",
    "floors": "오른 층수", "electrocardiogram": "심전도", "body_temperature": "체온",
    "caffeine": "카페인", "uv_exposure": "자외선", "device_profile": "기기 정보",
}

# 목표 필드 → 후보 컬럼 접미사. 위에서부터 순서대로 시도한다.
# 못 찾으면 그 사실이 리포트에 올라간다 — 빈칸으로 조용히 넘어가지 않는다.
FIELD_CANDIDATES: Dict[str, Dict[str, List[str]]] = {
    "exercise": {
        "start":  ["start_time", "create_time", "day_time", "start_date", "time"],
        "end":    ["end_time", "finish_time"],
        "amount": ["duration", "exercise_duration", "elapsed_time", "active_time"],
        "kcal":   ["calorie", "calories", "total_calorie", "energy"],
        "title":  ["exercise_custom_type", "title", "exercise_type", "workout_type", "name"],
        "ext":    ["datauuid", "data_uuid", "uuid"],
        "offset": ["time_offset", "start_time_offset", "start_zone_offset", "zone_offset",
                   "timezone"],
    },
    "sleep": {
        "start":  ["start_time", "bedtime", "create_time", "time"],
        "end":    ["end_time", "wakeup_time"],
        "amount": ["sleep_duration", "duration", "total_sleep_time"],
        "title":  ["title", "name"],
        "ext":    ["datauuid", "data_uuid", "uuid"],
        "offset": ["time_offset", "start_time_offset", "start_zone_offset", "zone_offset",
                   "timezone"],
    },
    "body": {
        "start":  ["start_time", "create_time", "day_time", "measure_time", "time"],
        "amount": ["weight", "body_weight"],
        "unit":   ["unit", "weight_unit", "amount_unit"],
        "title":  ["comment", "name"],
        "ext":    ["datauuid", "data_uuid", "uuid"],
        "offset": ["time_offset", "start_time_offset", "zone_offset", "start_zone_offset",
                   "timezone"],
    },
    "meal": {
        "start":  ["start_time", "create_time", "day_time", "time"],
        "amount": ["amount", "serving", "quantity"],
        "unit":   ["unit", "amount_unit", "serving_unit"],
        "kcal":   ["calorie", "calories", "energy"],
        "title":  ["meal_name", "name", "food_name", "title", "comment"],
        "ext":    ["datauuid", "data_uuid", "uuid"],
        "offset": ["time_offset", "start_time_offset", "start_zone_offset", "zone_offset",
                   "timezone"],
    },
    "water": {
        "start":  ["start_time", "create_time", "day_time"],
        "amount": ["amount", "amount_ml", "water_amount", "value"],
        "unit":   ["unit", "amount_unit"],
        "title":  ["name"],
        "ext":    ["datauuid", "data_uuid", "uuid"],
        "offset": ["time_offset", "start_time_offset", "timezone"],
    },
}
# 이 필드가 없으면 그 파일은 통째로 mapping_failed 다.
# 튜플 안의 튜플은 "이 중 아무거나". 운동 길이는 duration 컬럼이 없어도 시작·끝으로 낼 수
# 있다 — Health Connect 가 정확히 그 모양이라, 이게 없으면 운동 표 전체가 반려된다.
REQUIRED = {"exercise": ("start", ("amount", "end")), "sleep": ("start",),
            "body": ("start", "amount"), "meal": ("start",),
            "water": ("start", "amount")}

# `detail` 에 담을 때 자리가 모자라면 뒤쪽부터 버린다.
DETAIL_PRIORITY = ("src", "serving", "raw_duration_ms", "exercise_type", "distance", "body_fat",
                   "skeletal_muscle", "bmi", "meal_type", "protein", "carbohydrate",
                   "total_fat", "sleep_stage", "device")

# 종류별로 "이 값이 이 단위면 상식적인가" 의 중앙값 창. 변환 계수를 잘못 잡으면
# 전량이 LIMITS 에 걸려 조용히 사라지는데, 그 최악을 여기서 잡는다.
SANE_MEDIAN = {"exercise": (3.0, 300.0), "sleep": (2.0, 14.0), "body": (25.0, 250.0),
               "water": (0.05, 6.0), "meal": (0.1, 20.0)}
# 단위 판정에 필요한 최소 표본. 이게 없으면 **오타 한 건이 파일 전체를 죽인다** —
# 2행짜리 체중 파일에서 724kg 하나가 중앙값을 398 로 끌어올려 정상 파일을 통째로
# 반려한 실측 사고가 있었다. 표본이 모자라면 판정하지 않고 LIMITS 에 맡긴다.
UNIT_JUDGE_MIN = 5


# ═══ 작은 도구들 ══════════════════════════════════════════════════════════════

def _suffix(col: str) -> str:
    """`com.samsung.health.exercise.duration` → `duration`.

    컬럼에 네임스페이스가 붙는 버전이 있다는 보고가 있어 매칭은 항상 접미사로 한다.
    원본 이름은 리포트용으로 따로 보존한다.
    """
    return str(col or "").rsplit(".", 1)[-1].strip().lower().lstrip("﻿")


def _num(v) -> Optional[float]:
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace(",", "")
    if not s:
        return None
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def _median(xs: List[float]) -> Optional[float]:
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    n = len(xs)
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2.0


def _member_name(info: zipfile.ZipInfo) -> str:
    """ZIP 멤버 이름을 되살린다.

    `zipfile` 은 UTF-8 플래그(0x800)가 없는 엔트리 이름을 **cp437** 로 디코드한다.
    한국어 파일명이 섞이면 이름이 깨져 매칭이 조용히 실패한다. 복원에 실패해도
    이름을 잃지는 않는다 — 어차피 이름에 의존해 고르지 않는다.
    """
    if info.flag_bits & 0x800:
        return info.filename
    try:
        return info.filename.encode("cp437").decode("cp949")
    except Exception:
        return info.filename


def _unit_join(v, unit: str) -> str:
    """라틴 단위는 숫자+공백(`72.4 kg`), 한글 조수사는 붙여쓰기(`32분`). 화면 규칙과 같다."""
    n = round(float(v), 1)
    txt = "%g" % n
    return (txt + " " + unit) if (unit and unit[:1].isascii() and unit[:1].isalpha())         else (txt + (unit or ""))


def _fmt_int(n) -> str:
    try:
        return "{:,}".format(int(n))
    except Exception:
        return str(n)


# ═══ 컨테이너 — 사용자가 고른 것 하나만 받는다 ═══════════════════════════════

class Entry(object):
    """읽을 수 있는 파일 하나. 실제 바이트는 `open()` 을 부를 때만 읽는다."""

    __slots__ = ("name", "path", "size", "_opener", "tabular")

    def __init__(self, name: str, path: str, size: int, opener: Callable[[], io.IOBase],
                 tabular: Optional[bool] = None):
        self.name = name        # 표시용 상대 경로 (sqlite 는 표 이름)
        self.path = path        # 원본 위치 (리포트용)
        self.size = int(size or 0)
        self._opener = opener
        # '표 형태 데이터인가'. CSV 파일과 sqlite 표는 코어 입장에서 같은 것이라,
        # 확장자가 아니라 이 값으로 고른다.
        self.tabular = (os.path.splitext(name)[1].lower() in CSV_EXT
                        if tabular is None else bool(tabular))

    def open(self) -> io.IOBase:
        return self._opener()

    @property
    def ext(self) -> str:
        return os.path.splitext(self.name)[1].lower()


class Container(object):
    """폴더 / ZIP / 단일 파일을 같은 얼굴로 만든다."""

    def __init__(self, kind: str, path: str, entries: List[Entry],
                 note: str = "", closer: Optional[Callable[[], None]] = None):
        self.kind = kind        # dir | zip | csv | sqlite
        self.path = path
        self.entries = entries
        self.note = note
        self._closer = closer
        self.warnings: List[str] = []

    def close(self) -> None:
        if self._closer:
            try:
                self._closer()
            except Exception:
                pass


def resolve_container(path: str, password: Optional[str] = None) -> Dict[str, Any]:
    """경로 하나를 열어 `Container` 로 만든다. 실패는 예외 대신 사유로 돌려준다.

    폰 안의 저장 경로가 4가지든 40가지든 우리는 알 필요가 없다 — 사용자가 고른 것만 본다.
    """
    path = os.path.abspath(str(path or ""))
    if not os.path.exists(path):
        return {"ok": False, "reason": "경로를 찾을 수 없습니다: %s" % path}

    if os.path.isdir(path):
        entries, note, truncated = _walk_dir(path)
        if entries is None:
            return {"ok": False, "reason": note}
        # 폴더 안에 월별 export ZIP 이 여러 개 있는 건 흔한 모양이다(실측 픽스처에서 5개).
        # 한 겹만 열어 준다 — 안 열면 "안 읽은 파일: .zip 5개" 라고만 쓰고 데이터를 통째로
        # 놓친다. ZIP 안의 ZIP 까지 파고들지는 않는다(폭탄 방어).
        extra, closers, opened, locked, nested = [], [], [], [], []
        for e in [x for x in entries if x.ext == ".zip"]:
            try:
                zf = zipfile.ZipFile(e.path)
                # 암호는 **여기서 한 번** 확인한다. 안 하면 안쪽 파일 19개가 제각각
                # '읽지 못했습니다' 로 올라와 사용자가 알아야 할 사실 하나가 묻힌다.
                probe = next((i for i in zf.infolist() if not i.is_dir() and i.file_size), None)
                if probe is not None:
                    try:
                        with zf.open(probe) as fh:
                            fh.read(16)
                    except (RuntimeError, NotImplementedError):
                        locked.append(os.path.basename(e.name))
                        zf.close()
                        continue
                # 중첩의 중첩은 **열지** 않는다 — ZIP 폭탄을 한 겹에서 끊는다.
                # 다만 Entry 는 만든다. **열지 않는 것과 없던 일로 하는 것은 다르다** —
                # 안 만들면 그 파일이 존재했다는 사실이 네 칸 어디에도 안 남는다.
                # (Entry 만 있으면 build_plan 이 ignored['.zip'] 로 세어 준다)
                for i in zf.infolist():
                    if i.is_dir():
                        continue
                    nm = _member_name(i)
                    extra.append(Entry("%s!%s" % (e.name, nm), "%s!%s" % (e.path, nm),
                                       i.file_size, lambda z=zf, n=i.filename: z.open(n)))
                    if nm.lower().endswith(".zip"):
                        nested.append("%s!%s" % (e.name, nm))
                closers.append(zf.close)
                opened.append(e.name)
            except Exception as ex:
                logger.info("health_import: 중첩 ZIP %s 를 열지 못했습니다: %s", e.name, ex)
        if opened:
            # 연 ZIP 은 '안 읽은 파일' 목록에서 뺀다 — 읽어 놓고 안 읽었다고 쓰면 거짓말이다.
            entries = [x for x in entries if x.name not in set(opened)] + extra
            note += " · 안쪽 ZIP %d개를 열었습니다" % len(opened)
        closer = (lambda cs=closers: [c() for c in cs]) if closers else None
        con = Container("dir", path, entries, note, closer)
        if nested:
            # ignored 는 확장자별 개수뿐이라 '어느 달이 빠졌는지' 를 말해 주지 못한다.
            con.warnings.append(
                "ZIP 안에 또 ZIP 이 %d개 있습니다(%s). 안전을 위해 한 겹만 열었습니다 — "
                "그 안쪽을 가져오려면 먼저 압축을 풀고 그 폴더를 골라 주세요."
                % (len(nested), ", ".join(os.path.basename(n) for n in nested[:3])))
        if truncated:
            con.warnings.append(
                "폴더가 %d단계보다 깊어 %d곳은 들어가지 않았습니다(예: %s). 더 안쪽 폴더를 "
                "직접 고르면 읽을 수 있습니다." % (MAX_DEPTH, len(truncated), truncated[0]))
        if locked:
            con.warnings.append(
                "암호가 걸린 ZIP %d개는 열지 못했습니다(%s). 탐색기에서 먼저 압축을 풀고 "
                "그 폴더를 골라 주세요." % (len(locked), ", ".join(locked[:3])))
        return {"ok": True, "container": con}

    ext = os.path.splitext(path)[1].lower()
    if ext == ".zip":
        return _open_zip(path, password)
    if ext in SQLITE_EXT:
        # Health Connect 예약 내보내기. 스키마를 모르므로 표 이름과 컬럼을 관측해
        # 코어에 그대로 넘긴다 — 종류 추론·매핑·중복 방지가 CSV 와 같은 길을 탄다.
        ents, notes = sqlite_entries(path)
        con = Container("sqlite", path, ents,
                        "SQLite (%s개 표에 데이터)" % _fmt_int(len(ents)))
        con.warnings.extend(notes)
        return {"ok": True, "container": con}
    if ext in CSV_EXT:
        size = os.path.getsize(path)
        return {"ok": True, "container": Container(
            "csv", path,
            [Entry(os.path.basename(path), path, size, lambda p=path: open(p, "rb"))],
            "CSV 파일 한 개")}
    return {"ok": False,
            "reason": "폴더, .zip, .csv 만 읽을 수 있습니다 (고른 것: %s)" % (ext or "확장자 없음")}


def _walk_dir(root: str) -> Tuple[Optional[List[Entry]], str, List[str]]:
    entries: List[Entry] = []
    truncated: List[str] = []
    root_depth = root.rstrip("\\/").count(os.sep)
    seen_dirs = set()
    for dirpath, dirnames, filenames in os.walk(root):
        # 순환(정션·심볼릭링크)에 갇히지 않는다.
        try:
            real = os.path.realpath(dirpath)
        except Exception:
            real = dirpath
        if real in seen_dirs:
            dirnames[:] = []
            continue
        seen_dirs.add(real)
        if dirpath.count(os.sep) - root_depth >= MAX_DEPTH:
            # 여기서 자른 사실을 **말해야 한다.** 조용히 자르면 "다 읽었다"로 읽힌다.
            # 상한은 사용자가 고른 폴더 기준이라 어디를 고르냐로 결과가 달라진다.
            truncated.append(os.path.relpath(dirpath, root).replace("\\", "/"))
            dirnames[:] = []
            continue
        for fn in filenames:
            full = os.path.join(dirpath, fn)
            try:
                size = os.path.getsize(full)
            except OSError:
                continue
            rel = os.path.relpath(full, root).replace("\\", "/")
            entries.append(Entry(rel, full, size, lambda p=full: open(p, "rb")))
            if len(entries) > MAX_FILES:
                return None, ("파일이 %s개를 넘습니다 — 폴더를 잘못 고르셨을 수 있습니다."
                              % _fmt_int(MAX_FILES)), truncated
    return entries, "폴더 (%s개 파일)" % _fmt_int(len(entries)), truncated


def _open_zip(path: str, password: Optional[str]) -> Dict[str, Any]:
    try:
        zf = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        return {"ok": False, "reason": "ZIP 파일을 열 수 없습니다(손상되었거나 ZIP 이 아닙니다)."}
    except Exception as e:
        return {"ok": False, "reason": "ZIP 을 여는 중 오류: %s" % e}

    if password:
        try:
            zf.setpassword(password.encode("utf-8"))
        except Exception:
            pass

    infos = [i for i in zf.infolist() if not i.is_dir()]
    if len(infos) > MAX_FILES:
        zf.close()
        return {"ok": False,
                "reason": "ZIP 안 파일이 %s개를 넘습니다." % _fmt_int(MAX_FILES)}

    # 암호 여부를 먼저 확인한다 — 전부 읽고 나서 실패하면 시간을 버린다.
    probe = next((i for i in infos if i.file_size > 0), None)
    if probe is not None:
        try:
            with zf.open(probe) as fh:
                fh.read(16)
        except RuntimeError as e:
            msg = str(e).lower()
            zf.close()
            if "password" in msg or "encrypted" in msg:
                return {"ok": False, "needs_password": True,
                        "reason": ("암호가 걸린 ZIP 입니다. 비밀번호를 입력해 주세요."
                                   if not password else "비밀번호가 맞지 않습니다.")}
            return {"ok": False, "reason": "ZIP 을 읽지 못했습니다: %s" % e}
        except NotImplementedError:
            zf.close()
            # AES(WinZip) 암호는 파이썬 zipfile 이 못 푼다. 정직하게 말하고 우회로를 준다.
            return {"ok": False, "reason":
                    "이 ZIP 은 파이썬이 풀 수 없는 방식(AES)으로 압축·암호화돼 있습니다. "
                    "탐색기에서 먼저 압축을 풀고 그 폴더를 골라 주세요."}
        except Exception as e:
            zf.close()
            return {"ok": False, "reason": "ZIP 을 읽지 못했습니다: %s" % e}

    entries = [Entry(_member_name(i), "%s!%s" % (os.path.basename(path), _member_name(i)),
                     i.file_size, lambda z=zf, n=i.filename: z.open(n))
               for i in infos]

    # Health Connect 예약 내보내기는 zip 안에 sqlite 하나다. sqlite 는 임의 접근이
    # 필요해서 압축 안에서 바로 못 읽는다 — 임시 폴더에 풀고 끝나면 지운다.
    # **원본 zip 은 건드리지 않는다.** 쓰기는 임시 폴더와 state.db 뿐이다.
    notes: List[str] = []
    tmpdir = None
    for i in infos:
        nm = _member_name(i)
        if os.path.splitext(nm)[1].lower() not in SQLITE_EXT:
            continue
        if tmpdir is None:
            tmpdir = tempfile.mkdtemp(prefix="mivis_hc_")
        dst = os.path.join(tmpdir, os.path.basename(nm))
        try:
            with zf.open(i.filename) as src, open(dst, "wb") as out:
                shutil.copyfileobj(src, out, 1 << 20)
        except Exception as e:
            notes.append("%s 를 풀지 못했습니다: %s" % (nm, e))
            continue
        ents, ns = sqlite_entries(dst)
        entries = [x for x in entries if x.name != nm] + ents
        notes.extend(ns)

    def _close(z=zf, d=tmpdir):
        try:
            z.close()
        finally:
            if d:
                shutil.rmtree(d, ignore_errors=True)   # 임시 사본은 반드시 지운다

    con = Container("zip", path, entries, "ZIP (%s개 항목)" % _fmt_int(len(entries)),
                    closer=_close)
    con.warnings.extend(notes)
    return {"ok": True, "container": con}


# ═══ 관측 — 파일마다 지문을 뜬다 ══════════════════════════════════════════════

class Fingerprint(object):
    __slots__ = ("encoding", "codec", "delimiter", "preamble", "preamble_why", "columns",
                 "raw_columns", "sample", "error")

    def __init__(self):
        self.encoding = ""      # 사람에게 보여줄 이름
        self.codec = ""         # 실제로 쓸 파이썬 코덱 이름
        self.delimiter = ","
        self.preamble = 0
        self.preamble_why = ""
        self.columns: List[str] = []
        self.raw_columns: List[str] = []
        self.sample: List[List[str]] = []
        self.error = ""


CODEC_SCAN_MAX = 64 * 1024 * 1024      # 이보다 큰 CSV 는 전수 확인을 포기하고 그 사실을 적는다


def _codec_for(entry: "Entry", head: bytes) -> Tuple[str, str]:
    """파일 **전체**를 디코드할 수 있는 코덱을 고른다.

    앞 64KB 만 보고 정하면 조용히 깨진다 — 실측: 113행짜리 식단 CSV 의 **끝 5행만** cp949
    한국어였고, 앞부분이 ASCII 라 utf-8 로 판정된 뒤 `errors="replace"` 가 그 5행을 U+FFFD
    로 바꿔 놓고도 "성공" 이라고 보고했다. 몇 달 뒤에나 발견될 종류의 유실이다.

    두 번째 값은 사람에게 보여줄 이름이다.
    """
    has_bom = head[:3] == b"\xef\xbb\xbf"

    def label(codec, note=""):
        if codec in ("utf-8-sig", "utf-8"):
            base = "utf-8 (BOM 있음)" if has_bom else "utf-8 (BOM 없음)"
        else:
            base = codec
        return base + note

    if entry.size > CODEC_SCAN_MAX:
        for enc in ENCODINGS:
            try:
                head.decode(enc)
                return enc, label(enc, " · 앞부분만 확인(파일이 큽니다)")
            except (UnicodeDecodeError, LookupError):
                continue
        return "utf-8", label("utf-8", " · 앞부분만 확인")

    import codecs as _codecs
    for enc in ENCODINGS:
        try:
            dec = _codecs.getincrementaldecoder(enc)(errors="strict")
        except LookupError:
            continue
        try:
            with entry.open() as fh:
                while True:
                    chunk = fh.read(1 << 20)
                    if not chunk:
                        dec.decode(b"", True)
                        break
                    dec.decode(chunk)
            return enc, label(enc)
        except UnicodeDecodeError:
            continue
        except Exception:
            break                       # 파일을 못 읽는 건 인코딩 문제가 아니다
    # 어느 코덱으로도 전부 읽히지 않는다 — 섞여 있다는 뜻이고, 그 사실을 적는다.
    for enc in ENCODINGS:
        try:
            head.decode(enc)
            return enc, label(enc, " · ⚠ 파일 안에 다른 인코딩이 섞여 있습니다")
        except (UnicodeDecodeError, LookupError):
            continue
    return "utf-8", label("utf-8", " · ⚠ 일부 글자를 못 읽습니다")


def _looks_binary(raw: bytes) -> bool:
    if b"\x00" in raw[:4096]:
        return True
    if raw[:8] in (b"\x89PNG\r\n\x1a\n",) or raw[:3] == b"\xff\xd8\xff" or raw[:4] == b"%PDF":
        return True
    return False


def fingerprint(entry: Entry) -> Fingerprint:
    fp = Fingerprint()
    try:
        with entry.open() as fh:
            raw = fh.read(HEAD_BYTES)
    except Exception as e:
        fp.error = "읽지 못했습니다: %s" % e
        return fp

    if not raw:
        fp.error = "빈 파일입니다(0바이트)."
        return fp
    if _looks_binary(raw):
        fp.error = "확장자는 CSV 지만 내용이 텍스트가 아닙니다."
        return fp

    # 인코딩은 **파일 전체**로 정한다. 앞부분만 보면 끝쪽 한글이 조용히 깨진다.
    fp.codec, fp.encoding = _codec_for(entry, raw)
    try:
        text = raw.decode(fp.codec, errors="replace")
    except LookupError:
        text = raw.decode("utf-8", errors="replace")
    head = text.lstrip("﻿")
    if head.lstrip()[:1] in ("{", "["):
        fp.error = "확장자는 CSV 지만 내용이 JSON 입니다."
        return fp

    try:
        fp.delimiter = csv.Sniffer().sniff(head[:4096], delimiters=",;\t").delimiter
    except Exception:
        fp.delimiter = ","

    rows = list(csv.reader(io.StringIO(head), delimiter=fp.delimiter))
    rows = [r for r in rows if r]
    if not rows:
        fp.error = "읽을 수 있는 줄이 없습니다."
        return fp

    fp.preamble, fp.preamble_why = _judge_preamble(rows)
    if len(rows) <= fp.preamble:
        fp.error = "머리말만 있고 헤더가 없습니다."
        return fp
    # 줄이 하나뿐인데 그게 데이터타입 식별자면 **헤더가 없는 것**이다.
    # 이걸 헤더로 승격시키면 컬럼 이름이 'weight','6311013','5' 가 되고, 하필 'weight'
    # 라는 이름 덕에 종류 인식까지 통과해 수량 NULL 8건이 조용히 들어간다.
    # 2차 증상('시각 칸이 없다')이 아니라 1차 원인을 말한다.
    if len(rows) == 1 and rows[0] and str(rows[0][0]).strip().lower().startswith("com.samsung"):
        fp.error = "헤더가 없습니다(줄이 하나뿐이고 그것이 데이터타입 식별자입니다)."
        return fp

    fp.raw_columns = [c.strip() for c in rows[fp.preamble]]
    fp.columns = [_suffix(c) for c in fp.raw_columns]
    if not any(fp.columns):
        fp.error = "헤더가 비어 있습니다."
        return fp
    # 마지막 줄은 64KB 경계에서 잘렸을 수 있다. **단 파일이 그보다 작으면 잘리지 않았다** —
    # 무조건 버리면 한 행짜리 파일의 표본이 통째로 비어 "값이 안 보인다" 가 된다.
    body = rows[fp.preamble + 1:]
    if len(raw) >= HEAD_BYTES and body:
        body = body[:-1]
    fp.sample = body[:SAMPLE_ROWS]
    return fp


def _judge_preamble(rows: List[List[str]]) -> Tuple[int, str]:
    """1행이 메타데이터인지 판정한다. **상수가 아니라 관측 결과다.**

    판정 근거를 문장으로 함께 돌려주는 게 핵심이다 — 리포트에 그대로 실어서 사람이
    "아닌데?" 라고 말할 수 있어야 한다.
    """
    if len(rows) < 2:
        return 0, "줄이 하나뿐이라 머리말로 보지 않았습니다"
    n0, n1 = len([c for c in rows[0] if c.strip()]), len(rows[1])
    if n0 < n1 and n0 <= max(3, n1 // 2):
        return 1, "1행=머리말로 판단(필드 %d < %d)" % (n0, n1)
    first = (rows[0][0] if rows[0] else "").strip().lower()
    if first.startswith("com.samsung") and n0 <= 4:
        return 1, "1행=머리말로 판단(첫 필드가 com.samsung… 이고 필드 %d개)" % n0
    numeric = sum(1 for c in rows[0] if _num(c) is not None)
    if rows[0] and numeric >= len(rows[0]) / 2.0:
        return 1, "1행=머리말로 판단(숫자 필드가 절반 이상 — 헤더처럼 생기지 않았습니다)"
    return 0, "1행=헤더로 판단"


# ═══ 종류 추론 ═══════════════════════════════════════════════════════════════

def infer_kind(name: str, columns: List[str]) -> Dict[str, Any]:
    # 신호어는 **파일 자신의 이름**에서만 찾는다. 경로 전체에 부분 일치시키면 조상 폴더나
    # 중첩 ZIP 이름의 토큰 하나가 그 아래 모든 CSV 를 컬럼도 보기 전에 확정해 버린다 —
    # 'heart_rate 백업/…exercise.csv' 가 통째로 '심박수' 로 분류돼 운동 기록이 버려졌다.
    # '!'(중첩 ZIP 구분자)를 '/' 보다 먼저 잘라야 'a.zip!sub/x.csv' 에서 x.csv 가 나온다.
    low_name = (str(name or "").lower().replace("\\", "/")
                .rsplit("!", 1)[-1].rsplit("/", 1)[-1])
    colset = set(columns or [])

    if low_name in HC_INTERNAL:
        return {"kind": None, "status": "internal", "label": "Health Connect 내부 표",
                "why": "앱이 살림에 쓰는 표라 건강 기록이 아닙니다"}

    for sign, label in UNSUPPORTED_SIGNS.items():
        if sign in low_name:
            return {"kind": None, "status": "unsupported", "label": label,
                    "why": "파일 이름에 '%s' 가 있습니다" % sign}

    # 한 기록을 여러 행으로 쪼갠 '조각' 파일. 이름보다 **부모 id 컬럼**이 결정적이다 —
    # sleep_id/exercise_id 가 있다는 건 이 행이 독립 기록이 아니라 남의 일부라는 뜻이다.
    # 이걸 그냥 받으면 같은 밤이 조각 수만큼 더해지고, datauuid 가 조각마다 달라
    # **중복 방지로는 원리적으로 못 막는다.** 재-import 를 해도 사라지지 않는다.
    frag = [w for w in FRAGMENT_NAME if w in low_name] + \
           [c for c in FRAGMENT_COLS if c in colset]
    if frag:
        return {"kind": None, "status": "unsupported", "label": "조각(구간) 기록",
                "why": "한 기록을 여러 행으로 쪼갠 파일로 보입니다(%s). 합계가 두 배가 "
                       "되지 않게 넣지 않았습니다" % ", ".join(frag[:2])}

    scores: Dict[str, int] = {}
    for kind, sig in SIGNS.items():
        s = 0
        for w in sig["name"]:
            if w in low_name:
                s += 3
        for c in sig["cols"]:
            if c in colset:
                s += 1
        if s:
            scores[kind] = s
    if not scores:
        return {"kind": None, "status": "unknown", "why": "아는 신호어가 하나도 없습니다"}

    ranked = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
    top, top_score = ranked[0]
    if top_score < SCORE_MIN:
        return {"kind": None, "status": "unknown",
                "why": "가장 그럴듯한 후보(%s)도 점수가 낮습니다(%d < %d)"
                       % (top, top_score, SCORE_MIN), "scores": scores}
    if len(ranked) > 1 and ranked[1][1] == top_score:
        # 추측해서 잘못 넣는 것보다 안 넣고 말하는 게 낫다.
        return {"kind": None, "status": "ambiguous",
                "why": "%s 와 %s 가 동점(%d)입니다" % (top, ranked[1][0], top_score),
                "scores": scores}
    return {"kind": top, "status": "ok", "score": top_score, "scores": scores}


def map_fields(kind: str, columns: List[str], raw_columns: List[str],
               sample: Optional[List[List[str]]] = None) -> Dict[str, Any]:
    """목표 필드마다 후보 접미사를 순서대로 시도한다. 결과를 **전부** 리포트에 싣는다.

    같은 이름 컬럼이 두 번 나오는 export 가 있다(실측). 먼저 나온 것을 그냥 쓰면
    **빈 컬럼이 이겨 수량이 전부 NULL 로 들어가고 거부 사유는 0건**이 된다 — 완벽한
    성공처럼 보이는 완전한 유실이다. 그래서 표본에 값이 든 쪽을 고르고, 중복 사실을
    리포트에 남긴다.
    """
    where: Dict[str, List[int]] = {}
    for i, c in enumerate(columns):
        where.setdefault(c, []).append(i)
    dup_names = [c for c, v in where.items() if len(v) > 1 and c]

    def _has_values(i: int) -> bool:
        for row in (sample or []):
            if i < len(row) and str(row[i]).strip():
                return True
        return False

    idx = {}
    for c, positions in where.items():
        pick = next((i for i in positions if _has_values(i)), positions[0])
        idx[c] = pick
    picked: Dict[str, int] = {}
    shown: Dict[str, str] = {}
    for field, cands in FIELD_CANDIDATES.get(kind, {}).items():
        for cand in cands:
            if cand in idx:
                picked[field] = idx[cand]
                shown[field] = raw_columns[idx[cand]] if idx[cand] < len(raw_columns) else cand
                break
    missing = [f for f in FIELD_CANDIDATES.get(kind, {}) if f not in picked]
    used = set(picked.values())
    unused = [raw_columns[i] if i < len(raw_columns) else columns[i]
              for i in range(len(columns)) if i not in used]
    need = []
    for req in REQUIRED.get(kind, ()):
        alts = req if isinstance(req, tuple) else (req,)
        if not any(a in picked for a in alts):
            need.append(" 또는 ".join(alts))
    return {"picked": picked, "shown": shown, "missing": missing,
            "unused": unused, "required_missing": need, "dup_columns": dup_names}


# ═══ 값 변환 ═════════════════════════════════════════════════════════════════

_ISO_PATTERNS = ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S.%f",
                 "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d")
_EPOCH_MIN = -2208988800.0      # 1900-01-01
_EPOCH_MAX = 253402300799.0     # 9999-12-31


def parse_offset(v) -> Optional[datetime.timedelta]:
    """`UTC+0900` 문자열 또는 밀리초 정수. 둘 다 문서화돼 있어 양쪽을 받는다."""
    if v is None or v == "":
        return None
    s = str(v).strip()
    # `UTC+0900` / `+09:00` 만 받는다. **끝까지 맞물려야** 한다 — 예전엔 search 라
    # `-999999999999999` 에서 앞 네 자리를 집어 '-99시간 99분' 을 만들어 냈다.
    m = re.fullmatch(r"(?:UTC|GMT)?\s*([+-])(\d{2}):?(\d{2})", s, re.IGNORECASE)
    if m:
        sign = 1 if m.group(1) == "+" else -1
        hh, mm = int(m.group(2)), int(m.group(3))
        if hh > 14 or mm > 59:
            return None
        return datetime.timedelta(hours=sign * hh, minutes=sign * mm)
    n = _num(s)
    if n is None:
        return None
    # 단위가 셋이다. 실물로 확인된 것만 적는다:
    #   시간  — 삼성헬스 CSV 의 일부 판
    #   초    — **Health Connect 내보내기의 start_zone_offset (실물 확인: 32400 = +09:00)**
    #   밀리초 — 삼성헬스 CSV 의 정수 오프셋 (32400000)
    # 유효 범위(±14시간)가 셋을 겹치지 않게 갈라 준다.
    try:
        if abs(n) <= 14:                      # 시간
            td = datetime.timedelta(hours=n)
        elif abs(n) <= 50400:                 # 초 (±14h = 50,400초)
            td = datetime.timedelta(seconds=n)
        else:                                 # 밀리초
            td = datetime.timedelta(milliseconds=n)
    except (OverflowError, ValueError):
        return None                           # 1e30 같은 쓰레기 — 행 하나만 버린다
    # 지구상 시간대는 ±14시간을 넘지 않는다. 그 밖은 오프셋이 아니라 오염된 값이다.
    return td if abs(td.total_seconds()) <= 14 * 3600 else None


def parse_time(v, offset: Optional[datetime.timedelta]) -> Tuple[Optional[datetime.datetime], str]:
    """시각 하나를 **로컬 시각(naive)** 으로 만든다. 두 번째 값은 어떻게 읽었는지의 설명이다.

    반환은 **언제나 tzinfo 없는 datetime** 이다. aware 와 naive 를 섞어 돌려주면 나중에
    `end > start` 한 번에 `TypeError` 로 터진다 — 수면 길이를 시작·끝으로 계산하는 자리가
    정확히 그 지뢰 위에 있다.
    """
    if v is None or str(v).strip() == "":
        return None, "빈 값"
    s = str(v).strip()
    n = _num(s)
    if n is not None and re.fullmatch(r"-?\d+(\.0+)?", s):
        digits = len(s.split(".")[0].lstrip("-"))
        if digits >= 12:
            secs, how = n / 1000.0, "에폭 밀리초"
        elif digits >= 9:
            secs, how = n, "에폭 초"
        else:
            return None, "숫자지만 시각으로 보이지 않습니다(%s)" % s
        # 나노초(19자리)·마이크로초(16자리) 값이 실제로 온다. 게이트가 없으면
        # fromtimestamp 가 OSError 를 던지고, 그게 임포트 **스레드를 죽여**
        # 리포트가 영영 안 오고 화면은 '가져오는 중' 에 영구히 멈춘다(실측 재현).
        if not (_EPOCH_MIN <= secs <= _EPOCH_MAX):
            return None, ("시각 범위를 벗어났습니다(%s — 나노초/마이크로초 단위일 수 "
                          "있습니다)" % s[:24])
        try:
            base = datetime.datetime.fromtimestamp(secs, datetime.timezone.utc)
            if offset is not None:
                return base.replace(tzinfo=None) + offset, how + " + time_offset"
            return base.astimezone().replace(tzinfo=None), how + " + PC 시간대"
        except (OSError, OverflowError, ValueError):
            return None, "시각으로 바꾸지 못했습니다(%s)" % s[:24]
    core = s.replace("Z", "").split("+")[0].strip()
    for pat in _ISO_PATTERNS:
        try:
            base = datetime.datetime.strptime(core, pat)
        except (ValueError, OverflowError):
            continue
        try:
            if offset is not None:
                return base + offset, "UTC 문자열 + time_offset"
        except (OverflowError, ValueError):
            return None, "시각에 시간대를 더하지 못했습니다(%s)" % s[:24]
        return base, "문자열(시간대 정보 없음 — 로컬 시간으로 읽었습니다)"
    return None, "시각 형식을 알 수 없습니다(%s)" % s[:24]


def _to_amount(kind: str, raw, unit_hint: str) -> Tuple[Optional[float], str]:
    """원본 수치를 우리 단위로. 계수는 여기서 **가정**하고 §중앙값 검사가 사후 검증한다."""
    n = _num(raw)
    if n is None:
        return None, ""
    if kind == "exercise":
        if n > 100000:
            return n / 60000.0, "ms → 분"
        if n > 1440:
            return n / 60.0, "초 → 분"
        return n, "분 그대로"
    if kind == "sleep":
        if n > 100000:
            return n / 3600000.0, "ms → 시간"
        if n > 48:
            return n / 60.0, "분 → 시간"
        return n, "시간 그대로"
    if kind == "water":
        # 값 크기(n > 50)로만 갈랐더니 '한 잔'(amount=1, unit=glass) 이 **1 L** 로 들어갔다.
        # 하루 8잔이면 8 L 이고, LIMITS(0~20)도 SANE_MEDIAN(0.05~6)도 통과해 아무도 못 막는다.
        # 그래서 단위를 읽고, 모르는 단위면 **추측하지 않고 수량 없이 저장한다**(0분 운동과 같은 처리).
        u = str(unit_hint or "").strip().lower()
        if any(w in u for w in _WATER_ML):
            return n / 1000.0, "ml → L"
        if any(w in u for w in _WATER_COUNT):
            return None, "잔 수(%s) — 한 잔의 용량을 알 수 없어 수량 없이 저장" % unit_hint
        if u and not any(w in u for w in _WATER_L):
            return None, "모르는 단위(%s) — 수량 없이 저장" % unit_hint
        if not u:
            return ((n / 1000.0, "ml → L(단위 칸 없음 — 값 크기로 추정)") if n > 50
                    else (n, "L 그대로(단위 칸 없음 — 값 크기로 추정)"))
        return n, "L 그대로"
    if kind == "body":
        # 파운드로 적힌 export 가 있다(실측). 159.6 lb 를 kg 칸에 그대로 넣으면
        # LIMITS(20~400) 안이라 아무도 안 막고 **값만 조용히 틀린다.** 단위를 읽는다.
        u = str(unit_hint or "").strip().lower()
        if u in ("lb", "lbs", "pound", "pounds", "파운드"):
            return n * 0.45359237, "lb → kg"
        return n, "kg 그대로"
    return n, "그대로"


# 물 단위. '잔/컵' 은 **부피가 아니다** — 한 잔이 몇 ml 인지 우리는 모른다.
_WATER_ML = ("ml", "밀리", "cc")
_WATER_L = ("l", "ℓ", "리터", "litre", "liter")
_WATER_COUNT = ("glass", "cup", "잔", "컵", "회", "개")

# '인분' 으로 볼 수 있는 단위. 이 밖의 단위(g/ml/oz…)는 분량이지 인분이 아니다.
_SERVING_UNITS = ("", "인분", "serving", "servings", "portion", "회", "개")


def _meal_amount(raw, unit_raw) -> Tuple[float, str]:
    """식단 수량을 우리 단위(인분)로. 두 번째 값은 원문 분량 표기(없으면 빈 문자열).

    삼성의 `food_intake.amount` 는 g/ml 다. 그걸 인분 칸에 그대로 넣으면 LIMITS 밖이라
    행이 통째로 버려지고 **칼로리까지 같이 사라진다.** 분량은 기록으로 남기되 수량은
    1인분으로 둔다 — 화면의 '인분' 이 거짓말하지 않게.
    """
    n = _num(raw)
    u = str(unit_raw or "").strip().lower()
    if n is None:
        return 1.0, ""
    if u in _SERVING_UNITS and 0.1 <= n <= 20:
        return n, ""                      # 진짜 인분으로 보인다
    return 1.0, ("%g %s" % (n, u)).strip()


def _fit_detail(detail: Dict[str, Any]) -> Optional[str]:
    """`DETAIL_MAX` 절단이 JSON 을 깨뜨린다. 잘린 JSON 을 넘기느니 키를 뺀다."""
    d = {k: v for k, v in (detail or {}).items() if v not in (None, "")}
    if not d:
        return None
    order = [k for k in DETAIL_PRIORITY if k in d] + \
            [k for k in d if k not in DETAIL_PRIORITY]
    while order:
        try:
            s = json.dumps({k: d[k] for k in order}, ensure_ascii=False)
        except Exception:
            return None
        if len(s) <= DETAIL_MAX:
            return s
        order.pop()
    return None


def utc_seed(v) -> Optional[str]:
    """해시 씨앗용 **시간대 독립** 키.

    PC 시간대는 기록 내용이 아니라 환경이다. 접힌 로컬 시각을 씨앗에 넣으면, 여행 가서
    시간대를 바꾸거나 PC 를 옮긴 뒤 같은 파일을 다시 넣었을 때 **과거 전량이 새 기록으로
    다시 들어온다.** 그래서 파일에 적힌 값 자체를 키로 쓴다.
    """
    s = str(v or "").strip()
    if not s:
        return None
    n = _num(s)
    if n is not None and re.fullmatch(r"-?\d+(\.0+)?", s):
        d = len(s.split(".")[0].lstrip("-"))
        if d >= 12:
            return "e%d" % int(n)            # 에폭 ms — 이미 절대시각이다
        if d >= 9:
            return "e%d" % int(n * 1000)
        return None
    return "s%s" % s                          # 문자열은 파일에 적힌 그대로


def make_ext_id(kind: str, uuid_val, when: Optional[datetime.datetime],
                amount, title, extra: str = "", time_key: Optional[str] = None
                ) -> Optional[str]:
    """중복 방지의 전부. **파일명·행번호·export 타임스탬프를 재료로 쓰지 않는다** —
    다음 달 재-export 때 같은 기록이 다른 id 가 되어 전량 중복되기 때문이다.

    `extra` 는 행을 구분하는 추가 재료다. 식단은 g/ml 를 1인분으로 접기 때문에 수량이
    구분자 역할을 못 한다 — 같은 끼니에 같은 음식이 두 줄이면(리필·추가분) 씨앗이 같아져
    **두 번째 줄이 '이미 있던 것' 으로 위장되어 사라진다.** 원문 분량을 씨앗에 넣어 막는다.
    """
    u = str(uuid_val or "").strip()
    if u:
        cand = "%s:%s" % (kind, u)
        if len(cand) <= EXT_ID_MAX:
            return cand
        return "%s:h:%s" % (kind, hashlib.sha1(cand.encode("utf-8")).hexdigest()[:32])
    key = time_key or (when.isoformat() if when is not None else None)
    if key is None:
        return None                          # 재료가 없다 — 넣지 않는다(조용히 두 배가 된다)
    # 해시가 어차피 32자로 접히므로 제목을 40자에서 자를 이유가 없다(긴 메뉴명 충돌).
    seed = "%s|%s|%s|%s|%s" % (kind, key, amount, extra, str(title or "")[:120])
    return "%s:h:%s" % (kind, hashlib.sha1(seed.encode("utf-8")).hexdigest()[:32])


# ═══ 파일 하나를 행으로 ══════════════════════════════════════════════════════

def iter_rows(entry: Entry, fp: Fingerprint,
              on_cut: Optional[Callable[[str], None]] = None) -> Iterator[List[str]]:
    """스트리밍. 파일을 통째로 리스트에 담지 않는다.

    **중간에 끊기면 조용히 끝내지 않는다.** 제너레이터가 그냥 멈추면 호출부는 그걸
    '파일이 여기서 끝났다' 와 구분할 수 없어, 41행 중 21행만 들어오고도 화면엔
    "새로 20건" 만 뜬다 — 사라진 21행이 네 칸 어디에도 안 잡힌다(실측 재현).
    끊긴 사유를 `on_cut` 으로 밖에 알린다. 몇 행이 사라졌는지는 알 수 없으므로
    그것도 그대로 말한다.
    """
    enc = fp.codec or "utf-8"
    try:
        fh = entry.open()
    except Exception as e:
        logger.warning("health_import: %s 를 열지 못했습니다: %s", entry.name, e)
        if on_cut:
            on_cut("파일을 열지 못했습니다: %s" % e)
        return
    try:
        # errors="replace" 로 읽으면 깨진 글자가 조용히 통과하고, 그 깨진 제목이
        # 해시 ext_id 의 재료가 되어 재-import 때 중복까지 만든다. 엄격하게 읽고
        # 실패하면 그 사실을 말한다.
        text = io.TextIOWrapper(fh, encoding=enc, errors="strict", newline="")
        reader = csv.reader(text, delimiter=fp.delimiter)
        for i, row in enumerate(reader):
            if i < fp.preamble + 1:
                continue
            if row:
                yield row
    except UnicodeDecodeError as e:
        logger.warning("health_import: %s 인코딩(%s)으로 끝까지 못 읽었습니다: %s",
                       entry.name, enc, e)
        if on_cut:
            on_cut("%s 로 읽다가 중간에서 실패했습니다 — 이 지점부터의 행은 "
                   "가져오지 못했습니다" % enc)
    except Exception as e:
        logger.warning("health_import: %s 읽는 중 중단: %s", entry.name, e)
        if on_cut:
            on_cut("읽는 중 끊겼습니다(%s) — 이 지점부터의 행은 가져오지 못했습니다"
                   % type(e).__name__)
    finally:
        try:
            fh.close()
        except Exception:
            pass


def _row_dict(row: List[str], ncols: int) -> List[str]:
    """행 길이가 헤더와 달라도 오류가 아니다.

    - 길면: 꼬리의 **빈 문자열만** 버린다(모든 행이 쉼표로 끝나는 export 가 보고돼 있다).
      빈 게 아니면 그대로 둔다 — 데이터를 말없이 버리지 않는다.
    - 짧으면: 없는 칸은 빈 문자열.
    """
    r = list(row)
    while len(r) > ncols and r and r[-1].strip() == "":
        r.pop()
    if len(r) < ncols:
        r.extend([""] * (ncols - len(r)))
    return r


# ═══ 계획 세우기 (DB 를 건드리지 않는다) ═══════════════════════════════════════

def build_plan(container: Container, emit: Optional[Callable] = None,
               cancel: Optional[threading.Event] = None) -> Dict[str, Any]:
    """무엇이 들어있는지 관측만 한다. **DB 는 열지도 않는다.**"""
    plan: List[Dict[str, Any]] = []
    unsupported: List[Dict[str, Any]] = []
    lookups: List[Dict[str, Any]] = []
    internals: List[str] = []
    unknown: List[Dict[str, Any]] = []
    ignored: Dict[str, int] = {}
    warnings: List[str] = []

    csvs = [e for e in container.entries if e.tabular]
    for e in container.entries:
        if not e.tabular:
            ignored[e.ext or "(확장자 없음)"] = ignored.get(e.ext or "(확장자 없음)", 0) + 1

    for i, e in enumerate(csvs):
        if cancel is not None and cancel.is_set():
            warnings.append("사용자가 중단했습니다.")
            break
        if emit:
            emit({"phase": "scan", "file": e.name, "done": i, "total": len(csvs)})
        fp = fingerprint(e)
        if fp.error:
            unknown.append({"file": e.name, "columns": [], "why": fp.error})
            continue
        guess = infer_kind(e.name, fp.columns)
        if guess["status"] == "internal":
            internals.append(e.name)
            continue
        if guess["status"] == "lookup":
            lookups.append({"file": e.name, "label": guess["label"],
                            "why": guess["why"], "columns": fp.raw_columns[:24]})
            continue
        if guess["status"] == "unsupported":
            unsupported.append({"file": e.name, "label": guess["label"],
                                "why": guess["why"], "columns": fp.raw_columns[:24]})
            continue
        if guess["status"] != "ok":
            unknown.append({"file": e.name, "columns": fp.raw_columns[:24],
                            "why": guess["why"], "encoding": fp.encoding,
                            "preamble": fp.preamble_why})
            continue
        kind = guess["kind"]
        mp = map_fields(kind, fp.columns, fp.raw_columns, fp.sample)
        item = {"kind": kind, "file": e.name, "origin": e.path, "bytes": e.size,
                "encoding": fp.encoding, "preamble": fp.preamble,
                "preamble_why": fp.preamble_why, "score": guess.get("score"),
                "mapping": mp["shown"], "missing": mp["missing"],
                "unused": mp["unused"][:40], "unused_n": len(mp["unused"]),
                "columns": fp.raw_columns, "sample": fp.sample,
                "dup_columns": mp["dup_columns"],
                "rows_estimate": _estimate_rows(e, fp)}
        if "start" not in mp["picked"]:
            # 여기서 둘을 **갈라야** 한다. 시각 칸이 하나도 없으면 그건 로그가 아니라
            # 참고표(음식 사전 등)다 — 우리 잘못이 아니다. 그런데 시각처럼 생긴 칸이
            # 있는데 우리가 그 이름을 모르는 것뿐이라면, '참고표' 라고 부르는 건 **거짓말**이다.
            # 후자는 이름을 알려 줘야 다음 판에 후보 목록을 채울 수 있다.
            timeish = [c for c in fp.raw_columns if any(
                w in _suffix(c) for w in ("time", "date", "epoch", "millis", "시각", "일시"))]
            if timeish:
                item["status"] = "mapping_failed"
                item["why"] = ("시각으로 쓸 칸을 못 찾았습니다. 시각처럼 보이는 칸은 있는데 "
                               "아는 이름이 아닙니다: %s" % ", ".join(timeish[:6]))
                plan.append(item)
                continue
            lookups.append({"file": e.name, "label": "%s 참고표" % kind,
                            "why": "시각 칸이 하나도 없어 기록이 아니라 참고표로 봤습니다",
                            "columns": fp.raw_columns[:24]})
            continue
        if mp["required_missing"]:
            item["status"] = "mapping_failed"
            item["why"] = ("꼭 필요한 칸을 못 찾았습니다: %s"
                           % ", ".join(mp["required_missing"]))
        else:
            item["status"] = "ready"
        # 머리말과 헤더만 있고 데이터가 0행인 파일이 실제로 온다(실측 픽스처).
        # 이걸 말 없이 두면 화면에 '식단 0건' 만 남아 **실패와 구분이 안 된다.**
        if not fp.sample and e.size < HEAD_BYTES:
            item["note"] = "데이터 행이 없습니다(머리말과 헤더만 있습니다)"
        plan.append(item)

    warnings.extend(container.warnings)
    if not csvs and container.kind != "sqlite":
        warnings.append("읽을 수 있는 표가 하나도 없습니다. 폴더를 잘못 고르셨을 수 있습니다.")

    if internals:
        warnings.append("Health Connect 내부 관리 표 %d개는 건너뛰었습니다(건강 기록이 "
                        "아닙니다)." % len(internals))
    return {"plan": plan, "unsupported": unsupported, "lookups": lookups,
            "unknown": unknown, "internals": internals,
            "ignored": ignored, "warnings": warnings,
            "container": {"kind": container.kind, "path": container.path,
                          "note": container.note, "files": len(container.entries)}}


def _estimate_rows(entry: Entry, fp: Fingerprint) -> int:
    """정확한 행 수는 전체를 읽어야 안다. 계획 단계에서는 **추정**이고 그렇게 표시한다."""
    if not fp.sample:
        return 0
    avg = max(1.0, sum(len(",".join(r)) + 2 for r in fp.sample) / float(len(fp.sample)))
    return max(0, int(entry.size / avg) - 1)


# ═══ 실행 ════════════════════════════════════════════════════════════════════

def convert_file(entry: Entry, item: Dict[str, Any],
                 cancel: Optional[threading.Event] = None
                 ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """계획 한 줄을 실제 행으로 바꾼다. 거부 사유를 세어서 함께 돌려준다.

    `cancel` 을 받는 이유: 이걸 안 보면 30만 행짜리 파일에서 '중단' 을 눌러도 그 파일을
    끝까지 변환한 뒤에야 멈춘다. 그동안 dict 30만 개가 메모리에 쌓이고 화면은 계속
    '가져오는 중' 이다.
    """
    kind = item["kind"]
    fp = fingerprint(entry)
    if fp.error:
        return [], {"rejected": 0, "reasons": {"read_failed": 1}, "notes": [fp.error]}
    mp = map_fields(kind, fp.columns, fp.raw_columns, fp.sample)
    pick = mp["picked"]
    ncols = len(fp.columns)
    rows: List[Dict[str, Any]] = []
    reasons: Dict[str, int] = {}
    samples: List[Dict[str, Any]] = []
    how_time = ""
    amounts: List[float] = []
    ok_amounts: List[float] = []
    codes: Dict[str, int] = {}
    unit_note = ""

    def bump(key, detail=None):
        reasons[key] = reasons.get(key, 0) + 1
        if detail is not None and len([s for s in samples if s["reason"] == key]) < 3:
            samples.append({"reason": key, "detail": detail})

    def cell(r, field):
        i = pick.get(field)
        return r[i] if i is not None and i < len(r) else None

    cut_reasons: List[str] = []
    cancelled = False
    for lineno, raw_row in enumerate(iter_rows(entry, fp, cut_reasons.append),
                                     start=fp.preamble + 2):
        if cancel is not None and (lineno & 0x1FF) == 0 and cancel.is_set():
            cancelled = True
            break
        r = _row_dict(raw_row, ncols)
        off = parse_offset(cell(r, "offset"))
        when, how = parse_time(cell(r, "start"), off)
        if how_time == "" and how:
            how_time = how
        if when is None:
            bump("bad_time", "%s행: %s" % (lineno, how))
            continue

        serving = ""
        if kind == "meal":
            # **식단의 amount 는 우리 쪽에서 '인분' 이다.** 삼성은 여기에 g/ml 를 넣는다
            # (실측: amount=210.0, unit='g'). 그걸 그대로 받으면 전량이 LIMITS(0.1~20)에
            # 걸려 **칼로리까지 통째로 버려진다** — 식단에서 정작 값진 건 칼로리다.
            # 그래서 분량은 detail 에 원문 그대로 남기고 amount 는 1인분으로 둔다.
            amount, unote = _meal_amount(cell(r, "amount"), cell(r, "unit"))
            serving = unote
        else:
            amount, unote = _to_amount(kind, cell(r, "amount"), cell(r, "unit"))
        if unote and not unit_note:
            unit_note = unote
        # 시작·끝만 있고 길이 컬럼이 없는 export 가 있다(Health Connect 가 그렇다).
        # 그때는 끝 시각으로 길이를 낸다. 수면은 시간, 운동은 분.
        if amount is None and kind in ("sleep", "exercise"):
            end, _ = parse_time(cell(r, "end"), off)
            if end and end > when:
                span = (end - when).total_seconds()
                amount = round(span / 3600.0, 2) if kind == "sleep" else round(span / 60.0, 1)
                if not unit_note:
                    unit_note = "시작·끝으로 계산"
        if amount is not None:
            amounts.append(amount)          # 판정용 모집단 — 여기엔 이상치도 들어간다

        title = str(cell(r, "title") or "").strip()
        if kind == "exercise" and title and re.fullmatch(r"\d+", title):
            # 운동 종목 코드 → 이름표는 **만들지 않는다.** 미검증 표로 라벨을 붙이면
            # 틀린 이름이 일지에 남고 사용자는 그걸 알아챌 수 없다. 코드를 그대로 보여주고
            # 어떤 코드가 나왔는지는 리포트에 histogram 으로 올린다.
            codes[title] = codes.get(title, 0) + 1
            title = "운동(코드 %s)" % title

        kcal = _num(cell(r, "kcal"))
        if kcal is not None and not (0 <= kcal <= KCAL_MAX):
            kcal = None
            bump("kcal_dropped")

        # 수면의 날짜는 **기상 시각** 기준이다. 사람은 "어제 6시간 잤다" 를 아침에 말한다.
        day_at = when
        if kind == "sleep" and amount:
            day_at = when + datetime.timedelta(hours=float(amount))

        lo_hi = LIMITS.get(kind)
        if amount is not None and lo_hi and not (lo_hi[1] <= amount <= lo_hi[2]):
            if kind == "exercise" and amount < lo_hi[1]:
                # 0분 운동: 버리지 않고 **수량 없이** 저장한다. 기록은 남고 합계는 안 망가진다.
                bump("no_amount", "%s행: %s%s" % (lineno, cell(r, "amount") or "", ""))
                amount = None
            else:
                bump("out_of_range", "%s행: %s %s (허용 %s~%s)"
                     % (lineno, amount, lo_hi[0], lo_hi[1], lo_hi[2]))
                continue
        if amount is not None:
            ok_amounts.append(amount)       # 범위를 통과한 값만 — 중앙값은 이걸로 본다

        # 씨앗은 **파일에 적힌 값**으로 만든다 — 접힌 로컬 시각도, 1인분으로 접은 수량도
        # 쓰지 않는다. 둘 다 우리 쪽 가공물이라 환경이 바뀌면 같은 기록이 다른 id 가 된다.
        ext_id = make_ext_id(kind, cell(r, "ext"), when, amount, title,
                             extra="%s|%s" % (serving, "" if kcal is None else int(kcal)),
                             time_key=utc_seed(cell(r, "start")))
        if not ext_id:
            bump("no_ext_id", "%s행" % lineno)
            continue

        detail = {"src": "samsung"}
        for f in ("distance", "body_fat", "skeletal_muscle", "bmi", "meal_type",
                  "protein", "carbohydrate", "total_fat", "sleep_stage", "device",
                  "exercise_type"):
            if f in fp.columns:
                v = r[fp.columns.index(f)]
                if v not in (None, ""):
                    detail[f] = v
        if kind == "exercise" and amount is None:
            detail["raw_duration_ms"] = str(cell(r, "amount") or "")
        if serving:
            detail["serving"] = serving   # 원문 분량(210 g 등) — 인분으로 접었다는 흔적

        rows.append({
            "kind": kind, "day": day_at.strftime("%Y-%m-%d"),
            "at": when.strftime("%Y-%m-%dT%H:%M:%S"), "title": title,
            "amount": amount, "kcal": int(kcal) if kcal is not None else None,
            "estimated": 0,          # 우리 LLM 이 추정한 게 아니다. 기기 추정은 detail.src 에.
            "detail": _fit_detail(detail), "ext_id": ext_id,
        })

    # 단위 계수를 잘못 잡으면 전량이 조용히 사라진다. 판정 기준은 **중앙값 하나**다.
    # 표본이 UNIT_JUDGE_MIN 미만이면 아예 판정하지 않는다(LIMITS 가 이미 지키고 있다). 거부 비율로 판정했더니 0분 운동 3건(정당한 값이다)
    # 때문에 비율이 57%가 되어 같은 파일의 정상 30·60·45분까지 함께 막혔다.
    # 계수가 진짜 틀렸다면 소수가 아니라 **분포 전체**가 어긋나므로 중앙값이 잡아낸다.
    # 중앙값은 이상치 몇 건에 흔들리지 않는다 — 그게 평균 대신 중앙값을 쓰는 이유다.
    med = _median(amounts)
    sane = SANE_MEDIAN.get(kind)
    suspect = ""
    if len(amounts) >= UNIT_JUDGE_MIN and med is not None and sane             and not (sane[0] <= med <= sane[1]):
        u = (LIMITS.get(kind) or ("",))[0]
        suspect = ("값의 중앙값(%s)이 정상 범위(%g~%g)를 벗어나 단위 변환(%s)이 틀렸을 수 "
                   "있습니다 — 가져오지 않았습니다"
                   % (_unit_join(med, u), sane[0], sane[1], unit_note or "그대로"))
    return rows, {"reasons": reasons, "samples": samples, "time_how": how_time,
                  "unit_note": unit_note, "median": med, "unit_suspect": suspect,
                  "exercise_codes": codes, "cut": cut_reasons, "cancelled": cancelled}


# ═══ 잡 — UI 를 막지 않는다 ═══════════════════════════════════════════════════

class HealthImportJob(object):
    """스캔 → 계획 → (확인 후) 실행. 데몬 스레드에서 돌고 진행은 push 로 흘린다.

    `dry_run=True` 면 계획까지만 하고 **DB 를 열지도 않는다.** 사용자가 리포트를 보고
    '가져오기' 를 누르면 같은 경로로 `dry_run=False` 를 한 번 더 부른다. 두 번 읽는 비용은
    계획 단계가 파일당 64KB 만 읽으므로 싸고, 대신 호출 사이에 상태를 들고 있지 않아도 된다.
    """

    _seq = 0
    _seq_lock = threading.Lock()

    def __init__(self, path: str, opts: Dict[str, Any], store, emit=None):
        with HealthImportJob._seq_lock:
            HealthImportJob._seq += 1
            self.id = "hi-%d" % HealthImportJob._seq
        self.path = path
        self.opts = opts or {}
        self.store = store
        self.emit_fn = emit
        self.cancel = threading.Event()
        self.state = "queued"
        self.report: Dict[str, Any] = {}
        self._thread: Optional[threading.Thread] = None

    # ── 바깥에서 보는 것 ─────────────────────────────────────────────────────
    def alive(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def start(self) -> None:
        self._thread = threading.Thread(target=self.run, daemon=True,
                                        name="health-import-%s" % self.id)
        self._thread.start()

    # ── 안쪽 ────────────────────────────────────────────────────────────────
    def _emit(self, payload: Dict[str, Any]) -> None:
        """시각화 실패가 가져오기를 멈추면 안 된다 — 전부 삼킨다."""
        if not self.emit_fn:
            return
        try:
            p = dict(payload)
            p["job"] = self.id
            self.emit_fn(p)
        except Exception:
            pass

    def run(self) -> None:
        dry = bool(self.opts.get("dry_run", True))
        self.state = "scanning"
        got = resolve_container(self.path, self.opts.get("password") or None)
        if not got.get("ok"):
            self.state = "failed"
            self.report = {"ok": False, "reason": got.get("reason", "열지 못했습니다"),
                           "needs_password": bool(got.get("needs_password"))}
            self._emit({"phase": "failed", "report": self.report})
            return

        container = got["container"]
        try:
            plan = build_plan(container, emit=self._emit, cancel=self.cancel)
            plan["ok"] = True
            plan["dry_run"] = dry
            if self.cancel.is_set():
                self.state = "cancelled"
                self.report = plan
                self._emit({"phase": "cancelled", "report": plan})
                return
            if dry:
                self.state = "planned"
                self.report = plan
                self._emit({"phase": "plan", "report": plan})
                return
            self.state = "importing"
            self._apply(container, plan)
        except BaseException as e:
            # **여기가 없으면 스레드가 죽고 리포트가 영영 안 온다.** 화면은 '가져오는 중'
            # 에 영구히 멈추고, 그 사이 저장된 부분은 남아 사용자는 뭐가 들어갔는지 모른다.
            logger.error("health_import: 가져오기 중단: %s", e, exc_info=True)
            rep = dict(self.report or {})
            rep.update({"ok": False,
                        "reason": "가져오는 중 오류가 났습니다: %s" % e})
            self.state = "failed"
            self.report = rep
            self._emit({"phase": "failed", "report": rep})
        finally:
            container.close()

    def _apply(self, container: Container, plan: Dict[str, Any]) -> None:
        by_name = {e.name: e for e in container.entries}
        ready = [it for it in plan["plan"] if it["status"] == "ready"]
        total_bytes = sum(it.get("bytes", 0) for it in ready) or 1
        done_bytes = 0
        result = {"seen": 0, "added": 0, "duplicated": 0, "rejected": 0,
                  "failed": False, "reasons": {}, "samples": [], "files": []}

        for it in ready:
            if self.cancel.is_set():
                break
            entry = by_name.get(it["file"])
            if entry is None:
                continue
            self._emit({"phase": "import", "file": it["file"],
                        "done": done_bytes, "total": total_bytes})
            rows, meta = convert_file(entry, it, cancel=self.cancel)
            fileinfo = {"file": it["file"], "kind": it["kind"],
                        "time_how": meta.get("time_how", ""),
                        "unit_note": meta.get("unit_note", ""),
                        "codes": meta.get("exercise_codes", {})}
            if meta.get("unit_suspect"):
                fileinfo["skipped"] = meta["unit_suspect"]
                result["files"].append(fileinfo)
                done_bytes += it.get("bytes", 0)
                continue
            wrote = self.store.import_rows(
                rows, source="samsung", cancel=self.cancel,
                progress=lambda d, t, _b=done_bytes, _s=it.get("bytes", 0), _n=len(rows) or 1:
                    self._emit({"phase": "import", "file": it["file"],
                                "done": _b + int(_s * (d / float(_n))), "total": total_bytes}))
            for k in ("seen", "added", "duplicated", "rejected"):
                result[k] += wrote.get(k, 0)
            for k, v in (wrote.get("reasons") or {}).items():
                result["reasons"][k] = result["reasons"].get(k, 0) + v
            for k, v in (meta.get("reasons") or {}).items():
                result["reasons"][k] = result["reasons"].get(k, 0) + v
                result["rejected"] += v if k not in ("kcal_dropped", "no_amount") else 0
            result["samples"].extend((meta.get("samples") or [])[:3])
            result["samples"].extend((wrote.get("samples") or [])[:3])
            fileinfo["added"] = wrote.get("added", 0)
            fileinfo["duplicated"] = wrote.get("duplicated", 0)
            if wrote.get("failed"):
                # 트랜잭션이 통째로 롤백됐다. '완료' 라고 쓰면 안 된다.
                result["failed"] = True
                fileinfo["error"] = "저장 실패 — 이 파일은 한 건도 저장되지 않았습니다."
            if meta.get("cut"):
                fileinfo["cut"] = meta["cut"][:2]
                result["failed"] = result["failed"]      # cut 은 실패가 아니라 부분 유실
            if meta.get("cancelled"):
                fileinfo["cut"] = (fileinfo.get("cut") or []) + ["중단해서 이 파일은 일부만 읽었습니다"]
            result["files"].append(fileinfo)
            done_bytes += it.get("bytes", 0)
            # 파일마다 공개한다 — 중간에 죽어도 여기까지의 셈은 남는다.
            plan["result"] = result
            self.report = plan

        plan["result"] = result
        self.report = plan
        self.state = "cancelled" if self.cancel.is_set() else "done"
        self._emit({"phase": self.state, "report": plan})


# ═══ SQLite 어댑터 — Health Connect 예약 내보내기 ═══════════════════════════
#
# **스키마를 모른다.** 구글은 이 내보내기 sqlite 의 표·컬럼을 공식 문서화한 적이 없다.
# 그래서 CSV 때와 똑같이 간다 — 표 이름과 컬럼을 *관측*해서 리포트에 싣고, 종류 추론과
# 컬럼 매핑은 이미 있는 코어(SIGNS / FIELD_CANDIDATES)가 그대로 처리한다.
# 여기서 하는 일은 하나뿐이다: **표 하나를 CSV 한 장처럼 보이게 만드는 것.**
#
# 그래서 sleep_stage 조각 걸러내기, 담을 곳 없는 타입 보고, 단위 중앙값 검증, ext_id
# 중복 방지가 전부 공짜로 따라온다. 코어에 sqlite 를 아는 코드가 한 줄도 없다.

SQL_MAX_TABLES = 500            # 표가 이보다 많으면 우리가 아는 형식이 아니다
SQL_PREVIEW_ROWS = 3


def _blob_hex(v: bytes) -> str:
    h = v.hex()
    return h if len(h) <= 32 else (h[:32] + "…")


class _TableStream(io.RawIOBase):
    """sqlite 표 하나를 **CSV 바이트 스트림처럼** 읽게 해 주는 껍데기.

    표를 통째로 메모리에 올리지 않는다 — 커서에서 필요한 만큼만 꺼내 인코딩한다.
    이러면 `iter_rows` 가 파일과 표를 구분하지 않아도 된다.
    """

    def __init__(self, db_path: str, table: str):
        super().__init__()
        self._conn = sqlite3.connect("file:%s?mode=ro" % db_path.replace("\\", "/"), uri=True)
        self._cur = self._conn.execute('SELECT * FROM "%s"' % table.replace('"', '""'))
        cols = [d[0] for d in (self._cur.description or [])]
        self._buf = self._encode([cols])
        self._done = False

    @staticmethod
    def _encode(rows) -> bytes:
        out = io.StringIO()
        wr = csv.writer(out, lineterminator="\n")
        for r in rows:
            # BLOB 은 16진수로. uuid(16바이트)는 32자에 딱 맞아 **그대로 살아남는다** —
            # 그게 중복 방지 재료가 되므로 잘리면 안 된다. 진짜로 잘렸을 때만 표시한다.
            wr.writerow(["" if v is None else
                         (_blob_hex(v) if isinstance(v, (bytes, bytearray)) else v)
                         for v in r])
        return out.getvalue().encode("utf-8")

    def readable(self) -> bool:
        return True

    def readinto(self, b) -> int:
        want = len(b)
        while len(self._buf) < want and not self._done:
            chunk = self._cur.fetchmany(256)
            if not chunk:
                self._done = True
                break
            self._buf += self._encode(chunk)
        n = min(want, len(self._buf))
        b[:n] = self._buf[:n]
        self._buf = self._buf[n:]
        return n

    def close(self) -> None:
        try:
            self._conn.close()
        except Exception:
            pass
        super().close()


def sqlite_entries(db_path: str) -> Tuple[List[Entry], List[str]]:
    """sqlite 파일 하나 → 표마다 Entry. 두 번째 값은 사람에게 할 말이다.

    **빈 표는 만들지 않는다.** HC 내보내기는 표가 70개쯤 되는데 대부분 비어 있어서,
    다 만들면 리포트가 '못 알아본 것' 60줄로 뒤덮여 정작 볼 것을 못 본다.
    다만 몇 개를 건너뛰었는지는 말한다 — 조용히 지우는 것과 다르다.
    """
    notes: List[str] = []
    try:
        conn = sqlite3.connect("file:%s?mode=ro" % db_path.replace("\\", "/"), uri=True)
    except Exception as e:
        return [], ["SQLite 파일을 열지 못했습니다: %s" % e]
    try:
        names = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
    except Exception as e:
        conn.close()
        return [], ["SQLite 파일이 손상된 것 같습니다: %s" % e]
    if len(names) > SQL_MAX_TABLES:
        conn.close()
        return [], ["표가 %d개나 됩니다 — 우리가 아는 형식이 아닙니다." % len(names)]

    entries, empty = [], 0
    for t in sorted(names):
        try:
            n = conn.execute('SELECT COUNT(*) FROM "%s"' % t.replace('"', '""')).fetchone()[0]
        except Exception:
            n = 0
        if not n:
            empty += 1
            continue
        entries.append(Entry(t, "%s#%s" % (os.path.basename(db_path), t), int(n),
                             lambda p=db_path, tb=t: _TableStream(p, tb), tabular=True))
    conn.close()
    if empty:
        notes.append("빈 표 %d개는 건너뛰었습니다(내보내기에 항상 들어 있는 자리입니다)." % empty)
    if not entries:
        notes.append("표는 있는데 행이 하나도 없습니다 — 아직 동기화된 데이터가 없을 수 있습니다.")
    return entries, notes
