import subprocess
import shutil
from pathlib import Path
from typing import List, Optional

from .utils import (
    RAW_DIR, EXTRACTED_DIR, VIDEO_EXTENSIONS, AUDIO_EXTENSIONS,
    discover_files, ensure_dirs, ProgressCallback,
)


def check_ffmpeg() -> bool:
    try:
        subprocess.run(
            ["ffmpeg", "-version"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
        )
        return True
    except (subprocess.CalledProcessError, FileNotFoundError):
        return False


def extract_audio_from_video(video_path: Path, output_dir: Path, sr: int = 16000) -> Path:
    output_path = output_dir / f"{video_path.stem}.wav"
    cmd = [
        "ffmpeg", "-y", "-i", str(video_path),
        "-vn", "-ac", "1", "-ar", str(sr),
        "-acodec", "pcm_s16le",
        str(output_path),
    ]
    subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
    return output_path


def convert_audio_to_wav(audio_path: Path, output_dir: Path, sr: int = 16000) -> Path:
    output_path = output_dir / f"{audio_path.stem}.wav"
    if audio_path.suffix.lower() == ".wav":
        # 이미 WAV인 경우에도 mono/sr 통일을 위해 변환
        if audio_path.resolve() == output_path.resolve():
            temp_path = output_dir / f"{audio_path.stem}_temp.wav"
            cmd = [
                "ffmpeg", "-y", "-i", str(audio_path),
                "-ac", "1", "-ar", str(sr),
                "-acodec", "pcm_s16le",
                str(temp_path),
            ]
            subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
            shutil.move(str(temp_path), str(output_path))
            return output_path

    cmd = [
        "ffmpeg", "-y", "-i", str(audio_path),
        "-ac", "1", "-ar", str(sr),
        "-acodec", "pcm_s16le",
        str(output_path),
    ]
    subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
    return output_path


def run_extraction(
    raw_dir: Optional[Path] = None,
    output_dir: Optional[Path] = None,
    sr: int = 16000,
    progress_callback: ProgressCallback = None,
) -> List[Path]:
    raw_dir = raw_dir or RAW_DIR
    output_dir = output_dir or EXTRACTED_DIR
    ensure_dirs()

    if not check_ffmpeg():
        raise RuntimeError("ffmpeg가 설치되어 있지 않거나 PATH에 없습니다. ffmpeg를 설치해주세요.")

    video_files = discover_files(raw_dir, VIDEO_EXTENSIONS)
    audio_files = discover_files(raw_dir, AUDIO_EXTENSIONS)
    all_files = video_files + audio_files
    total = len(all_files)

    if total == 0:
        return []

    results = []
    errors = []

    for i, file_path in enumerate(all_files):
        if progress_callback:
            progress_callback(i, total, file_path.name)
        try:
            if file_path.suffix.lower() in VIDEO_EXTENSIONS:
                out = extract_audio_from_video(file_path, output_dir, sr)
            else:
                out = convert_audio_to_wav(file_path, output_dir, sr)
            results.append(out)
        except subprocess.CalledProcessError as e:
            errors.append(f"실패: {file_path.name} - {e}")
        except Exception as e:
            errors.append(f"오류: {file_path.name} - {e}")

    if progress_callback:
        progress_callback(total, total, "완료")

    return results
