# -*- coding: utf-8 -*-
"""작업 결과 뷰 모델 — **자르는 일은 전부 여기서** 한다.

왜 폰이 아니라 PC 가 자르는가
-----------------------------
설계서 §F-5 의 원칙은 "폰은 PC 가 만든 뷰 모델을 그리기만 한다"다. diff 184줄을
통째로 내려보내고 폰에서 6개씩 끊으면 끊는 규칙이 두 곳(PC 생성기·폰 렌더러)에
생기고, 둘이 어긋나는 순간 "변경 12건"이라 써 놓고 11개만 보이는 화면이 된다.
그래서 페이지 경계·필터·축소본 선택은 전부 이 모듈이 정하고, 폰은 받은 배열을
순서대로 그린다.

무엇을 나누고 무엇을 합쳤는가
-----------------------------
    저장 = view.json 한 장          → 잘리지 않은 정본. 스냅샷이라 나중에 안 바뀐다.
    응답 = 요청한 만큼만            → 매번 그 한 장에서 새로 잘라 낸다(정본은 안 건드린다).

    이미지    → 같은 job 폴더에 파일로 둔다. 뷰 모델에는 서빙 경로만 남는다.
    축소본    → 원본 옆에 나란히(bode.thumb.png). 못 만들었으면 원본을 주되
                **원본이라고 말한다**(설계서 §1.2 상태 정직성).

색은 여기서 보내지 않는다(§7.1). kind 네 가지만 보내고 색 매핑은 폰이 가진다 —
팔레트가 바뀌면 앱만 고치면 되고, 이미 저장된 스냅샷을 소급해 고칠 일이 없다.

⚠ src 라는 이름이 §7.1 안에서 두 가지 뜻으로 쓰인다: job 의 src 는 출처 문자열
   (vfd_param_gen · VBA 파이프라인)이고, image 블록의 src 는 이미지 경로다.
   설계서를 따라 이름을 그대로 두되, 섞지 않도록 여기 적어 둔다.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

# ⚠ 최상단에서 가져와야 한다. 이 파일은 `from __future__ import annotations` 라
# 애노테이션이 전부 문자열이고, FastAPI 는 그 문자열을 **모듈 전역**에서 푼다.
# 함수 안에서 import 하면 Request 를 못 찾아 경로 인자를 쿼리 파라미터로 오인하고
# 이 모듈의 모든 엔드포인트가 422 로 죽는다(이 저장소에서 실제로 겪은 사고다).
from fastapi import Request, HTTPException
from fastapi.responses import FileResponse

try:
    # 축소본 전용 의존성. 없으면 원본을 주고 그렇다고 말한다 — import 실패로 앱이
    # 죽으면 안 된다(게이트웨이는 best-effort 다).
    from PIL import Image  # type: ignore
except Exception:          # pragma: no cover - 환경에 따라 갈린다
    Image = None

logger = logging.getLogger(__name__)

DIRNAME = "mobile_jobs"
VIEW_FILE = "view.json"

# 블록 타입 4종(§F-5). 이 밖의 타입은 폰에 렌더러가 없어서 화면이 조용히 빈다.
BLOCK_TYPES = ("diff", "table", "log", "image")
# diff 분류 4종(§7.1). 색은 폰이 가진다.
KINDS = ("변경", "추가", "삭제", "불일치")
KIND_ALL = "전체"                      # 필터 없음을 뜻하는 칩 이름(프로토타입 v9)
LOG_LEVELS = ("info", "warn", "error")

# 블록이 자기 page 를 안 들고 있을 때 쓰는 기본 절단 크기.
# diff 는 카드 한 장에 들어가는 양(v9 실측 6), log 는 설정 기본값(§F-7 20·50·100).
DEFAULT_DIFF_PAGE = 6
DEFAULT_LOG_PAGE = 50
# 한 응답에 실을 수 있는 상한. 폰이 diff=999999 를 보내도 응답이 커지지 않게.
MAX_SLICE = 2000

# 축소본 가로 상한. CSS 뷰포트가 384 px 이니 2배면 폰 화면에서 원본과 구분되지 않고,
# tailnet 으로 나르는 바이트는 크게 준다(§F-5 '기본 축소본').
THUMB_MAX_W = 768
THUMB_MARK = ".thumb"

_pil_warned = False


# ─── 이름·경로 안전 ──────────────────────────────────────────────────────────
# 여기 이름들은 전부 **폰이 준 문자열**로 파일 경로를 만든다. 검사를 한 겹으로 두면
# 언젠가 그 한 겹이 뚫린다 — 문자 검사(아래)와 resolve 검사(image_path)를 둘 다 둔다.
_BAD_CHARS = set("/\\:*?\"<>|")


def _safe_name(name: str, what: str = "name") -> str:
    """파일/폴더 이름 한 조각으로 써도 되는지. 아니면 ValueError."""
    n = (name or "").strip()
    if not n or len(n) > 120:
        raise ValueError("bad %s" % what)
    if n.startswith("."):          # '..' 와 숨김 파일을 한 번에 막는다
        raise ValueError("bad %s" % what)
    if ".." in n:
        raise ValueError("bad %s" % what)
    if any(c in _BAD_CHARS for c in n) or any(ord(c) < 32 for c in n):
        raise ValueError("bad %s" % what)
    return n


def _slug_id(raw: str) -> str:
    """put() 이 받은 id 를 폴더 이름으로 쓸 수 있게 다듬는다.

    거절하지 않고 다듬는 이유: id 하나 때문에 작업 결과 전체를 잃는 것보다 낫다.
    대신 put() 이 **최종 id 를 돌려주므로** 호출자는 그걸 써야 한다.
    """
    s = "".join(c if (c.isalnum() or c in "._-") else "_" for c in (raw or "").strip())
    return s.strip("._-")[:64]


def _thumb_path(p: Path) -> Path:
    return p.with_name(p.stem + THUMB_MARK + p.suffix)


def _served(job_id: str, name: str) -> str:
    """폰이 그대로 GET 할 수 있는 상대 경로(§F-5: src 는 이 게이트웨이가 서빙한다)."""
    return "/v1/jobs/%s/img/%s" % (job_id, name)


def _truthy(v: Any) -> bool:
    return str(v).strip().lower() in ("1", "true", "yes", "on")


def _warn_no_pil():
    global _pil_warned
    if not _pil_warned:
        _pil_warned = True
        logger.warning("Pillow 가 없어 작업 결과 이미지의 축소본을 못 만든다 — "
                       "원본을 그대로 보낸다(폰이 느린 회선에서 오래 기다린다)")


def _now_iso() -> str:
    # 오프셋을 붙인다. 폰이 '22분 전'을 계산하려면 어느 시간대인지 알아야 한다.
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _epoch(iso: Any, fallback: float) -> float:
    """정렬용 초. 오프셋이 다른 ISO 문자열을 그냥 비교하면 순서가 틀린다."""
    try:
        dt = datetime.fromisoformat(str(iso))
    except Exception:
        return fallback
    if dt.tzinfo is None:
        dt = dt.astimezone()       # 시간대가 없으면 이 PC 시간으로 본다
    return dt.timestamp()


# ─── 뷰 모델 정규화(저장할 때 한 번) ─────────────────────────────────────────
def _norm_summary(raw: Any) -> List[Dict[str, Any]]:
    out = []
    for s in (raw or []):
        if not isinstance(s, dict):
            continue
        # ⚠ 프로토타입 v9 는 톤을 't' 라고 쓴다. 정본은 §7.1 의 'tone' 이다 —
        #    받아 주되 저장은 정본 이름 하나로 통일한다(폰이 둘 다 볼 이유가 없다).
        tone = s.get("tone", s.get("t", "")) or ""
        v = s.get("v")
        out.append({"k": str(s.get("k") or ""),
                    "v": "" if v is None else str(v),
                    "tone": str(tone)})
    return out


def _norm_diff(block: Dict[str, Any]) -> Dict[str, Any]:
    items = []
    dropped_color = False
    for it in (block.get("items") or []):
        if not isinstance(it, dict):
            raise ValueError("diff item must be an object")
        kind = str(it.get("kind") or "").strip()
        if kind not in KINDS:
            # 폰의 색 표는 이 넷뿐이다. 모르는 분류는 색바 없이 그려져 '무슨 변경인지'
            # 를 말하지 못한다 — 저장할 때 걸러야 나중에 화면에서 안 만난다.
            raise ValueError("unknown diff kind: %r (허용: %s)" % (kind, "/".join(KINDS)))
        # ⚠ v9 는 아이템에 색을 실어 두었다(k:'#a99fd6'). 서버가 색을 정하면 팔레트가
        #    바뀔 때 **이미 저장된 스냅샷까지** 고쳐야 한다. 색은 폰이 가진다(§7.1).
        if any(ck in it for ck in ("k", "color", "colour")):
            dropped_color = True
        items.append({"kind": kind,
                      "addr": str(it.get("addr") or ""),
                      "nm": str(it.get("nm") or ""),
                      "ty": str(it.get("ty") or ""),
                      "o": "" if it.get("o") is None else str(it.get("o")),
                      "n": "" if it.get("n") is None else str(it.get("n"))})
    if dropped_color:
        logger.info("diff 아이템의 색 정보를 버렸다 — 색 매핑은 폰이 가진다(§7.1)")
    page = int(block.get("page") or DEFAULT_DIFF_PAGE)
    return {"type": "diff", "title": str(block.get("title") or ""),
            "page": max(1, page), "items": items}


def _norm_table(block: Dict[str, Any]) -> Dict[str, Any]:
    cols = [str(c) for c in (block.get("cols") or [])]
    rows = []
    for r in (block.get("rows") or []):
        if not isinstance(r, (list, tuple)):
            raise ValueError("table row must be an array")
        # 셀이 배열이면 [값, 톤]. 톤 값은 폰이 '문제 셀'로만 쓰므로 그대로 흘린다(§7.1).
        rows.append(list(r))
    if len(rows) > 500:
        # 표는 자를 계약이 없다(§F-5 는 가로 스크롤만 말한다). 폰이 통째로 그린다 —
        # 이만큼 큰 표는 표가 아니라 파일로 줘야 한다.
        logger.warning("작업 결과 표가 %d행이다 — 폰은 이걸 통째로 그린다(자를 계약이 없다)",
                       len(rows))
    return {"type": "table", "title": str(block.get("title") or ""),
            "cols": cols, "rows": rows}


def _norm_log(block: Dict[str, Any]) -> Dict[str, Any]:
    lines = []
    for ln in (block.get("lines") or []):
        if isinstance(ln, str):
            lines.append(["info", ln])
            continue
        if not isinstance(ln, (list, tuple)) or len(ln) < 2:
            raise ValueError("log line must be [level, msg]")
        lv = str(ln[0]).strip().lower()
        if lv not in LOG_LEVELS:
            logger.warning("모르는 로그 레벨 %r → info 로 둔다(폰에 그 색이 없다)", ln[0])
            lv = "info"
        lines.append([lv, str(ln[1])])
    # ⚠ total 은 **PC 가 가진 전체 줄 수**다. 스냅샷이 그중 일부만 싣는 게 정상이라
    #    total > len(lines) 가 될 수 있다(§7.1 예시: total 184, lines 18).
    total = int(block.get("total") or 0)
    page = int(block.get("page") or DEFAULT_LOG_PAGE)
    return {"type": "log", "title": str(block.get("title") or ""),
            "page": max(1, page), "total": max(total, len(lines)), "lines": lines}


def _norm_image(block: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {"type": "image", "title": str(block.get("title") or ""),
                           "src": str(block.get("src") or "")}
    for k in ("w", "h"):
        try:
            out[k] = int(block.get(k) or 0)
        except Exception:
            out[k] = 0
    return out


_NORM = {"diff": _norm_diff, "table": _norm_table, "log": _norm_log, "image": _norm_image}


# ─── 자르기(응답할 때마다) ───────────────────────────────────────────────────
def slice_view(view: Dict[str, Any], *, diff: Optional[int] = None,
               log: Optional[int] = None, kind: str = "", hires: bool = False,
               resolve_image: Optional[Callable[[str], Tuple[str, bool]]] = None
               ) -> Dict[str, Any]:
    """정본 뷰 모델에서 요청한 만큼만 잘라 낸 사본.

    순수 함수다(파일을 안 만진다) — 게이트웨이 없이 검증할 수 있어야 자르는 규칙을
    믿을 수 있다. 이미지 경로만 바깥에서 풀어 준다(resolve_image).
    """
    kind = (kind or "").strip()
    if kind and kind != KIND_ALL and kind not in KINDS:
        # 오타를 빈 목록으로 답하면 "그 분류가 없다"는 거짓말이 된다(§1.2 상태 정직성).
        raise ValueError("unknown kind: %r (허용: %s)" % (kind, "/".join((KIND_ALL,) + KINDS)))

    out: Dict[str, Any] = {k: view.get(k) for k in ("id", "title", "src", "createdAt")}
    out["summary"] = list(view.get("summary") or [])
    blocks = []
    for b in (view.get("blocks") or []):
        if not isinstance(b, dict):
            continue
        t = b.get("type")
        if t == "diff":
            blocks.append(_slice_diff(b, diff, kind))
        elif t == "log":
            blocks.append(_slice_log(b, log))
        elif t == "image":
            blocks.append(_slice_image(b, hires, resolve_image))
        elif t == "table":
            blocks.append(dict(b))
        else:
            # 저장할 때 걸렀는데도 있다면 누가 파일을 손으로 고쳤다는 뜻이다.
            # 폰에는 이 타입의 렌더러가 없어 화면이 조용히 빈다 — 여기서 소리를 낸다.
            logger.warning("모르는 블록 타입 %r 을 응답에서 뺀다(폰에 렌더러가 없다)", t)
    out["blocks"] = blocks
    return out


def _cut(n: Optional[int], page: int) -> int:
    """몇 개를 실을지. 안 물어보면 PC 가 정한 page 만큼."""
    if n is None or n <= 0:
        return page
    return min(int(n), MAX_SLICE)


def _slice_diff(b: Dict[str, Any], n: Optional[int], kind: str) -> Dict[str, Any]:
    items = list(b.get("items") or [])
    page = max(1, int(b.get("page") or DEFAULT_DIFF_PAGE))

    # ⚠ 분류별 개수는 **거르기 전 전체 기준**이다. 필터 칩이 자기 개수를 보여줘야 하는데
    #    걸러진 뒤 세면 고른 칩만 자기 숫자를 갖고 나머지는 전부 0 이 된다.
    counts = {KIND_ALL: len(items)}
    for k in KINDS:
        counts[k] = sum(1 for it in items if it.get("kind") == k)

    sel = items if (not kind or kind == KIND_ALL) else [i for i in items if i.get("kind") == kind]
    shown = sel[:_cut(n, page)]
    return {"type": "diff", "title": b.get("title") or "",
            "page": page, "items": shown, "shown": len(shown),
            # total 은 **거른 뒤** 개수다(카드 머리의 'N / M' 은 지금 목록을 말해야 한다).
            # 필터 칩이 쓰는 전체 개수는 counts 에 따로 있다.
            "total": len(sel), "more": len(sel) > len(shown),
            "filter": kind or KIND_ALL, "counts": counts}


def _slice_log(b: Dict[str, Any], n: Optional[int]) -> Dict[str, Any]:
    lines = list(b.get("lines") or [])
    page = max(1, int(b.get("page") or DEFAULT_LOG_PAGE))
    total = max(int(b.get("total") or 0), len(lines))
    shown = lines[:_cut(n, page)]
    return {"type": "log", "title": b.get("title") or "",
            "page": page, "lines": shown, "shown": len(shown),
            # total = PC 가 가진 전체(184), have = 이 스냅샷이 들고 있는 것(18).
            # ⚠ more 를 total 기준으로 계산하면 스냅샷을 다 보내고도 영원히 True 라
            #    '더 불러오기'가 안 죽고, 눌러도 아무 일이 없는 버튼이 된다.
            "total": total, "have": len(lines), "more": len(lines) > len(shown)}


def _slice_image(b: Dict[str, Any], hires: bool,
                 resolve: Optional[Callable[[str], Tuple[str, bool]]]) -> Dict[str, Any]:
    out = dict(b)
    src = str(b.get("src") or "")
    got_hi = True
    if resolve is not None and src:
        try:
            src, got_hi = resolve(src)
        except Exception as e:
            logger.warning("이미지 경로 해석 실패(%s): %s — 원본 경로로 둔다", src, e)
    out["src"] = src
    # 폰이 '축소본 · 원본은 설정에서'와 '원본'을 정직하게 적을 수 있게. 축소본을 달라고
    # 했는데 못 만들어서 원본을 보냈으면 여기가 True 다(거짓말하지 않는다).
    out["hires"] = True if hires else bool(got_hi)
    return out


# ─── 저장소 ──────────────────────────────────────────────────────────────────
class JobStore:
    """<state_dir>/mobile_jobs/<job_id>/view.json + 같은 폴더의 이미지."""

    def __init__(self, state_dir: Callable[[], Path]):
        # 호출 가능한 것을 받는다 — MIVIS_STATE_DIR 이 바뀌어도 따라가고, 테스트가
        # 실데이터를 안 건드리게 임시 폴더를 꽂을 수 있다.
        self._state_dir = state_dir
        self._lock = threading.Lock()      # put() 끼리만. 읽기는 파일 한 장이라 락이 없다.

    # ── 경로 ──
    def root(self, create: bool = False) -> Path:
        d = Path(self._state_dir()) / DIRNAME
        if create:
            d.mkdir(parents=True, exist_ok=True)
        return d

    def job_dir(self, job_id: str, create: bool = False) -> Path:
        # ⚠ create=False 일 때 mkdir 하지 않는다. 없는 id 를 물어볼 때마다 빈 폴더가
        #    생기면 목록이 유령으로 채워진다.
        d = self.root(create) / _safe_name(job_id, "job id")
        if create:
            d.mkdir(parents=True, exist_ok=True)
        return d

    def image_path(self, job_id: str, name: str) -> Optional[Path]:
        """job 폴더 안의 이미지 한 장. 이름이 수상하면 ValueError, 없으면 None.

        ⚠ 문자 검사만으로 끝내지 않는다 — 심볼릭 링크가 폴더 밖을 가리키면 이름은
           멀쩡하다. resolve 한 뒤 부모가 정말 그 job 폴더인지 다시 본다.
        """
        d = self.job_dir(job_id)
        p = d / _safe_name(name, "image name")
        try:
            if p.resolve(strict=False).parent != d.resolve(strict=False):
                raise ValueError("bad image name")
        except ValueError:
            raise
        except Exception:
            raise ValueError("bad image name")
        return p if p.is_file() else None

    def thumbnail(self, job_id: str, name: str) -> Tuple[Optional[Path], bool]:
        """축소본을 준다. **없으면 원본을 주고 두 번째 값으로 그 사실을 말한다.**

        반환: (경로|None, 이게_축소본인가)
        """
        p = self.image_path(job_id, name)
        if p is None:
            return None, False
        t = _thumb_path(p)
        if t.is_file():
            return t, True
        return p, False

    # ── 쓰기 ──
    def put(self, view: Dict[str, Any]) -> str:
        """뷰 모델 한 장을 저장하고 **최종 id** 를 돌려준다.

        id 는 다듬어질 수 있으니 돌려받은 값을 이벤트의 job:<id> 에 써야 한다.
        구조가 틀리면(모르는 블록 타입·모르는 diff 분류) ValueError 를 던진다 —
        폰에서 빈 화면으로 만나는 것보다 만드는 자리에서 죽는 편이 낫다.
        """
        if not isinstance(view, dict):
            raise ValueError("view model must be an object")
        title = str(view.get("title") or "").strip()
        if not title:
            # 제목 없는 줄은 목록에서 누를 수는 있어도 무엇인지 알 수 없다.
            raise ValueError("view model needs a title")

        raw_id = str(view.get("id") or "")
        job_id = _slug_id(raw_id)
        if not job_id:
            job_id = "job_%s_%s" % (datetime.now().strftime("%m%d"), uuid.uuid4().hex[:6])
        if raw_id and job_id != raw_id:
            logger.info("작업 id 를 폴더 이름으로 다듬었다: %r → %r (이 값을 써야 한다)",
                        raw_id, job_id)

        with self._lock:
            d = self.job_dir(job_id, create=True)
            out: Dict[str, Any] = {
                "id": job_id,
                "title": title,
                "src": str(view.get("src") or ""),
                "createdAt": str(view.get("createdAt") or "") or _now_iso(),
                "summary": _norm_summary(view.get("summary")),
                "blocks": [],
            }
            images = 0
            for b in (view.get("blocks") or []):
                if not isinstance(b, dict):
                    raise ValueError("block must be an object")
                t = str(b.get("type") or "")
                if t not in BLOCK_TYPES:
                    raise ValueError("unknown block type: %r (허용: %s)"
                                     % (t, "/".join(BLOCK_TYPES)))
                nb = _NORM[t](b)
                if t == "image":
                    self._ingest_image(job_id, d, nb)
                    images += 1
                out["blocks"].append(nb)

            self._write(d / VIEW_FILE, out)

        logger.info("작업 결과 저장: %s (블록 %d개, 이미지 %d장) — %s",
                    job_id, len(out["blocks"]), images, title)
        return job_id

    def _write(self, path: Path, data: Dict[str, Any]):
        """임시 파일에 쓰고 바꿔치기한다.

        ⚠ 그냥 열어서 쓰면, 쓰는 도중에 목록 요청이 들어왔을 때 반쯤 쓰인 JSON 을
           읽고 그 job 을 '깨진 것'으로 건너뛴다. 쓰다 죽으면 아예 잃는다.
        """
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(str(tmp), str(path))

    def _ingest_image(self, job_id: str, d: Path, block: Dict[str, Any]):
        """이미지 파일을 job 폴더로 들이고 src 를 서빙 경로로 바꾼다."""
        raw = str(block.get("src") or "")
        name = ""
        if raw.startswith("/v1/jobs/"):
            name = raw.rsplit("/", 1)[-1]           # 이미 서빙 경로(파일은 폴더에 있어야 한다)
            if not (d / name).is_file():
                name = ""
        elif raw:
            src_path = Path(raw)
            cand = d / src_path.name
            if src_path.is_file():
                # ⚠ 바깥 파일을 먼저 본다. 같은 이름이 폴더에 이미 있다고 그걸 쓰면,
                #    같은 job 을 다시 저장할 때 **새 그림이 조용히 무시된다**.
                if src_path.resolve() == cand.resolve():
                    name = cand.name                # 이미 스냅샷 안의 파일이다
                else:
                    name = self._copy_in(d, src_path)
            elif cand.is_file():
                name = cand.name                    # 이름만 준 경우(파일은 이미 폴더에)

        if not name:
            # 조용히 넘어가면 폰에 깨진 이미지 상자가 뜬다. 없다고 말해 준다.
            logger.warning("작업 %s 의 이미지를 못 찾았다: %r — 없다고 표시한다", job_id, raw)
            block["src"] = ""
            block["missing"] = True
            return

        p = d / name
        if not block.get("w") or not block.get("h"):
            _fill_image_meta(p, block)
        _make_thumb(p)
        block["src"] = _served(job_id, name)

    def _copy_in(self, d: Path, src: Path) -> str:
        """원본을 job 폴더로 복사한다.

        왜 복사하는가: 스냅샷은 '그 시점'이다. 원본 자리를 가리키기만 하면 파이프라인이
        다음 회차에 같은 이름으로 덮어쓸 때 지난 결과의 그림이 소리 없이 바뀐다.
        """
        name = _slug_id(src.name) or ("img_%s%s" % (uuid.uuid4().hex[:6], src.suffix))
        target = d / name
        i = 2
        while target.exists() and target.stat().st_size != src.stat().st_size:
            target = d / ("%s_%d%s" % (Path(name).stem, i, Path(name).suffix))
            i += 1
        try:
            shutil.copy2(str(src), str(target))
        except Exception as e:
            logger.error("작업 결과 이미지 복사 실패(%s → %s): %s", src, target, e)
            return ""
        return target.name

    # ── 읽기 ──
    def get(self, job_id: str) -> Optional[Dict[str, Any]]:
        """정본 뷰 모델(안 잘린 것). 없거나 깨졌으면 None."""
        f = self.job_dir(job_id) / VIEW_FILE
        if not f.is_file():
            return None
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except Exception as e:
            logger.warning("작업 뷰 모델을 못 읽는다(%s): %s", job_id, e)
            return None
        return data if isinstance(data, dict) else None

    def list(self) -> List[Dict[str, Any]]:
        """목록용 최소 항목만, 최신 우선.

        ⚠ 한 job 의 JSON 이 깨졌다고 목록 전체가 죽으면 화면에서 고칠 방법이 없어진다.
           그 줄만 건너뛰고 로그로 남긴다.
        """
        root = self.root()
        if not root.is_dir():
            return []
        rows = []
        for d in sorted(root.iterdir()):
            if not d.is_dir():
                continue
            f = d / VIEW_FILE
            if not f.is_file():
                continue
            try:
                v = json.loads(f.read_text(encoding="utf-8"))
                if not isinstance(v, dict):
                    raise ValueError("not an object")
            except Exception as e:
                logger.warning("작업 뷰 모델이 깨져 목록에서 건너뛴다(%s): %s", d.name, e)
                continue
            try:
                mtime = f.stat().st_mtime
            except Exception:
                mtime = 0.0
            rows.append((_epoch(v.get("createdAt"), mtime), mtime, {
                "id": str(v.get("id") or d.name),
                "title": str(v.get("title") or ""),
                "src": str(v.get("src") or ""),
                "createdAt": str(v.get("createdAt") or ""),
            }))
        rows.sort(key=lambda r: (r[0], r[1]), reverse=True)
        return [r[2] for r in rows]

    def view(self, job_id: str, *, diff: Optional[int] = None, log: Optional[int] = None,
             kind: str = "", hires: bool = False) -> Optional[Dict[str, Any]]:
        """폰에 보낼 만큼만 자른 뷰 모델. 없으면 None."""
        v = self.get(job_id)
        if v is None:
            return None
        return slice_view(v, diff=diff, log=log, kind=kind, hires=hires,
                          resolve_image=self._image_resolver(job_id, hires))

    def _image_resolver(self, job_id: str, hires: bool) -> Callable[[str], Tuple[str, bool]]:
        def resolve(src: str) -> Tuple[str, bool]:
            if hires or not src.startswith("/v1/jobs/"):
                return src, True
            name = src.rsplit("/", 1)[-1]
            p, is_thumb = self.thumbnail(job_id, name)
            if p is None or not is_thumb:
                return src, True          # 축소본이 없다 → 원본이고, 원본이라고 말한다
            return _served(job_id, p.name), False
        return resolve


def _fill_image_meta(path: Path, block: Dict[str, Any]):
    """폰이 자리를 미리 잡으려면 w/h 가 필요하다(없으면 로드되는 순간 화면이 튄다)."""
    if Image is None:
        _warn_no_pil()
        return
    try:
        with Image.open(str(path)) as im:
            block["w"], block["h"] = int(im.width), int(im.height)
    except Exception as e:
        logger.warning("이미지 크기를 못 읽었다(%s): %s — 폰 화면이 로드 때 튄다", path.name, e)


def _make_thumb(path: Path) -> Optional[Path]:
    """원본 옆에 축소본을 만든다. 못 만들면 None — 죽지 않는다."""
    if Image is None:
        _warn_no_pil()
        return None
    if THUMB_MARK in path.name:
        return None                        # 축소본의 축소본을 만들지 않는다
    try:
        with Image.open(str(path)) as im:
            if im.width <= THUMB_MAX_W:
                return None                # 이미 작다 — 만들면 같은 그림이 두 벌 남는다
            th = im.copy()
            th.thumbnail((THUMB_MAX_W, THUMB_MAX_W * 8))
            dst = _thumb_path(path)
            th.save(str(dst))
            return dst
    except Exception as e:
        logger.warning("축소본 생성 실패(%s): %s — 원본을 그대로 보낸다", path.name, e)
        return None


# ─── 라우트 ──────────────────────────────────────────────────────────────────
def register(api, deps):
    """작업 결과 라우트를 붙이고 store 를 돌려준다."""
    store = JobStore(deps.state_dir)
    try:
        # 활동 피드가 job:<id> 액션을 확인하거나 제목을 붙일 수 있게 넣어 둔다.
        deps.registry["jobs"] = store
    except Exception:
        pass

    @api.get("/v1/jobs")
    async def jobs_index(request: Request):
        deps.auth(request)
        return {"ok": True, "jobs": store.list()}

    @api.get("/v1/jobs/{job_id}")
    async def job_view(job_id: str, request: Request,
                       diff: int = 0, log: int = 0, kind: str = "", hires: str = "0"):
        """뷰 모델 — 요청한 만큼만 잘라서.

        hires 기본값이 0(축소본)인 이유: §F-5 는 '기본 축소본, 설정에서 원본'이다.
        파라미터를 빼먹은 클라이언트에게 매번 원본을 보내면 그 기본값이 뒤집힌다.
        """
        deps.auth(request)
        try:
            v = store.view(job_id, diff=diff or None, log=log or None,
                           kind=kind, hires=_truthy(hires))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        if v is None:
            raise HTTPException(status_code=404, detail="no such job")
        return {"ok": True, **v}

    @api.get("/v1/jobs/{job_id}/img/{name}")
    async def job_image(job_id: str, name: str, request: Request):
        """이미지 한 장. 축소본도 이 경로로 나간다(이름이 다를 뿐 같은 폴더의 파일이다)."""
        deps.auth(request)
        try:
            p = store.image_path(job_id, name)
        except ValueError as e:
            # 경로 탈출 시도와 '없는 파일'을 같은 답으로 뭉개지 않는다 — 400 은 요청이
            # 잘못된 것이고 404 는 요청은 옳은데 없는 것이다.
            raise HTTPException(status_code=400, detail=str(e))
        if p is None:
            raise HTTPException(status_code=404, detail="no such image")
        return FileResponse(str(p))

    return store
