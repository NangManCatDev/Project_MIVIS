# -*- coding: utf-8 -*-
"""통화 다운링크 코덱 — TTS 음성을 Opus 로 줄여 보낸다 (설계서 §2.3).

무엇을 줄이는가 (실측, 이 PC 의 실제 통화 기록 58개)
---------------------------------------------------
    지금(그대로)   32000Hz 1ch 16bit WAV = **512 kbps**
    답변 하나(24.5초) = 1,533 KB · 통화 327초 = 20.0 MB

    Ogg/Opus 24kHz      약 90 KB   (~32 kbps)   **17배 작음**
    인코딩 비용         24.5초 오디오를 245ms   (**실시간의 1%**)

왜 다운링크만 Opus 인가 (업링크는 원본 PCM)
------------------------------------------
올라가는 소리는 **Whisper 가 먹을 것**이라 16kHz 면 충분하고, 그마저도 안드로이드의
`VOICE_COMMUNICATION` 이 16kHz 로 고정해 준다. 거기에 코덱을 끼우면 얻는 것 없이 지연과
의존성만 는다. 반대로 내려오는 소리는 **사람이 들을 것**이고 캐릭터 목소리의 표현이
값이라, 24kHz 를 지키면서 크기만 줄이는 Opus 가 정확히 맞는 도구다.

⚠ Opus 는 8/12/16/24/48 kHz 만 받는다. 엔진 서버는 **32kHz** 로 내므로 반드시
  리샘플해야 한다 — 안 하면 libsndfile 이 "Opus only supports sample rates of…" 로 거절한다.
  설계서가 굳이 "Opus 24 kHz" 라고 적은 이유가 이것이다.

왜 새 의존성이 없는가
--------------------
`soundfile`(libsndfile 1.2.2)이 이미 OGG/OPUS 를 쓴다. ffmpeg 도 PATH 에 있지만
프로세스를 띄우는 값이 인코딩보다 비싸서 쓰지 않는다(실측: 3.4초 오디오에 ffmpeg 90ms
vs soundfile 42ms). 라이브러리가 없거나 실패하면 **WAV 로 그냥 내보낸다** — 소리가
안 나는 것보다 큰 게 낫다.
"""
from __future__ import annotations

import io
import logging
import wave
from typing import Optional, Tuple

logger = logging.getLogger(__name__)

#: Opus 가 받는 표본율. 32000 은 없다.
OPUS_RATES = (8000, 12000, 16000, 24000, 48000)

#: 기본 목표 표본율. 설계서 §2.3 이 24kHz 를 지정한다.
DEFAULT_RATE = 24000

_warned = False


def available() -> bool:
    """지금 Opus 로 인코딩할 수 있는가."""
    global _warned
    try:
        import soundfile as sf
        return "OPUS" in sf.available_subtypes("OGG")
    except Exception as e:
        if not _warned:
            _warned = True
            logger.info("Opus 인코딩을 쓸 수 없어 WAV 로 내보낸다: %s", e)
        return False


def _read_wav(data: bytes) -> Tuple[Optional["object"], int]:
    """WAV 바이트 → (float32 모노 ndarray, 표본율). 못 읽으면 (None, 0)."""
    try:
        import numpy as np
        with wave.open(io.BytesIO(data)) as w:
            sr, ch, sw = w.getframerate(), w.getnchannels(), w.getsampwidth()
            frames = w.readframes(w.getnframes())
        if sw != 2:
            # 8/24/32-bit WAV. 흔치 않고, 여기서 굳이 다루면 경우의 수만 는다.
            return None, 0
        pcm = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
        if ch > 1:
            # 통화 음성은 모노다. 스테레오가 오면 왼쪽만 쓴다 — 섞으면 위상이 어긋난
            # 소스에서 소리가 죽는다.
            pcm = pcm[::ch]
        return pcm, sr
    except Exception as e:
        logger.debug("WAV 를 못 읽었다: %s", e)
        return None, 0


def _resample(pcm, sr: int, to: int):
    """선형 보간 리샘플.

    고급 리샘플러(soxr·resampy)를 쓰지 않는 이유: 32k→24k 는 정수비가 아니지만
    음성 대역(≤8kHz)에서 선형 보간의 앨리어싱은 Opus 자신의 손실보다 훨씬 작다.
    의존성 하나를 아끼는 쪽이 낫다.
    """
    import numpy as np
    if sr == to:
        return pcm
    n = int(len(pcm) * to / float(sr))
    if n <= 0:
        return pcm
    return np.interp(np.linspace(0, len(pcm) - 1, n),
                     np.arange(len(pcm)), pcm).astype(np.float32)


def wav_to_opus(data: bytes, rate: int = DEFAULT_RATE) -> Optional[bytes]:
    """WAV 바이트 → Ogg/Opus 바이트. 못 하면 None(호출자는 WAV 를 그대로 쓴다).

    **실패를 예외로 올리지 않는다.** 이 함수가 실패하는 것은 "소리를 조금 크게 보낸다"
    는 뜻일 뿐인데, 예외가 통화 스레드까지 올라가면 그 턴의 음성이 통째로 사라진다.
    """
    if not available():
        return None
    if rate not in OPUS_RATES:
        logger.warning("Opus 가 %dHz 를 못 받는다 — %dHz 로 간다", rate, DEFAULT_RATE)
        rate = DEFAULT_RATE
    pcm, sr = _read_wav(data)
    if pcm is None or sr <= 0 or len(pcm) == 0:
        return None
    try:
        import soundfile as sf
        out = io.BytesIO()
        sf.write(out, _resample(pcm, sr, rate), rate, format="OGG", subtype="OPUS")
        enc = out.getvalue()
    except Exception as e:
        logger.warning("Opus 인코딩 실패 — WAV 로 내보낸다: %s", e)
        return None
    # 압축이 오히려 커졌으면(아주 짧은 조각에서 헤더가 본문보다 클 수 있다) 원본을 쓴다.
    if len(enc) >= len(data):
        logger.debug("Opus 가 더 커서 WAV 를 쓴다(%d → %d)", len(data), len(enc))
        return None
    return enc


def negotiate(accept, config=None) -> str:
    """폰이 받겠다고 한 형식과 이 PC 가 할 수 있는 것을 맞춘다 → `"opus"` 또는 `"wav"`.

    왜 협상하는가
    -------------
    Ogg/Opus 추출은 안드로이드 **10(API 29)** 부터다. 우리 minSdk 는 26 이라 그보다
    낮은 기기에서는 재생할 수 없다. 서버가 일방적으로 Opus 를 보내면 그런 기기에서는
    **소리가 조용히 안 난다** — 로그도 없고 화면도 정상으로 보인다.
    그래서 폰이 `/v1/call/start` 에서 자기가 아는 형식을 말하고, 여기서 맞춘다.

    ⚠ 폰이 아무 말도 안 하면 **WAV 다.** 모르는 상대에게 새 형식을 밀어 넣지 않는다.
    """
    try:
        off = str(((config or {}).get("mobile") or {}).get("audio_format") or "").strip().lower()
    except Exception:
        off = ""
    if off == "wav":
        return "wav"            # 설정으로 강제 끄기(문제 생기면 되돌릴 손잡이)

    if not accept:
        return "wav"
    want = [str(a).strip().lower() for a in accept if str(a).strip()]
    if "opus" in want and available():
        return "opus"
    return "wav"
