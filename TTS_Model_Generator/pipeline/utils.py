import numpy as np
import soundfile as sf
import librosa
from pathlib import Path
from typing import List, Tuple, Optional, Callable

BASE_DIR = Path(__file__).resolve().parent.parent
RAW_DIR = BASE_DIR / "raw"
EXTRACTED_DIR = BASE_DIR / "extracted_audio"
SEGMENTS_DIR = EXTRACTED_DIR / "segments"
CLEANED_DIR = EXTRACTED_DIR / "cleaned"
DATASET_DIR = BASE_DIR / "dataset"
TRANSCRIPTS_DIR = BASE_DIR / "transcripts"

VIDEO_EXTENSIONS = {".mp4", ".mkv", ".avi", ".webm", ".mov", ".flv", ".wmv"}
AUDIO_EXTENSIONS = {".mp3", ".wav", ".flac", ".ogg", ".m4a", ".aac", ".wma"}

ProgressCallback = Optional[Callable[[int, int, str], None]]


def ensure_dirs() -> None:
    for d in [RAW_DIR, EXTRACTED_DIR, SEGMENTS_DIR, CLEANED_DIR, DATASET_DIR, TRANSCRIPTS_DIR]:
        d.mkdir(parents=True, exist_ok=True)


def discover_files(directory: Path, extensions: set) -> List[Path]:
    files = []
    for ext in extensions:
        files.extend(directory.rglob(f"*{ext}"))
        files.extend(directory.rglob(f"*{ext.upper()}"))
    seen = set()
    unique = []
    for f in files:
        key = f.resolve()
        if key not in seen:
            seen.add(key)
            unique.append(f)
    return sorted(unique, key=lambda p: p.name)


def load_audio_mono(path: Path, sr: int = 16000) -> Tuple[np.ndarray, int]:
    audio, orig_sr = librosa.load(str(path), sr=sr, mono=True)
    return audio, sr


def save_wav(audio: np.ndarray, path: Path, sr: int = 16000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(path), audio, sr, subtype="PCM_16")


def get_audio_duration(path: Path) -> float:
    info = sf.info(str(path))
    return info.duration


def normalize_audio(audio: np.ndarray) -> np.ndarray:
    peak = np.max(np.abs(audio))
    if peak > 0:
        audio = audio / peak * 0.95
    return audio
