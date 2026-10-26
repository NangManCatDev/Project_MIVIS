# -*- coding: utf-8 -*-
"""전이중 바지인 — 말하는 도중에 끼어드는 것을 서버가 알아챈다 (설계서 §2.3).

무엇이 어려운가
---------------
재생 중에 마이크를 열면 마이크는 **MIVIS 자기 목소리**도 듣는다. 그걸 '사용자가 말한다'
로 읽으면 MIVIS 가 스스로를 끊는 고리에 빠진다 — 말을 시작하자마자 자기 소리에 놀라
멈추고, 멈췄으니 다시 말하고, 다시 멈춘다.

실측으로 정한 경계 (2026-08-20, Galaxy S24)
-------------------------------------------
갤럭시 S24 는 `VOICE_COMMUNICATION` 소스에 하드웨어 AEC/NS 가 **실제로 걸린다**
(로그: `AEC=켜짐 NS=켜짐`). 그 상태에서 재생 중 3.66초를 녹음해 재보니

    실제 발화(발화구간 RMS)   0.082 ~ 0.095
    MIVIS 잔향(발화구간 RMS)  0.00162        ← **51배 아래**

그래서 문턱을 **0.01** 로 둔다 — 잔향의 6배 위, 발화의 8배 아래로 가운데 앉는다.

⚠ **Silero VAD 만으로는 안 된다.** 그 잔향(RMS 0.0016)에 대해 VAD 는 "발화 구간 1개"
  라고 답했다(실측). 목소리 *모양* 은 남아 있기 때문이다. 그래서 이 모듈은
  **에너지를 1차 관문으로** 쓰고, VAD 는 확인용으로만 쓴다. 순서를 뒤집으면 잔향에
  오작동한다.

⚠ 위 수치는 SAPI 합성음 기준이라 실제 목소리는 더 작을 수 있다(팔 길이에서 0.02~0.05).
  그래도 잔향과는 12배 이상 떨어져 있다. 기기나 스피커 음량이 바뀌면 다시 재라 —
  `mobile.barge.rms` 로 조정할 수 있게 열어 뒀다.
"""
from __future__ import annotations

import logging
import math
from typing import Optional

logger = logging.getLogger(__name__)

#: 이 위로 올라와야 '사람이 말한다' 로 본다(16-bit 정규화 RMS).
DEFAULT_RMS = 0.01

#: 몇 조각 연속으로 넘어야 인정하는가. 100ms 조각 기준 2 = 200ms.
#: 1 로 두면 문 닫는 소리·기침에 끊긴다. 3 이상이면 끼어들기가 굼떠 답답하다.
DEFAULT_FRAMES = 2


def rms16(pcm: bytes) -> float:
    """16-bit 리틀엔디언 모노 PCM 의 RMS 를 0..1 로.

    numpy 를 쓰지 않는다 — 100ms 조각마다 불리는 자리라 import 비용이 아깝고,
    3200 바이트 정도는 순수 파이썬으로도 충분히 빠르다(실측 0.2ms).
    """
    n = len(pcm) // 2
    if n <= 0:
        return 0.0
    total = 0
    for i in range(0, n * 2, 2):
        s = pcm[i] | (pcm[i + 1] << 8)
        if s >= 0x8000:
            s -= 0x10000
        total += s * s
    return math.sqrt(total / n) / 32768.0


class SpeechGate:
    """조각을 먹여 "지금 사람이 말하기 시작했다" 를 판정한다.

    한 번 열리면 [reset] 하기 전까지 다시 열리지 않는다 — 바지인은 턴당 한 번이면
    충분하고, 매 조각마다 flush 를 쏘면 폰이 재생을 시작하지도 못한다.
    """

    def __init__(self, rms: float = DEFAULT_RMS, frames: int = DEFAULT_FRAMES,
                 frame_bytes: int = 3200):
        self.rms = float(rms)
        self.frames = max(1, int(frames))
        # 네트워크 조각은 길이가 제멋대로다(홀수도 온다). 받은 그대로 재면 남은 1바이트를 버리고
        # 다음 조각을 0번 바이트부터 다시 짝지어 엉뚱한 값을 계산해, 잔향에도 끼어들기가
        # 열렸다(감사 시뮬레이션). 고정 길이(기본 100ms@16kHz) 프레임으로 다시 묶어 잰다.
        self.frame_bytes = max(2, int(frame_bytes) // 2 * 2)
        self._pending = bytearray()
        self._hot = 0
        self._fired = False
        #: 지금까지 본 가장 큰 조각 에너지. 문턱을 다시 정할 때 근거가 된다 —
        #: "왜 안 끊겼지" 를 로그만 보고 판단할 수 있어야 한다.
        self.peak = 0.0

    @property
    def fired(self) -> bool:
        return self._fired

    def feed(self, pcm: bytes) -> bool:
        """조각 하나(길이 무관). **이번에 처음 열렸으면** True."""
        if self._fired:
            return False
        self._pending.extend(pcm)
        n = self.frame_bytes
        while len(self._pending) >= n:
            frame = bytes(self._pending[:n])
            del self._pending[:n]
            if self._feed_frame(frame):
                self._pending.clear()
                return True
        return False

    def _feed_frame(self, pcm: bytes) -> bool:
        v = rms16(pcm)
        if v > self.peak:
            self.peak = v
        if v >= self.rms:
            self._hot += 1
            if self._hot >= self.frames:
                self._fired = True
                logger.info("바지인 감지: RMS %.4f (문턱 %.4f) · 연속 %d조각",
                            v, self.rms, self._hot)
                return True
        else:
            # 연속이어야 한다. 띄엄띄엄 튀는 잡음은 말이 아니다.
            self._hot = 0
        return False

    def reset(self):
        self._hot = 0
        self._fired = False
        self.peak = 0.0
        self._pending.clear()


def confirm_speech(pcm: bytes, sample_rate: int = 16000) -> Optional[bool]:
    """정말 사람 목소리였는지 뒤늦게 확인한다(Silero VAD).

    ⚠ **판정의 1차 관문으로 쓰지 마라.** 잔향에도 True 를 준다(실측).
      이미 에너지 관문을 통과한 소리에 대해 "그래도 말은 맞나" 를 묻는 용도다.

    @return True/False. 판정할 수 없으면 None(라이브러리가 없거나 실패) —
        그때는 **에너지 판정을 그대로 믿는다**(모른다고 끼어들기를 취소하면
        사용자가 말을 걸었는데 아무 일도 안 일어난다).
    """
    try:
        import numpy as np
        from faster_whisper.vad import VadOptions, get_speech_timestamps
        a = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
        if len(a) < sample_rate // 10:
            return None
        return bool(get_speech_timestamps(a, VadOptions(), sampling_rate=sample_rate))
    except Exception as e:
        logger.debug("VAD 확인 실패(무시): %s", e)
        return None
