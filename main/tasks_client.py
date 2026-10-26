"""Google Tasks — 내 할 일 (설계서 §3.9 FR-TSK-01~04)

Calendar 가 아니라 **Tasks** 다. 설계서가 굳이 "(Calendar 아님)" 이라고 못 박은 이유는
일정과 할 일이 다른 것이기 때문이다 — 일정은 시각에 묶이고, 할 일은 완료 여부에 묶인다.

동기화 방향
-----------
읽기: 기본 목록의 미완료 + 최근 완료 항목.
쓰기: **완료 토글만** (FR-TSK-03 "완료 시 구글 반영"). 제목 편집·삭제는 구글 앱에서 하는 게
      맞다 — 여기서 다 하려 들면 충돌 처리가 필요해지고 그건 이 패널의 목적이 아니다.

캐싱
----
CalendarService·WeatherClient 와 같은 방식. 5분 캐시 + 쓰기 직후 무효화.
데스크톱은 푸시를 못 받으므로 폴링이다(§5.4).
"""
from __future__ import annotations

import logging
import re
import threading
import time
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

CACHE_SEC = 5 * 60
MAX_ITEMS = 100          # 서버에서 받아 오는 양(걸러내기 전)

# 완료 항목을 얼마나 거슬러 올라가 가져올 것인가(서버 조회 상한).
#
# ⚠ Google 의 `completed` 는 '언제 만든 일인가' 가 아니라 **'언제 체크했는가'** 다.
#   1년 묵은 할 일도 오늘 한꺼번에 정리하면 전부 '오늘 완료' 가 된다(실측: 6건이 9초 간격).
#   그래서 **기간 필터만으로는 목록이 깨끗해지지 않는다** — 화면에서 접을 수 있어야 한다.
#   여기서는 넉넉히 가져오고(되돌리기 대상이 사라지지 않게), 접기는 패널이 담당한다.
COMPLETED_WINDOW_H = 24 * 7


class TasksClient:
    """기본 할 일 목록 조회 + 완료 토글."""

    def __init__(self, auth):
        self._auth = auth                 # GoogleAuth
        self._lock = threading.Lock()
        # googleapiclient(httplib2) 서비스는 스레드 안전하지 않다 — WS 호출마다 스레드가 생겨(panels·빅픽처가
        # 동시에 tasks_list, set_done 과 list 가 겹침) 가끔 SSL 오류로 실패했다. API 호출은 이 잠금으로 하나씩.
        self._api_lock = threading.RLock()
        self._svc = None
        self._svc_creds = None            # _svc 를 만든 자격증명 객체 — 바뀌면 다시 만든다
        self._list_id: Optional[str] = None
        self._cache: Optional[Dict[str, Any]] = None
        self._cache_at = 0.0
        self._last_reason = ""

    # ── 서비스 ──────────────────────────────────────────────────────────────

    def _service(self):
        creds = self._auth.credentials(interactive=False)
        if not creds:
            self._svc, self._svc_creds, self._list_id = None, None, None
            return None
        # 처음 받은 자격증명에 묶어 한 번만 만들던 동안, 토큰이 만료·취소돼 '연결'을 다시 눌러 새 자격증명을
        # 받아도 옛 서비스로 invalid_grant 만 반복했다(앱을 껐다 켜야 풀림). 객체가 바뀌면 다시 만든다.
        if self._svc is not None and self._svc_creds is creds:
            return self._svc
        try:
            from googleapiclient.discovery import build
            # cache_discovery=False — 디스크 캐시가 없으면 oauth2client 경고가 시끄럽다.
            self._svc = build("tasks", "v1", credentials=creds, cache_discovery=False)
            self._svc_creds, self._list_id = creds, None
            return self._svc
        except Exception as e:
            logger.error("Tasks 서비스 생성 실패: %s", e)
            return None

    def _default_list(self, svc) -> Optional[str]:
        if self._list_id:
            return self._list_id
        try:
            res = svc.tasklists().list(maxResults=10).execute()
            items = res.get("items") or []
            if not items:
                self._last_reason = "할 일 목록이 없습니다"
                return None
            self._list_id = items[0]["id"]        # 구글이 첫 번째로 주는 것이 기본 목록
            return self._list_id
        except Exception as e:
            self._last_reason = explain_api_error(e)
            logger.error("할 일 목록 조회 실패: %s", e)
            return None

    # ── 조회 ────────────────────────────────────────────────────────────────

    def list(self, force: bool = False) -> Dict[str, Any]:
        with self._lock:
            fresh = (self._cache is not None and not force
                     and (time.time() - self._cache_at) < CACHE_SEC)
            if fresh:
                return dict(self._cache, cached=True)

        with self._api_lock:
            return self._list_fetch()

    def _list_fetch(self) -> Dict[str, Any]:
        svc = self._service()
        if not svc:
            return {"ok": True, "connected": False, "items": [],
                    "reason": "Google 계정이 연결되지 않았습니다"}

        lid = self._default_list(svc)
        if not lid:
            # **왜** 못 가져왔는지 그대로 올린다. '할 일이 없습니다' 로 뭉개면
            # 실제로는 API 가 꺼져 있는데 사용자는 목록이 빈 줄 안다(P-2).
            return {"ok": False, "connected": True, "items": [], "list_id": None,
                    "reason": getattr(self, "_last_reason", "할 일 목록을 가져오지 못했습니다")}

        try:
            res = svc.tasks().list(
                tasklist=lid, maxResults=MAX_ITEMS,
                showCompleted=True, showHidden=False).execute()
            all_items = [self._brief(t) for t in (res.get("items") or [])]

            # 미완료는 전부, 완료는 최근 것만. (completedMin 쿼리 파라미터를 쓰면
            #  완료일이 없는 미완료 항목까지 함께 사라져서 클라이언트에서 거른다.)
            #  '오래돼서 아예 안 가져온 것' 과 '가져왔지만 접은 것' 은 다르다 — 후자는 화면 몫.
            cutoff = time.time() - COMPLETED_WINDOW_H * 3600
            items, hidden_done = [], 0
            for t in all_items:
                if not t["done"]:
                    items.append(t)
                elif (t.get("completed_at") or 0) >= cutoff:
                    items.append(t)
                else:
                    hidden_done += 1

            # 미완료 먼저, 그 안에서는 마감 빠른 순 → 마감 없는 것 뒤
            items.sort(key=lambda t: (t["done"], t["due"] or "9999"))
            out = {"ok": True, "connected": True, "items": items,
                   "hidden_done": hidden_done, "window_h": COMPLETED_WINDOW_H,
                   "list_id": lid, "synced_at": time.time(), "cached": False}
            with self._lock:
                self._cache, self._cache_at = out, time.time()
            return out
        except Exception as e:
            logger.error("할 일 조회 실패: %s", e)
            return {"ok": False, "connected": True, "items": [],
                    "reason": explain_api_error(e)}

    @staticmethod
    def _brief(t: dict) -> dict:
        done_at = 0.0
        if t.get("completed"):
            try:
                from datetime import datetime
                done_at = datetime.fromisoformat(
                    str(t["completed"]).replace("Z", "+00:00")).timestamp()
            except Exception:
                done_at = 0.0
        return {
            "id": t.get("id"),
            "title": (t.get("title") or "").strip() or "(제목 없음)",
            "done": t.get("status") == "completed",
            "completed_at": done_at,             # 오래된 완료 항목을 거르는 기준
            "due": t.get("due"),                 # RFC3339, 날짜만 의미 있음
            "notes": (t.get("notes") or "")[:120],
        }

    # ── 쓰기 (FR-TSK-03) ────────────────────────────────────────────────────

    def set_done(self, task_id: str, done: bool) -> Dict[str, Any]:
        with self._api_lock:
            return self._set_done_locked(task_id, done)

    def _set_done_locked(self, task_id: str, done: bool) -> Dict[str, Any]:
        svc = self._service()
        if not svc:
            return {"ok": False, "reason": "Google 계정이 연결되지 않았습니다"}
        lid = self._default_list(svc)
        if not lid or not task_id:
            return {"ok": False, "reason": "대상을 찾지 못했습니다"}
        try:
            body = {"status": "completed"} if done else {"status": "needsAction", "completed": None}
            svc.tasks().patch(tasklist=lid, task=task_id, body=body).execute()
            with self._lock:
                self._cache = None            # 다음 조회는 서버에서 (낙관적 갱신을 믿지 않는다)
            return {"ok": True}
        except Exception as e:
            logger.error("할 일 완료 처리 실패: %s", e)
            return {"ok": False, "reason": "구글에 반영하지 못했습니다"}

    def add(self, title: str, due: Optional[str] = None) -> Dict[str, Any]:
        with self._api_lock:
            return self._add_locked(title, due)

    def _add_locked(self, title: str, due: Optional[str] = None) -> Dict[str, Any]:
        svc = self._service()
        if not svc:
            return {"ok": False, "reason": "Google 계정이 연결되지 않았습니다"}
        lid = self._default_list(svc)
        title = (title or "").strip()
        if not lid or not title:
            return {"ok": False, "reason": "제목이 비었습니다"}
        try:
            body: Dict[str, Any] = {"title": title[:200]}
            if due:
                body["due"] = due
            svc.tasks().insert(tasklist=lid, body=body).execute()
            with self._lock:
                self._cache = None
            return {"ok": True}
        except Exception as e:
            logger.error("할 일 추가 실패: %s", e)
            return {"ok": False, "reason": "구글에 추가하지 못했습니다"}


def explain_api_error(e, api_label: str = "Google Tasks API",
                      scope_hint: str = "tasks",
                      fallback: str = "할 일을 가져오지 못했습니다") -> str:
    """구글 API 오류를 **다음에 할 일**로 바꾼다. 캘린더도 같이 쓴다.

    가장 흔한 것이 'API 를 프로젝트에서 켜지 않음' 인데, 그대로 두면 화면에는 그냥
    목록이 비어 보인다 — 사용자는 일정/할 일이 없는 줄 안다. 사유와 해결 위치를 그대로 준다.
    (실제로 캘린더가 이 상태였다: 403 accessNotConfigured 인데 화면·LLM 모두
     "일정이 없습니다" 라고 답하고 있었다.)
    """
    msg = str(e)
    if "accessNotConfigured" in msg or "has not been used in project" in msg:
        proj = ""
        m = re.search(r"project[ =](\d+)", msg)
        if m:
            proj = m.group(1)
        return (api_label + " 가 이 프로젝트에서 꺼져 있습니다"
                + (" (project " + proj + ")" if proj else "")
                + " — 콘솔에서 '" + api_label + "' 를 사용 설정한 뒤 새로고침하세요")
    if "insufficient" in msg.lower() or "insufficientPermissions" in msg:
        return "권한이 부족합니다 — 다시 연결해 " + scope_hint + " 권한에 동의해 주세요"
    if "invalid_grant" in msg or "Token has been expired" in msg:
        return "로그인이 만료되었습니다 — 다시 연결해 주세요"
    if "quota" in msg.lower():
        return "구글 API 할당량을 초과했습니다 — 잠시 후 다시 시도하세요"
    return fallback
