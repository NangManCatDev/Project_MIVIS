import json
import whisper
import numpy as np
from pathlib import Path
from typing import List, Optional, Dict, Any

from .utils import (
    CLEANED_DIR, TRANSCRIPTS_DIR,
    discover_files, ensure_dirs, load_audio_mono, ProgressCallback,
)

_whisper_model = None
_whisper_model_size = None

WHISPER_LANG_MAP = {
    "korean": "ko",
    "english": "en",
    "japanese": "ja",
    "ko": "ko",
    "en": "en",
    "ja": "ja",
}

SUPPORTED_LANGUAGES = {"ko", "en", "ja"}

LANGUAGE_DISPLAY = {
    "ko": "한국어",
    "en": "영어",
    "ja": "일본어",
}


def load_whisper_model(model_size: str = "large-v3"):
    global _whisper_model, _whisper_model_size
    if _whisper_model is None or _whisper_model_size != model_size:
        _whisper_model = whisper.load_model(model_size)
        _whisper_model_size = model_size
    return _whisper_model


def transcribe_segment(
    wav_path: Path,
    model=None,
    language: Optional[str] = None,
) -> Dict[str, Any]:
    if model is None:
        model = load_whisper_model()

    audio, sr = load_audio_mono(wav_path, sr=16000)
    audio_padded = whisper.pad_or_trim(audio.astype(np.float32))
    mel = whisper.log_mel_spectrogram(audio_padded, n_mels=model.dims.n_mels).to(model.device)

    if language is None:
        _, probs = model.detect_language(mel)
        detected_lang = max(probs, key=probs.get)
    else:
        detected_lang = language

    sovits_lang = WHISPER_LANG_MAP.get(detected_lang, detected_lang)
    if sovits_lang not in SUPPORTED_LANGUAGES:
        sovits_lang = "ko"

    options = whisper.DecodingOptions(language=detected_lang, without_timestamps=True)
    result = whisper.decode(model, mel, options)

    return {
        "text": result.text.strip(),
        "language": sovits_lang,
        "detected_language_raw": detected_lang,
    }


def run_transcription(
    input_dir: Optional[Path] = None,
    output_path: Optional[Path] = None,
    speaker_name: str = "speaker",
    model_size: str = "large-v3",
    language: Optional[str] = None,
    progress_callback: ProgressCallback = None,
) -> Path:
    input_dir = input_dir or CLEANED_DIR
    ensure_dirs()

    if output_path is None:
        output_path = TRANSCRIPTS_DIR / f"{speaker_name}_transcript.json"

    wav_files = discover_files(input_dir, {".wav"})
    total = len(wav_files)

    if total == 0:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with open(output_path, "w", encoding="utf-8") as f:
            json.dump([], f, ensure_ascii=False, indent=2)
        return output_path

    model = load_whisper_model(model_size)
    transcripts = []

    for i, wav_path in enumerate(wav_files):
        if progress_callback:
            progress_callback(i, total, wav_path.name)
        try:
            result = transcribe_segment(wav_path, model, language)
            transcripts.append({
                "wav_path": str(wav_path.name),
                "speaker": speaker_name,
                "language": result["language"],
                "text": result["text"],
                "detected_language_raw": result["detected_language_raw"],
            })
        except Exception as e:
            print(f"전사 실패: {wav_path.name} - {e}")
            transcripts.append({
                "wav_path": str(wav_path.name),
                "speaker": speaker_name,
                "language": "ko",
                "text": f"[전사 실패: {e}]",
                "detected_language_raw": "unknown",
            })

    if progress_callback:
        progress_callback(total, total, "완료")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(transcripts, f, ensure_ascii=False, indent=2)

    return output_path


def save_transcripts(transcripts: List[Dict], output_path: Path) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(transcripts, f, ensure_ascii=False, indent=2)


def load_transcripts(path: Path) -> List[Dict]:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)
