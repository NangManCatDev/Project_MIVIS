"""기출 시드뱅크 — 옵션/플러그블. 진단 문항 생성의 few-shot 예시로 쓰인다.

파일: knowledge/seeds/unit_<id>.json
  { "unit_id": 3, "license_ok": false,
    "seeds": [ {"seed_id","type","question","options","answer","explanation","source"} ] }

라이선스 게이트: license_ok 가 true 가 아니면 그 단원 시드는 절대 사용하지 않는다(기출 미열람).
시드가 없으면 generate_diagnostic 이 단원 지식만으로 생성하도록 빈 리스트를 반환한다(우아한 degrade).
"""

from __future__ import annotations

import json
import logging
import random
from pathlib import Path
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

_SEEDS_DIR = Path(__file__).resolve().parent.parent / "knowledge" / "seeds"


class SeedBank:
    def __init__(self, seeds_dir: Optional[Path] = None):
        self.dir = Path(seeds_dir) if seeds_dir else _SEEDS_DIR
        self._cache: Dict[int, List[dict]] = {}

    def _load_unit(self, unit_id: int) -> List[dict]:
        if unit_id in self._cache:
            return self._cache[unit_id]
        seeds: List[dict] = []
        path = self.dir / f"unit_{unit_id}.json"
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if data.get("license_ok") is True:
                    seeds = list(data.get("seeds") or [])
                else:
                    logger.info("시드 무시(license_ok 아님): unit_%s", unit_id)
            except (json.JSONDecodeError, OSError) as e:
                logger.warning("시드 로드 실패 unit_%s: %s", unit_id, e)
        self._cache[unit_id] = seeds
        return seeds

    def available(self, unit_id: int) -> bool:
        return bool(self._load_unit(unit_id))

    def sample(self, unit_id: int, k: int = 5) -> List[dict]:
        seeds = self._load_unit(unit_id)
        if not seeds:
            return []
        if len(seeds) <= k:
            return list(seeds)
        return random.sample(seeds, k)

    @staticmethod
    def format_fewshot(seeds: List[dict]) -> str:
        """시드 리스트를 diag_quiz 프롬프트의 [[SEEDS]] 블록 텍스트로 변환."""
        if not seeds:
            return ""
        lines: List[str] = []
        for i, s in enumerate(seeds, 1):
            lines.append(f"[예시 {i}] (유형: {s.get('type', 'objective')})")
            lines.append(f"문제: {s.get('question', '')}")
            for opt in (s.get("options") or []):
                lines.append(str(opt))
            lines.append(f"정답: {s.get('answer', '')}")
            if s.get("explanation"):
                lines.append(f"해설: {s['explanation']}")
            lines.append("")
        return "\n".join(lines).strip()
