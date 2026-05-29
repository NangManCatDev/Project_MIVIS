"""단원별 지식 프롬프트 파일 로더 + 주입 컨텍스트 빌더.

- knowledge/_manifest.json: unit_id → 이름/라우팅 키워드
- knowledge/unit_<id>.md: SUMMARY(요약) / DETAIL(상세) 2층 구조

주입 정책(확정): 현재 단원은 DETAIL 통째, 이전 단원(id < target)은 SUMMARY만.
단, 라우터가 교차 참조로 지목한 need_prev 단원은 예외적으로 DETAIL로 승격.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

_KNOWLEDGE_DIR = Path(__file__).resolve().parent.parent / "knowledge"
_UNIT_RE = re.compile(r"(\d+)\s*단원")


class _Unit:
    __slots__ = ("unit_id", "name", "keywords", "summary", "detail")

    def __init__(self, unit_id: int, name: str, keywords: List[str]):
        self.unit_id = unit_id
        self.name = name
        self.keywords = keywords
        self.summary = ""
        self.detail = ""


def _split_sections(md: str) -> Tuple[str, str]:
    """unit_<id>.md 본문에서 (SUMMARY, DETAIL) 추출."""
    summary, detail = "", ""
    # '## SUMMARY' ... '## DETAIL' ... 끝
    m_sum = re.search(r"^##\s*SUMMARY\s*$", md, re.MULTILINE)
    m_det = re.search(r"^##\s*DETAIL\s*$", md, re.MULTILINE)
    if m_sum:
        end = m_det.start() if m_det else len(md)
        summary = md[m_sum.end():end].strip()
    if m_det:
        detail = md[m_det.end():].strip()
    if not summary and not detail:
        # 섹션 헤더가 없으면 전체를 detail 로 간주(요약은 detail 앞부분으로 대체)
        detail = md.strip()
    return summary, detail


class KnowledgeStore:
    """단원 지식 파일을 메모리에 로드하고 주입 컨텍스트를 만든다."""

    def __init__(self, knowledge_dir: Optional[Path] = None):
        self.dir = Path(knowledge_dir) if knowledge_dir else _KNOWLEDGE_DIR
        self.units: Dict[int, _Unit] = {}
        self._load()

    def _load(self) -> None:
        manifest_path = self.dir / "_manifest.json"
        with open(manifest_path, "r", encoding="utf-8") as f:
            manifest = json.load(f)
        for entry in manifest["units"]:
            uid = int(entry["unit_id"])
            unit = _Unit(uid, entry["name"], entry.get("keywords", []))
            md_path = self.dir / f"unit_{uid}.md"
            if md_path.exists():
                md = md_path.read_text(encoding="utf-8")
                unit.summary, unit.detail = _split_sections(md)
            else:
                logger.warning("단원 지식 파일 없음: %s", md_path)
            self.units[uid] = unit
        logger.info("KnowledgeStore 로드: %d개 단원", len(self.units))

    # ── 라우팅(결정론적 선판정) ──────────────────────────────────
    def detect_unit(self, text: str) -> Optional[int]:
        """텍스트에서 단원 결정론적 감지. 'N단원' 우선, 그 다음 키워드 매칭.

        - 1글자 키워드(원·금·왜 등 왕조명)는 '원인'·'지금' 같은 흔한 말에 오매칭하므로 제외.
        - **정확히 한 단원**의 키워드만 잡힐 때만 확정 반환한다. 여러 단원이 동시에
          잡히면(예: "고려는 통일신라와 어떻게 달라?") 비교/연계일 가능성이 크므로 None 을
          반환해, 상위 LLM 라우터가 주 단원과 need_prev(이전 단원 참조)를 정하게 한다.
        """
        if not text:
            return None
        m = _UNIT_RE.search(text)
        if m:
            uid = int(m.group(1))
            if uid in self.units:
                return uid
        low = text.lower()
        matches: Dict[int, List[str]] = {}
        for uid in sorted(self.units):
            kws = [kw for kw in self.units[uid].keywords if len(kw) >= 2 and kw.lower() in low]
            if kws:
                matches[uid] = kws
        if not matches:
            return None
        if len(matches) == 1:
            return next(iter(matches))

        # 여러 단원이 잡힘. 가장 긴 매칭 키워드(anchor)를 가진 단원을 후보로 본다.
        longest = {uid: max(len(k) for k in kws) for uid, kws in matches.items()}
        lmax = max(longest.values())
        top = [uid for uid, n in longest.items() if n == lmax]
        if len(top) > 1:
            return None  # 서로 다른 단원이 같은 길이로 경합 → 비교/모호 → LLM 라우터로
        winner = top[0]
        anchor = max(matches[winner], key=len).lower()
        # 다른 단원의 매칭이 모두 anchor의 부분문자열이면(예: '조선'⊂'조선어학회') 오매칭으로 보고 무시.
        for uid, kws in matches.items():
            if uid == winner:
                continue
            if any(kw.lower() not in anchor for kw in kws):
                return None  # anchor에 포섭되지 않는 별개 주제 → 모호 → LLM 라우터
        return winner

    def unit_name(self, unit_id: Optional[int]) -> str:
        u = self.units.get(unit_id) if unit_id else None
        return u.name if u else ""

    def unit_list_text(self) -> str:
        return "\n".join(f"{uid}단원: {self.units[uid].name}" for uid in sorted(self.units))

    def summaries_text(self, detail_chars: int = 600) -> str:
        """전체 단원 요약을 합친 컨텍스트(오버뷰/전체 개념·연결 분석용)."""
        blocks: List[str] = []
        for uid in sorted(self.units):
            u = self.units[uid]
            body = u.summary or (u.detail[:detail_chars] if u.detail else "")
            if body:
                blocks.append(f"## {uid}단원 {u.name}\n{body}")
        return "\n\n".join(blocks)

    # ── 주입 컨텍스트 빌드 ───────────────────────────────────────
    def build_context(self, target_unit: Optional[int],
                      need_prev: Optional[List[int]] = None) -> str:
        """현재 단원 DETAIL + 이전 단원 SUMMARY(need_prev는 DETAIL) 를 합친 문자열."""
        if not target_unit or target_unit not in self.units:
            return ""
        need_prev = set(need_prev or [])
        blocks: List[str] = []
        for uid in sorted(self.units):
            if uid > target_unit:
                break
            u = self.units[uid]
            if uid == target_unit:
                body = u.detail or u.summary
                blocks.append(f"## {uid}단원 {u.name} (상세)\n{body}")
            elif uid in need_prev:
                body = u.detail or u.summary
                blocks.append(f"## {uid}단원 {u.name} (상세·참조)\n{body}")
            else:
                if u.summary:
                    blocks.append(f"## {uid}단원 {u.name} (요약)\n{u.summary}")
        return "\n\n".join(blocks)
