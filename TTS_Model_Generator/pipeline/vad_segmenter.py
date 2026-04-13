import torch
import numpy as np
from pathlib import Path
from typing import List, Optional, Tuple

from .utils import (
    EXTRACTED_DIR, SEGMENTS_DIR, CLEANED_DIR,
    discover_files, ensure_dirs, load_audio_mono, save_wav,
    normalize_audio, ProgressCallback,
)

_vad_model = None
_vad_utils = None


def load_vad_model():
    global _vad_model, _vad_utils
    if _vad_model is None:
        model, utils = torch.hub.load(
            repo_or_dir="snakers4/silero-vad",
            model="silero_vad",
            trust_repo=True,
        )
        _vad_model = model
        _vad_utils = utils
    return _vad_model, _vad_utils


def detect_speech_segments(
    audio: np.ndarray,
    sr: int = 16000,
    min_speech_duration_ms: int = 1000,
    min_silence_duration_ms: int = 300,
    speech_pad_ms: int = 100,
    threshold: float = 0.5,
) -> List[dict]:
    model, utils = load_vad_model()
    get_speech_timestamps = utils[0]

    audio_tensor = torch.FloatTensor(audio)
    if audio_tensor.dim() == 1:
        audio_tensor = audio_tensor.unsqueeze(0)

    speech_timestamps = get_speech_timestamps(
        audio_tensor,
        model,
        sampling_rate=sr,
        min_speech_duration_ms=min_speech_duration_ms,
        min_silence_duration_ms=min_silence_duration_ms,
        speech_pad_ms=speech_pad_ms,
        threshold=threshold,
        return_seconds=False,
    )

    segments = []
    for ts in speech_timestamps:
        start_sec = ts["start"] / sr
        end_sec = ts["end"] / sr
        segments.append({"start": start_sec, "end": end_sec})

    return segments


def _split_long_segment(
    audio: np.ndarray,
    sr: int,
    max_duration: float,
) -> List[Tuple[int, int]]:
    """긴 세그먼트를 에너지가 가장 낮은 지점에서 분할"""
    total_samples = len(audio)
    max_samples = int(max_duration * sr)

    if total_samples <= max_samples:
        return [(0, total_samples)]

    parts = []
    start = 0
    while start < total_samples:
        end = min(start + max_samples, total_samples)
        if end - start <= max_samples:
            parts.append((start, end))
            break

        # 뒷부분 30%에서 에너지가 가장 낮은 지점 찾기
        search_start = start + int(max_samples * 0.7)
        search_end = end
        window_size = int(sr * 0.05)  # 50ms 윈도우

        min_energy = float("inf")
        split_point = search_end

        for pos in range(search_start, search_end - window_size, window_size // 2):
            window = audio[pos:pos + window_size]
            energy = np.sum(window ** 2) / window_size
            if energy < min_energy:
                min_energy = energy
                split_point = pos + window_size // 2

        parts.append((start, split_point))
        start = split_point

    return parts


def segment_audio_file(
    wav_path: Path,
    output_dir: Path,
    speaker_name: str,
    start_index: int = 0,
    min_duration: float = 3.0,
    max_duration: float = 10.0,
    min_silence_duration_ms: int = 300,
    threshold: float = 0.5,
) -> Tuple[List[Path], int]:
    audio, sr = load_audio_mono(wav_path, sr=16000)
    segments = detect_speech_segments(
        audio,
        sr=sr,
        min_speech_duration_ms=int(min_duration * 1000),
        min_silence_duration_ms=min_silence_duration_ms,
        threshold=threshold,
    )

    output_paths = []
    idx = start_index

    for seg in segments:
        start_sample = int(seg["start"] * sr)
        end_sample = int(seg["end"] * sr)
        segment_audio = audio[start_sample:end_sample]
        duration = len(segment_audio) / sr

        if duration < min_duration:
            continue

        if duration > max_duration:
            sub_parts = _split_long_segment(segment_audio, sr, max_duration)
            for sub_start, sub_end in sub_parts:
                sub_audio = segment_audio[sub_start:sub_end]
                sub_dur = len(sub_audio) / sr
                if sub_dur < min_duration:
                    continue
                sub_audio = normalize_audio(sub_audio)
                out_path = output_dir / f"{speaker_name}_{idx:05d}.wav"
                save_wav(sub_audio, out_path, sr)
                output_paths.append(out_path)
                idx += 1
        else:
            segment_audio = normalize_audio(segment_audio)
            out_path = output_dir / f"{speaker_name}_{idx:05d}.wav"
            save_wav(segment_audio, out_path, sr)
            output_paths.append(out_path)
            idx += 1

    return output_paths, idx


def run_segmentation(
    input_dir: Optional[Path] = None,
    output_dir: Optional[Path] = None,
    speaker_name: str = "speaker",
    min_duration: float = 3.0,
    max_duration: float = 10.0,
    min_silence_duration_ms: int = 300,
    threshold: float = 0.5,
    progress_callback: ProgressCallback = None,
) -> List[Path]:
    input_dir = input_dir or EXTRACTED_DIR
    output_dir = output_dir or SEGMENTS_DIR
    ensure_dirs()

    wav_files = discover_files(input_dir, {".wav"})
    # segments/ 하위의 파일은 제외
    wav_files = [f for f in wav_files if SEGMENTS_DIR not in f.parents and CLEANED_DIR not in f.parents]
    total = len(wav_files)

    if total == 0:
        return []

    # VAD 모델 미리 로드
    load_vad_model()

    all_segments = []
    global_idx = 0

    for i, wav_path in enumerate(wav_files):
        if progress_callback:
            progress_callback(i, total, wav_path.name)
        try:
            segments, global_idx = segment_audio_file(
                wav_path, output_dir, speaker_name,
                start_index=global_idx,
                min_duration=min_duration,
                max_duration=max_duration,
                min_silence_duration_ms=min_silence_duration_ms,
                threshold=threshold,
            )
            all_segments.extend(segments)
        except Exception as e:
            print(f"VAD 분할 실패: {wav_path.name} - {e}")

    if progress_callback:
        progress_callback(total, total, "완료")

    return all_segments
