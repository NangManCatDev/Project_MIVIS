import noisereduce as nr
import numpy as np
from pathlib import Path
from typing import List, Optional

from .utils import (
    SEGMENTS_DIR, CLEANED_DIR,
    discover_files, ensure_dirs, load_audio_mono, save_wav,
    normalize_audio, ProgressCallback,
)


def reduce_noise_single(
    audio: np.ndarray,
    sr: int = 16000,
    prop_decrease: float = 0.8,
    stationary: bool = False,
) -> np.ndarray:
    cleaned = nr.reduce_noise(
        y=audio,
        sr=sr,
        prop_decrease=prop_decrease,
        stationary=stationary,
    )
    cleaned = normalize_audio(cleaned)
    return cleaned


def run_noise_reduction(
    input_dir: Optional[Path] = None,
    output_dir: Optional[Path] = None,
    prop_decrease: float = 0.8,
    stationary: bool = False,
    progress_callback: ProgressCallback = None,
) -> List[Path]:
    input_dir = input_dir or SEGMENTS_DIR
    output_dir = output_dir or CLEANED_DIR
    ensure_dirs()

    wav_files = discover_files(input_dir, {".wav"})
    total = len(wav_files)

    if total == 0:
        return []

    results = []

    for i, wav_path in enumerate(wav_files):
        if progress_callback:
            progress_callback(i, total, wav_path.name)
        try:
            audio, sr = load_audio_mono(wav_path, sr=16000)
            cleaned = reduce_noise_single(audio, sr, prop_decrease, stationary)
            out_path = output_dir / wav_path.name
            save_wav(cleaned, out_path, sr)
            results.append(out_path)
        except Exception as e:
            print(f"노이즈 제거 실패: {wav_path.name} - {e}")

    if progress_callback:
        progress_callback(total, total, "완료")

    return results
