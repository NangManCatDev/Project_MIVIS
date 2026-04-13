import json
import shutil
from pathlib import Path
from typing import Dict, List, Optional

from .utils import (
    CLEANED_DIR, DATASET_DIR, TRANSCRIPTS_DIR,
    ensure_dirs, get_audio_duration,
)


def format_annotation_line(
    wav_path: str,
    speaker_name: str,
    language: str,
    text: str,
) -> str:
    return f"{wav_path}|{speaker_name}|{language}|{text}"


def build_dataset(
    transcript_json_path: Optional[Path] = None,
    audio_source_dir: Optional[Path] = None,
    dataset_dir: Optional[Path] = None,
    speaker_name: str = "speaker",
) -> Path:
    ensure_dirs()

    if transcript_json_path is None:
        transcript_json_path = TRANSCRIPTS_DIR / f"{speaker_name}_transcript.json"
    if audio_source_dir is None:
        audio_source_dir = CLEANED_DIR
    if dataset_dir is None:
        dataset_dir = DATASET_DIR

    with open(transcript_json_path, "r", encoding="utf-8") as f:
        transcripts = json.load(f)

    speaker_dir = dataset_dir / speaker_name
    speaker_dir.mkdir(parents=True, exist_ok=True)

    list_path = dataset_dir / f"{speaker_name}.list"
    lines = []
    copied = 0
    skipped = 0

    for entry in transcripts:
        wav_name = entry["wav_path"]
        source_wav = audio_source_dir / wav_name
        dest_wav = speaker_dir / wav_name

        if not source_wav.exists():
            print(f"파일 없음, 건너뜀: {wav_name}")
            skipped += 1
            continue

        text = entry.get("text", "").strip()
        if not text or text.startswith("[전사 실패"):
            skipped += 1
            continue

        shutil.copy2(str(source_wav), str(dest_wav))
        copied += 1

        # 상대 경로로 기록 (dataset/speaker_name/filename.wav)
        rel_path = f"dataset/{speaker_name}/{wav_name}"
        line = format_annotation_line(
            rel_path,
            speaker_name,
            entry.get("language", "ko"),
            text,
        )
        lines.append(line)

    with open(list_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
        if lines:
            f.write("\n")

    return list_path


def validate_dataset(list_path: Path, base_dir: Optional[Path] = None) -> Dict:
    if base_dir is None:
        from .utils import BASE_DIR
        base_dir = BASE_DIR

    if not list_path.exists():
        return {"error": f"파일을 찾을 수 없습니다: {list_path}"}

    with open(list_path, "r", encoding="utf-8") as f:
        content = f.read().strip()

    if not content:
        return {"total": 0, "valid": 0, "invalid": 0, "errors": ["빈 파일입니다"]}

    lines = content.split("\n")
    total = len(lines)
    valid = 0
    invalid = 0
    errors = []
    durations = []
    lang_counts = {}

    for i, line in enumerate(lines, 1):
        parts = line.split("|")
        if len(parts) != 4:
            errors.append(f"라인 {i}: 잘못된 형식 (필드 {len(parts)}개, 4개 필요)")
            invalid += 1
            continue

        wav_path_str, speaker, lang, text = parts
        wav_path = base_dir / wav_path_str

        if not wav_path.exists():
            errors.append(f"라인 {i}: 파일 없음 - {wav_path_str}")
            invalid += 1
            continue

        if not text.strip():
            errors.append(f"라인 {i}: 빈 텍스트 - {wav_path_str}")
            invalid += 1
            continue

        try:
            dur = get_audio_duration(wav_path)
            durations.append(dur)
        except Exception:
            errors.append(f"라인 {i}: 오디오 읽기 실패 - {wav_path_str}")
            invalid += 1
            continue

        lang_counts[lang] = lang_counts.get(lang, 0) + 1
        valid += 1

    stats = {
        "total": total,
        "valid": valid,
        "invalid": invalid,
        "errors": errors[:20],  # 최대 20개까지만 표시
        "language_counts": lang_counts,
    }

    if durations:
        stats["duration"] = {
            "total_seconds": round(sum(durations), 1),
            "total_minutes": round(sum(durations) / 60, 1),
            "mean_seconds": round(sum(durations) / len(durations), 2),
            "min_seconds": round(min(durations), 2),
            "max_seconds": round(max(durations), 2),
        }

    return stats
