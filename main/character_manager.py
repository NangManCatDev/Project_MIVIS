"""
캐릭터 프리셋 관리자

main/static/characters/<이름>/preset.json + <감정>.png 폴더 규약을 스캔한다.
하나의 캐릭터 프리셋은 화면 이미지 세트 + 시스템 프롬프트명 + TTS 음성 모델명을
한데 묶는다. 설정창에서 캐릭터를 고르면 이미지·프롬프트·TTS 가 함께 전환된다.

preset.json 예:
{
  "displayName": "YUUKA",
  "role": "OPERATOR",
  "prompt": "yuuka",            # system_prompt/<prompt>.txt
  "ttsModel": "Yuuka",          # TTS_Models/<ttsModel>/
  "emotions": ["neutral", ...], # 보유 표정(파일명 = static/characters/<name>/<emotion>.png)
  "default": "neutral"
}
"""
import json
import logging
from pathlib import Path
from typing import Dict, List, Optional, Any

logger = logging.getLogger(__name__)

# 9종 표준 표정(프리셋이 emotions 를 명시하지 않으면 이 목록으로 폴백)
DEFAULT_EMOTIONS = [
    "neutral", "calm", "talk", "happy", "smug",
    "surprised", "flustered", "unamused", "sad",
]


class CharacterManager:
    """static/characters/ 의 캐릭터 프리셋 스캔·로드."""

    def __init__(self, characters_dir: Optional[Path] = None):
        if characters_dir is None:
            characters_dir = Path(__file__).parent / "static" / "characters"
        self.characters_dir = Path(characters_dir)

    def scan(self) -> List[Dict[str, Any]]:
        """사용 가능한 캐릭터 프리셋 목록(이름순). 각 항목은 정규화된 preset dict."""
        out: List[Dict[str, Any]] = []
        try:
            if not self.characters_dir.exists():
                return out
            for d in sorted(self.characters_dir.iterdir(), key=lambda p: p.name.lower()):
                if not d.is_dir():
                    continue
                preset = self._load_dir(d)
                if preset:
                    out.append(preset)
        except Exception as e:
            logger.error(f"캐릭터 스캔 실패: {e}")
        return out

    def load(self, name: str) -> Optional[Dict[str, Any]]:
        """이름으로 단일 프리셋 로드(없으면 None)."""
        if not name:
            return None
        d = self.characters_dir / name
        return self._load_dir(d) if d.is_dir() else None

    def _load_dir(self, d: Path) -> Optional[Dict[str, Any]]:
        """폴더 하나를 정규화된 preset dict 로. preset.json 없으면 폴더명/관례로 추론."""
        name = d.name
        meta: Dict[str, Any] = {}
        pf = d / "preset.json"
        if pf.exists():
            try:
                with open(pf, "r", encoding="utf-8") as f:
                    meta = json.load(f) or {}
            except Exception as e:
                logger.warning(f"preset.json 로드 실패({name}): {e}")

        emotions = meta.get("emotions") or DEFAULT_EMOTIONS
        # 실제 존재하는 표정만 남긴다(파일 누락 방지).
        present = [e for e in emotions if (d / f"{e}.png").exists()]
        if not present:
            # 이미지가 하나도 없으면 캐릭터로 보지 않는다.
            return None
        # default 가 실제 보유 표정이 아니면 경고 후 폴백(neutral→첫 표정).
        default = meta.get("default")
        if default and default not in present:
            logger.warning(
                f"캐릭터 '{name}' preset.json 의 default '{default}' 표정 이미지가 없어 폴백합니다."
            )
            default = None
        default = default or ("neutral" if "neutral" in present else present[0])

        return {
            "name": name,                                   # 폴더명(식별자)
            "displayName": meta.get("displayName") or name.upper(),
            "role": meta.get("role") or "OPERATOR",
            "prompt": meta.get("prompt") or "",             # system_prompt/<prompt>.txt
            "ttsModel": meta.get("ttsModel") or "",         # TTS_Models/<ttsModel>/
            "emotions": present,
            "default": default if default in present else present[0],
            # 프론트가 쓰는 이미지 경로 베이스(file:// 상대경로, static 기준)
            "imageBase": f"characters/{name}",
        }
