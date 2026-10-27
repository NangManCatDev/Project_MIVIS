"""
캐릭터 프리셋 관리자

main/static/characters/<이름>/preset.json + <감정>.png 폴더 규약을 스캔한다.
하나의 캐릭터 프리셋은 화면 이미지 세트 + 시스템 프롬프트명 + TTS 음성 모델명을
한데 묶는다. 설정창에서 캐릭터를 고르면 이미지·프롬프트·TTS 가 함께 전환된다.

preset.json 예:
{
  "displayName": "YUUKA",
  "role": "OPERATOR",
  "systemPrompt": "너는 ...",   # 인라인 시스템 프롬프트 본문(있으면 prompt 이름보다 우선)
  "prompt": "yuuka",            # system_prompt/<prompt>.txt (systemPrompt 없을 때 폴백)
  "ttsModel": "Yuuka",          # 엔진 서버가 들고 있는 모델 이름(로컬 폴더 아님)
  "ttsSystemPrompt": "...",     # 음성 에이전트용 TTS 시스템 프롬프트(본문 텍스트)
  "emotions": ["neutral", ...], # 보유 표정(파일명 = static/characters/<name>/<emotion>.png)
  "default": "neutral"
}
"""
import json
import logging
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Dict, List, Optional, Any

logger = logging.getLogger(__name__)

# Windows 예약 폴더명(대소문자 무시) — 캐릭터 폴더로 못 씀.
_WIN_RESERVED = {
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}


def validate_char_name(name: str) -> Optional[str]:
    """캐릭터(=폴더=실험) 이름 검증. 문제 없으면 None, 있으면 오류 메시지(한글)."""
    if not name or not name.strip():
        return "이름을 입력하세요."
    n = name.strip()
    if n != name:
        return "이름 앞뒤 공백은 쓸 수 없습니다."
    if re.search(r'[\\/:*?"<>|]', n):
        return '이름에 \\ / : * ? " < > | 는 쓸 수 없습니다.'
    if n.endswith(".") or n.endswith(" "):
        return "이름은 점(.)이나 공백으로 끝낼 수 없습니다."
    if n.lower() in _WIN_RESERVED:
        return f"'{n}' 은 시스템 예약어라 쓸 수 없습니다."
    return None

# 9종 표준 표정(프리셋이 emotions 를 명시하지 않으면 이 목록으로 폴백)
DEFAULT_EMOTIONS = [
    "neutral", "calm", "talk", "happy", "smug",
    "surprised", "flustered", "unamused", "sad",
]

# 설정 탭에서 편집해 preset.json 에 되저장할 수 있는 키. 이미지/감정(emotions/default)·
# 식별자(name)·계산값(imageBase)은 제외 — save_preset 이 이 키만 머지하고 나머지는 보존한다.
EDITABLE_PRESET_KEYS = {
    "displayName", "role", "prompt", "systemPrompt", "ttsModel", "ttsSystemPrompt",
}


class CharacterManager:
    """static/characters/ 의 캐릭터 프리셋 스캔·로드."""

    def __init__(self, characters_dir: Optional[Path] = None):
        if characters_dir is None:
            if getattr(sys, "frozen", False):
                # PyInstaller exe: exe 옆 static/characters 우선(쓰기 가능), 없으면 번들 기본값.
                # (preset.json 편집 저장을 위해 PromptManager 와 동일한 frozen 경로 규약을 따른다.)
                exe_dir = Path(sys.executable).parent
                candidate = exe_dir / "static" / "characters"
                characters_dir = candidate if candidate.exists() else Path(sys._MEIPASS) / "static" / "characters"
            else:
                characters_dir = Path(__file__).resolve().parents[1] / "static" / "characters"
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
            # 이 캐릭터가 사용자를 부르는 말. 설정의 call_name 으로 런타임 치환할 때
            # **무엇을 찾을지** 를 캐릭터가 스스로 선언한다(blind replace 방지).
            # 선언이 없으면 치환하지 않는다 — 엉뚱한 단어를 건드리는 것보다 낫다.
            "userHonorific": meta.get("userHonorific") or "",
            "prompt": meta.get("prompt") or "",             # system_prompt/<prompt>.txt (인라인 본문 없을 때 폴백)
            # 인라인 시스템 프롬프트 본문. 있으면 prompt 이름보다 우선(파일 의존 제거).
            "systemPrompt": meta.get("systemPrompt") or "",
            "ttsModel": meta.get("ttsModel") or "",         # 엔진 서버가 들고 있는 모델 이름(로컬 폴더 아님)
            # 음성 에이전트(캐릭터 일본어 대사)용 TTS 시스템 프롬프트. 비면 config 기본값/DEFAULT 폴백.
            "ttsSystemPrompt": meta.get("ttsSystemPrompt") or "",
            "emotions": present,
            "default": default if default in present else present[0],
            # 프론트가 쓰는 이미지 경로 베이스(file:// 상대경로, static 기준)
            "imageBase": f"characters/{name}",
        }

    def save_preset(self, name: str, fields: Dict[str, Any]) -> bool:
        """preset.json 의 편집 가능한 메타(EDITABLE_PRESET_KEYS)만 머지 저장.

        설정 탭의 인라인 캐릭터 편집용. 기존 preset.json 을 그대로 읽어 편집 키만 덮어쓰므로
        emotions/default/기타 키는 보존된다. 원자적 교체(tmp→replace)로 쓰다 죽어도 원본 유지.
        반환: 성공 True. 폴더 없음/손상 파일/쓰기 실패 시 False(원본 안전 보존).
        """
        if not name:
            return False
        d = self.characters_dir / name
        if not d.is_dir():
            logger.warning(f"save_preset: 캐릭터 폴더 없음 — {name}")
            return False
        pf = d / "preset.json"
        existing: Dict[str, Any] = {}
        if pf.exists():
            try:
                with open(pf, "r", encoding="utf-8") as f:
                    existing = json.load(f) or {}
            except Exception as e:
                # 손상된 파일을 덮어써 더 망가뜨리지 않는다.
                logger.error(f"save_preset: 기존 preset.json 로드 실패({name}) — 저장 중단: {e}")
                return False
        for k, v in (fields or {}).items():
            if k in EDITABLE_PRESET_KEYS:
                existing[k] = v
        tmp = pf.with_suffix(".json.tmp")
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(existing, f, ensure_ascii=False, indent=2)
                f.write("\n")
            os.replace(tmp, pf)   # 원자적 교체 — 쓰다 중단돼도 원본 preset.json 보존
            logger.info(f"preset.json 저장됨: {name}")
            return True
        except Exception as e:
            logger.error(f"save_preset: preset.json 저장 실패({name}): {e}")
            try:
                if tmp.exists():
                    tmp.unlink()
            except Exception:
                pass
            return False

    # ─── 신규 캐릭터 생성 / 에셋 임포트 (캐릭터 생성 탭) ──────────────────────────
    def _write_preset_atomic(self, d: Path, data: Dict[str, Any]) -> bool:
        """preset.json 을 원자적으로 쓴다(tmp→replace). save_preset 과 동일 패턴."""
        pf = d / "preset.json"
        tmp = pf.with_suffix(".json.tmp")
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
                f.write("\n")
            os.replace(tmp, pf)
            return True
        except Exception as e:
            logger.error(f"preset.json 저장 실패({d.name}): {e}")
            try:
                if tmp.exists():
                    tmp.unlink()
            except Exception:
                pass
            return False

    def create_preset(self, name: str, fields: Dict[str, Any],
                      emotions: Optional[List[str]] = None,
                      default: Optional[str] = None) -> Dict[str, Any]:
        """새 캐릭터의 preset.json 을 생성(전체 키 작성). save_preset 과 달리 폴더를 만들고
        emotions/default/name 까지 쓴다. preset.json 이 이미 있으면 거부(덮어쓰기 방지).

        Args:
            name: 폴더=식별자 이름(검증됨).
            fields: 편집 가능 키(displayName/role/prompt/systemPrompt/ttsModel/ttsSystemPrompt).
            emotions: 보유 표정 목록(없으면 빈 목록 — 이미지 임포트 후 채워짐).
            default: 기본 표정(없으면 neutral||첫 표정).
        Returns: {ok, name?} 또는 {ok:False, exists?, error}.
        """
        err = validate_char_name(name)
        if err:
            return {"ok": False, "error": err}
        d = self.characters_dir / name
        if (d / "preset.json").exists():
            return {"ok": False, "exists": True, "error": "이미 존재하는 캐릭터입니다. 편집 모드로 여세요."}
        try:
            d.mkdir(parents=True, exist_ok=True)
        except Exception as e:
            return {"ok": False, "error": f"폴더 생성 실패: {e}"}

        emos = emotions or []
        if default and default not in emos:
            default = None
        default = default or ("neutral" if "neutral" in emos else (emos[0] if emos else "neutral"))

        data: Dict[str, Any] = {"name": name}
        for k in EDITABLE_PRESET_KEYS:
            if k in (fields or {}):
                data[k] = fields[k]
        data.setdefault("displayName", name.upper())
        data.setdefault("role", "OPERATOR")
        # 미지정이면 캐릭터 이름을 그대로 쓴다 — 엔진 서버도 모델을 캐릭터 이름으로 관리한다(현재 규약).
        data.setdefault("ttsModel", name)
        data["emotions"] = emos
        data["default"] = default

        if not self._write_preset_atomic(d, data):
            return {"ok": False, "error": "preset.json 저장 실패"}
        logger.info(f"캐릭터 생성: {name}")
        return {"ok": True, "name": name}

    def import_emotion_images(self, name: str, src_folder: str) -> Dict[str, Any]:
        """src_folder 에서 <emotion>.png(대소문자 무시) 9종을 찾아 characters/<name>/ 로 복사.
        preset.json 이 있으면 emotions/default 를 발견 목록으로 동기화(편집 재임포트 대응).
        Returns: {ok, found:[], missing:[]} 또는 {ok:False, error}.
        """
        err = validate_char_name(name)
        if err:
            return {"ok": False, "error": err}
        src = Path(src_folder) if src_folder else None
        if not src or not src.is_dir():
            return {"ok": False, "error": f"폴더가 없습니다: {src_folder}"}
        dst = self.characters_dir / name
        try:
            dst.mkdir(parents=True, exist_ok=True)
        except Exception as e:
            return {"ok": False, "error": f"폴더 생성 실패: {e}"}

        # 대소문자 무시 매칭을 위해 소스의 png 들을 stem 소문자→경로로 인덱싱.
        png_by_stem: Dict[str, Path] = {}
        try:
            for p in src.iterdir():
                if p.is_file() and p.suffix.lower() == ".png":
                    png_by_stem.setdefault(p.stem.lower(), p)
        except Exception as e:
            return {"ok": False, "error": f"폴더 읽기 실패: {e}"}

        found: List[str] = []
        missing: List[str] = []
        for emo in DEFAULT_EMOTIONS:
            srcp = png_by_stem.get(emo.lower())
            if srcp:
                try:
                    shutil.copy2(srcp, dst / f"{emo}.png")
                    found.append(emo)
                except Exception as e:
                    logger.warning(f"이미지 복사 실패({emo}): {e}")
                    missing.append(emo)
            else:
                missing.append(emo)

        # preset.json 이 있으면 emotions/default 동기화.
        pf = dst / "preset.json"
        if pf.exists() and found:
            try:
                with open(pf, "r", encoding="utf-8") as f:
                    meta = json.load(f) or {}
                meta["emotions"] = found
                if meta.get("default") not in found:
                    meta["default"] = "neutral" if "neutral" in found else found[0]
                self._write_preset_atomic(dst, meta)
            except Exception as e:
                logger.warning(f"preset emotions 동기화 실패({name}): {e}")

        return {"ok": True, "found": found, "missing": missing}

    def import_ref_audio(self, name: str, src_parent: str) -> Dict[str, Any]:
        """src_parent 의 하위폴더 중 이름이 표정인 것의 *.wav 를
        characters/<name>/ref_audio/<emotion>/ 로 복사(가산적, 기존 보존).
        Returns: {ok, copied:{emotion:n}} 또는 {ok:False, error}.
        """
        err = validate_char_name(name)
        if err:
            return {"ok": False, "error": err}
        src = Path(src_parent) if src_parent else None
        if not src or not src.is_dir():
            return {"ok": False, "error": f"폴더가 없습니다: {src_parent}"}
        dst_root = self.characters_dir / name / "ref_audio"
        copied: Dict[str, int] = {}
        valid = {e.lower(): e for e in DEFAULT_EMOTIONS}
        try:
            for sub in src.iterdir():
                if not sub.is_dir():
                    continue
                emo = valid.get(sub.name.lower())
                if not emo:
                    continue
                wavs = [w for w in sub.iterdir() if w.is_file() and w.suffix.lower() == ".wav"]
                if not wavs:
                    continue
                out = dst_root / emo
                out.mkdir(parents=True, exist_ok=True)
                n = 0
                for w in wavs:
                    try:
                        shutil.copy2(w, out / w.name)
                        n += 1
                    except Exception as e:
                        logger.warning(f"ref_audio 복사 실패({emo}/{w.name}): {e}")
                if n:
                    copied[emo] = n
        except Exception as e:
            return {"ok": False, "error": f"폴더 읽기 실패: {e}"}
        return {"ok": True, "copied": copied}

    def load_examples(self, name: str) -> Dict[str, Any]:
        """캐릭터의 examples.json 을 {user, assistant} 쌍 리스트로 반환(편집 폼 채우기용).
        role/content 형식으로 저장돼 있어도 쌍으로 묶어 돌려준다. 없으면 빈 리스트.
        """
        err = validate_char_name(name)
        if err:
            return {"ok": False, "error": err, "examples": []}
        pf = self.characters_dir / name / "examples.json"
        if not pf.exists():
            return {"ok": True, "examples": []}
        try:
            with open(pf, "r", encoding="utf-8") as f:
                raw = json.load(f) or []
        except Exception as e:
            return {"ok": False, "error": f"examples.json 로드 실패: {e}", "examples": []}

        pairs: List[Dict[str, str]] = []
        if raw and isinstance(raw[0], dict) and "user" in raw[0]:
            # 이미 쌍 형식
            for it in raw:
                if isinstance(it, dict) and (it.get("user") or it.get("assistant")):
                    pairs.append({"user": str(it.get("user", "")), "assistant": str(it.get("assistant", ""))})
        else:
            # role/content 평면 → 인접 user→assistant 를 쌍으로 묶음
            cur = None
            for it in raw:
                if not isinstance(it, dict) or "role" not in it:
                    continue
                if it["role"] == "user":
                    if cur:
                        pairs.append(cur)
                    cur = {"user": str(it.get("content", "")), "assistant": ""}
                elif it["role"] == "assistant" and cur is not None:
                    cur["assistant"] = str(it.get("content", ""))
                    pairs.append(cur); cur = None
            if cur:
                pairs.append(cur)
        return {"ok": True, "examples": pairs}

    def save_examples(self, name: str, examples: List[Dict[str, str]],
                      allow_delete: bool = False) -> Dict[str, Any]:
        """{user, assistant} 쌍 리스트를 characters/<name>/examples.json 으로 원자적 저장.
        둘 다 빈 쌍은 버린다. 폴더는 있어야 함.

        안전장치: 정제 결과가 비어 있으면 **아무것도 하지 않는다**(기존 파일 보존).
        실수로 빈 폼을 저장해 기존 few-shot 을 날리는 사고를 막는다. 정말 비활성화하려면
        allow_delete=True 로 명시 호출해야 기존 파일을 삭제한다.
        """
        err = validate_char_name(name)
        if err:
            return {"ok": False, "error": err}
        d = self.characters_dir / name
        if not d.is_dir():
            return {"ok": False, "error": f"캐릭터 폴더 없음 — {name} (먼저 생성하세요)"}
        cleaned: List[Dict[str, str]] = []
        for it in (examples or []):
            if not isinstance(it, dict):
                continue
            u = str(it.get("user", "")).strip()
            a = str(it.get("assistant", "")).strip()
            if u or a:
                cleaned.append({"user": u, "assistant": a})

        pf = d / "examples.json"
        if not cleaned:
            # 빈 결과 — 기본은 보존(실수로 폼이 비어 저장돼도 기존 few-shot 안전).
            if not allow_delete:
                return {"ok": True, "count": 0, "skipped": True,
                        "message": "빈 입력 — 기존 examples.json 을 보존했습니다(삭제하려면 명시 필요)."}
            try:
                if pf.exists():
                    pf.unlink()
            except Exception as e:
                return {"ok": False, "error": f"examples.json 삭제 실패: {e}"}
            return {"ok": True, "count": 0, "deleted": True}

        tmp = pf.with_suffix(".json.tmp")
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(cleaned, f, ensure_ascii=False, indent=2)
                f.write("\n")
            os.replace(tmp, pf)
            logger.info(f"examples.json 저장됨: {name} ({len(cleaned)}쌍)")
            return {"ok": True, "count": len(cleaned)}
        except Exception as e:
            logger.error(f"save_examples 실패({name}): {e}")
            try:
                if tmp.exists():
                    tmp.unlink()
            except Exception:
                pass
            return {"ok": False, "error": str(e)}
