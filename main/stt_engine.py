# -*- coding: utf-8 -*-
"""로컬 음성 인식 — faster-whisper.

왜 만드는가
-----------
설계서 §2.3 은 STT 를 PC 로 옮기라고 한다. 그런데 이 레포의 기존 PC STT 는
`speech_recognition.recognize_google` 이라 **음성이 구글로 나간다**. 설계서 §2.2 는
FCM 을 웨이크 전용으로 둔 근거로 "업무 내용이 Google 을 경유하지 않음"을 명시했는데,
텍스트를 막아 놓고 음성을 전부 보내면 그 근거가 통째로 무너진다.

이 모듈은 그 모순을 없앤다. 3060 Ti 에서 로컬로 돌리므로 **아무것도 집 밖으로 나가지
않고**, 덤으로 인식 품질이 올라간다.

실측 (2026-08-20, RTX 3060 Ti · int8_float16 · 3.7초 발화 · SAPI 한국어 합성음)
------------------------------------------------------------------------------
    모델                지연      VRAM      도메인 어휘        숫자
    small             257ms    329 MiB   대체로 맞음      **틀림** (66, 플로트 31)
    medium            407ms   1046 MiB   맞음             맞음 (U16, 플로트32)
    large-v3          608ms   1936 MiB   NVRAM 실패       맞음
    distil-large-v3      —         —     **영어 전용**    해당 없음

→ 기본값은 **medium**. small 은 47% 빠르지만 **숫자를 틀린다**(`플로트 31` vs `32`).
  파라미터 diff 를 다루는 일에서 틀린 숫자는 답이 없는 것보다 나쁘다.
→ `distil-large-v3` 는 후보가 아니다. Distil-Whisper 는 영어 전용 증류라 한국어를 넣으면
  영어 잡음을 뱉는다(실측: "Enbram parameter table diffu help us"). 토크나이저에 `<|ko|>`
  토큰이 남아 있어 **설정만 보면 되는 것처럼 보이는 함정**이다.

⚠ 위 수치는 합성음(SAPI) 기준이라 **상한**이다. 실제 목소리·잡음에서는 전부 나빠지고,
  small 과 medium 의 격차는 더 벌어질 것으로 본다.

initial_prompt 가 전부다
------------------------
같은 medium 인데 프롬프트 하나로 이렇게 갈렸다:

    없음  "엔브렘 파라미터 테이블 디프"   "DC 링코비 쓰레쉬가 U-16에서"
    있음  "NVRAM 파라미터 테이블 디프"    "DcLinkOvThresh가 U16에서 플로트32로"

small 에서는 더 극적이다 — `DCLIN COVID-19` 가 `DcLinkOvThresh` 가 됐다.
그러므로 **어휘 목록을 유지하는 것이 모델을 키우는 것보다 싸고 효과가 크다.**
config `stt.vocabulary` 에 쓰던 말을 계속 보태라.

VRAM
----
8GB 카드에 상주 데스크톱 앱이 2.4~4.5GB 를 이미 쓴다(Discord·Steam·DWM…).
medium 이 1GB 를 더 쓰므로 음성 엔진 서버와 같은 GPU 에 함께 올릴 때 빠듯할 수 있다. 그래서
`stt.unload_after_sec` 로 **유휴 시 내려놓을 수 있게** 했다. 기본은 상주(0) —
내렸다 올리는 데 3초가 걸려 그동안 말을 못 알아듣는다.
"""
from __future__ import annotations

import logging
import os
import threading
import time
import wave
from typing import Any, Dict, List, Optional, Union

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "medium"
DEFAULT_COMPUTE = "int8_float16"
DEFAULT_LANGUAGE = "ko"

#: 프롬프트에 실을 수 있는 최대 길이(문자). Whisper 의 프롬프트 창은 224 토큰이고
#: 넘치면 **앞이 잘린다** — 조용히 잘리므로 여기서 먼저 자르고 그 사실을 로그로 남긴다.
MAX_PROMPT_CHARS = 400

#: 이보다 짧은 원본 PCM 은 발화가 아니다(16kHz 16-bit 모노 기준 = 100ms).
#: ⚠ 이 검사가 없으면 **깨진 입력이 "말이 없었다" 로 둔갑한다** — 실측으로 그랬다.
#:   16바이트짜리 쓰레기를 넣었더니 ok:True, text:"" 가 나왔고, 호출자는 사용자가
#:   조용했던 것과 오디오가 망가진 것을 구별할 방법이 없었다.
MIN_PCM_BYTES = 16000 * 2 // 10

# ─── 지어낸 발화를 막는 세 겹 (전부 실측으로 정했다) ────────────────────────
#
# 2026-08-20, 전이중 실험에서 **실제로 새어 나갔다**: 잔향밖에 없는 소리에서
# `'GSC 개루프'` 가 나와 대화에 들어갔다. 어휘 프롬프트의 낱말을 모델이 이어 쓴 것이다.
# 그때 no_speech 가 0.547 이라 당시 문턱 0.6 을 아슬아슬하게 밑돌아 통과했다.
#
#             RMS            no_speech      avg_logprob
#   실제 발화  0.082~0.089    0.007~0.025    -0.21 ~ -0.30
#   잔향       0.0007~0.0016  0.547~0.681    -0.93 ~ -1.13
#
# 세 축이 각각 50배 / 20배 / 3배 떨어져 있다. 하나만 쓰면 언젠가 그 축에서 겹치는
# 소리가 나오므로 셋을 모두 건다.

#: 발화 전체의 RMS 가 이보다 작으면 **모델을 부르지도 않는다**.
#: 잔향(0.0016)의 3배 위, 실제 발화(0.082)의 16배 아래.
MIN_SPEECH_RMS = 0.005

#: Whisper 가 "여긴 말이 없다" 고 보는 정도. 0.6 은 위 사고를 못 막았다.
NO_SPEECH_MAX = 0.4

#: Whisper 자신의 확신도. 환각은 로그확률이 눈에 띄게 나쁘다.
MIN_AVG_LOGPROB = -0.7


class SttEngine:
    """faster-whisper 한 벌. 스레드에서 여러 번 불려도 안전하다.

    `available` 이 False 면 라이브러리나 모델이 없다는 뜻이고, 그 경우 이 객체는
    **아무 일도 하지 않는다** — 호출자는 기존 경로로 폴백하면 된다. import 실패로
    앱이 죽는 일은 없다.
    """

    def __init__(self, config_getter=None):
        self._cfg_get = config_getter or (lambda: {})
        self._model = None
        self._model_key = None          # (name, device, compute) — 바뀌면 다시 만든다
        self._lock = threading.RLock()
        self._last_used = 0.0
        self._reaper: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._warned = False

    # ─── 설정 ────────────────────────────────────────────────────────────────

    def _cfg(self) -> Dict[str, Any]:
        try:
            return dict((self._cfg_get() or {}).get("stt") or {})
        except Exception:
            return {}

    @property
    def enabled(self) -> bool:
        c = self._cfg()
        v = c.get("enabled", True)
        # config 를 손으로 고치는 사람은 "false"/0/"끔" 을 적기도 한다.
        if isinstance(v, str):
            return v.strip().lower() not in ("false", "0", "no", "off", "끔", "꺼짐")
        return bool(v)

    @property
    def available(self) -> bool:
        """지금 이 엔진으로 인식할 수 있는가. 모델을 올려 보지는 않는다."""
        if not self.enabled:
            return False
        try:
            import faster_whisper  # noqa: F401
            return True
        except Exception:
            if not self._warned:
                self._warned = True
                logger.warning("faster-whisper 가 없어 로컬 STT 를 쓰지 않는다 "
                               "(pip install faster-whisper). 기존 인식 경로로 간다.")
            return False

    def _key(self):
        c = self._cfg()
        device = str(c.get("device") or "auto").lower()
        if device == "auto":
            device = "cuda" if self._cuda() else "cpu"
        compute = str(c.get("compute_type") or "").strip()
        if not compute:
            # ⚠ CPU 에서 int8_float16 은 지원되지 않아 ctranslate2 가 예외를 던진다.
            #   기기에 맞는 기본값을 여기서 고른다.
            compute = DEFAULT_COMPUTE if device == "cuda" else "int8"
        return (str(c.get("model") or DEFAULT_MODEL), device, compute)

    @staticmethod
    def _cuda() -> bool:
        try:
            import torch
            return bool(torch.cuda.is_available())
        except Exception:
            return False

    # ─── 어휘 ────────────────────────────────────────────────────────────────

    def prompt(self, extra: Optional[str] = None) -> Optional[str]:
        """`initial_prompt` 을 만든다.

        모델이 못 들어본 조어(제품명·레지스터 이름·약어)를 **미리 보여 주는 것**이
        이 프로젝트에서 가장 값싼 정확도 개선이다(모듈 docstring 의 실측 참고).
        """
        c = self._cfg()
        words: List[str] = []
        v = c.get("vocabulary")
        if isinstance(v, str):
            words = [w.strip() for w in v.split(",")]
        elif isinstance(v, (list, tuple)):
            words = [str(w).strip() for w in v]
        if extra:
            words.append(str(extra).strip())
        words = [w for w in words if w]
        if not words:
            return None
        text = ", ".join(words)
        if len(text) > MAX_PROMPT_CHARS:
            # 뒤를 자른다 — 앞쪽에 자주 쓰는 말을 두라는 뜻이기도 하다.
            logger.info("STT 어휘가 길어 %d자로 자른다(원본 %d자). "
                        "자주 쓰는 말을 앞에 두면 좋다.", MAX_PROMPT_CHARS, len(text))
            text = text[:MAX_PROMPT_CHARS].rsplit(",", 1)[0]
        return text

    # ─── 모델 ────────────────────────────────────────────────────────────────

    def warm(self) -> bool:
        """모델을 미리 올린다. 첫 발화가 400ms 더 걸리는 걸 막는다."""
        return self._ensure() is not None

    def _ensure(self):
        if not self.available:
            return None
        key = self._key()
        with self._lock:
            # 쓰기 직전에 사용 시각을 찍는다 — 다시 올린 모델이 옛 _last_used 를 들고 있으면
            # 정리 스레드가 방금 올린 것을 바로 내렸다(감사).
            self._last_used = time.time()
            if self._model is not None and self._model_key == key:
                return self._model
            # 설정이 바뀌었으면 옛 모델을 버린다. 안 그러면 model 을 바꿔도
            # 재시작 전까지 옛 모델이 계속 답한다.
            if self._model is not None:
                self._drop()
            name, device, compute = key
            t0 = time.perf_counter()
            try:
                from faster_whisper import WhisperModel
                self._model = WhisperModel(name, device=device, compute_type=compute)
                self._model_key = key
            except Exception as e:
                logger.error("STT 모델을 못 올렸다(%s/%s/%s): %s", name, device, compute, e)
                # cuda 로 실패했으면 cpu 로 한 번 더 — 없는 것보다 느린 게 낫다.
                if device == "cuda":
                    try:
                        from faster_whisper import WhisperModel
                        self._model = WhisperModel(name, device="cpu", compute_type="int8")
                        self._model_key = (name, "cpu", "int8")
                        logger.warning("STT 를 CPU 로 돌린다 — 느리다. GPU 설정을 확인하라.")
                    except Exception as e2:
                        logger.error("STT CPU 폴백도 실패: %s", e2)
                        self._model = None
                        return None
                else:
                    self._model = None
                    return None
            logger.info("STT 모델 준비: %s (%s/%s) %.1fs",
                        self._model_key[0], self._model_key[1], self._model_key[2],
                        time.perf_counter() - t0)
            self._start_reaper()
            return self._model

    def _drop(self):
        self._model = None
        self._model_key = None
        try:
            import gc
            gc.collect()
        except Exception:
            pass

    def unload(self):
        """VRAM 을 돌려준다. 다음 인식에서 다시 올라간다(3초쯤 걸린다)."""
        with self._lock:
            if self._model is not None:
                logger.info("STT 모델을 내려놓는다(유휴).")
                self._drop()

    def _start_reaper(self):
        """유휴 시 모델을 내려놓는 감시 스레드.

        기본은 끔(0). 같은 GPU 의 다른 작업(음성 엔진 서버 등)과 VRAM 을 다툴 때만 켜라 —
        내렸다 올리는 3초 동안은 **말을 걸어도 못 알아듣는다.**
        """
        try:
            idle = float(self._cfg().get("unload_after_sec") or 0)
        except Exception:
            idle = 0
        if idle <= 0 or (self._reaper and self._reaper.is_alive()):
            return

        def loop():
            while not self._stop.wait(5.0):
                try:
                    idle_now = float(self._cfg().get("unload_after_sec") or 0)
                except Exception:
                    idle_now = 0
                if idle_now <= 0:
                    continue
                with self._lock:
                    if self._model is not None and self._last_used and \
                            (time.time() - self._last_used) > idle_now:
                        self.unload()

        self._reaper = threading.Thread(target=loop, name="stt-reaper", daemon=True)
        self._reaper.start()

    def close(self):
        self._stop.set()
        self.unload()

    # ─── 인식 ────────────────────────────────────────────────────────────────

    def transcribe(
        self,
        audio: Union[str, bytes, bytearray, "os.PathLike"],
        *,
        language: Optional[str] = None,
        extra_vocabulary: Optional[str] = None,
        sample_rate: int = 16000,
    ) -> Dict[str, Any]:
        """음성 → 글자.

        @param audio 파일 경로, WAV 바이트, 또는 **16kHz 모노 16-bit PCM 원본 바이트**.
            폰이 보내는 것이 마지막 형태다(설계서 §10 이 짚은 대로 `VOICE_COMMUNICATION`
            소스가 16kHz 모노 고정이고, Whisper 도 16k 로 리샘플하므로 그 사이에
            코덱을 끼울 이유가 없다).
        @return `{ok, text, ms, model, language}`. 실패해도 예외를 올리지 않는다 —
            호출자는 대개 통화 한복판이라 여기서 던지면 턴이 통째로 사라진다.
            ⚠ `ok:True, text:""` 는 **"들었는데 말이 없었다"** 는 뜻이다.
              입력이 음성이 아니면 `ok:False` 다. 둘을 섞지 마라.
        """
        t0 = time.perf_counter()
        with self._lock:
            model = self._ensure()
            # 이름은 지금 잡아 둔다 — 정리 스레드가 중간에 내리면 _model_key 가 None 이 된다.
            mname = self._model_key[0] if self._model_key else None
        if model is None:
            return {"ok": False, "text": "", "error": "로컬 STT 를 쓸 수 없다",
                    "ms": 0, "model": None}

        try:
            data = self._as_input(audio, sample_rate)
        except Exception as e:
            return {"ok": False, "text": "", "error": "음성을 읽지 못했다: %s" % e,
                    "ms": 0, "model": mname}
        if data is None:
            # 발화라고 볼 수 없는 입력. **빈 결과를 성공으로 돌려주지 않는다** —
            # "아무 말도 안 했다" 와 "오디오가 깨졌다" 는 다른 사건이고,
            # 호출자가 할 일도 다르다(다시 말한다 vs 연결을 확인한다).
            return {"ok": False, "text": "", "error": "음성이라고 볼 수 없는 입력이다",
                    "ms": 0, "model": mname}

        # 첫 번째 그물 — 소리 크기. 모델을 부르기 **전에** 판정하므로 공짜다.
        try:
            import numpy as np
            arr = data if not isinstance(data, str) else None
            if arr is not None and getattr(arr, "size", 0) > 0:
                rms = float(np.sqrt((arr.astype("float32") ** 2).mean()))
                floor = float(self._cfg().get("min_rms") or MIN_SPEECH_RMS)
                if rms < floor:
                    return {"ok": True, "text": "", "quiet": True, "rms": round(rms, 5),
                            "ms": int((time.perf_counter() - t0) * 1000),
                            "model": mname,
                            "language": str(self._cfg().get("language") or DEFAULT_LANGUAGE)}
        except Exception:
            pass          # 못 재면 그냥 모델에 맡긴다

        lang = language or str(self._cfg().get("language") or DEFAULT_LANGUAGE)
        try:
            with self._lock:
                segments, info = model.transcribe(
                    data,
                    language=lang,
                    # beam_size 1 이면 5 보다 2배 가까이 빠르고, 이 용도에서 품질 차이는
                    # 실측상 거의 없었다. 대화는 짧고 문맥이 강하기 때문이다.
                    beam_size=1,
                    # ⚠ 반드시 켠다. 끄면 **무음에 프롬프트가 그대로 받아적힌다** —
                    #   1초 무음에 'GSC 개루프, 웨어 레벨링' 이 나왔다(실측).
                    #   PTT 를 눌렀다 말을 안 하면 MIVIS 가 **하지도 않은 명령**을 받는다.
                    #   "턴 경계는 우리가 아니 VAD 가 또 자를 필요 없다" 고 생각했는데
                    #   재보니 **실제 발화는 글자 하나 안 바뀌고**(지연도 ±5ms) 무음만
                    #   사라졌다. 덤으로 무음 처리가 2901ms → 136ms 가 됐다.
                    vad_filter=bool(self._cfg().get("vad_filter", True)),
                    initial_prompt=self.prompt(extra_vocabulary),
                    condition_on_previous_text=False,
                )
                # 두 번째·세 번째 그물. VAD 가 못 걸러 낸 구간을 여기서 버린다 —
                # 지어낸 사용자 발화는 이 시스템에서 가장 나쁜 실패다(MIVIS 가 하지도
                # 않은 명령을 받는다). 그래서 확신도 두 가지를 함께 본다.
                kept = []
                for x in segments:
                    nsp = getattr(x, "no_speech_prob", 0.0)
                    lp = getattr(x, "avg_logprob", 0.0)
                    if nsp > NO_SPEECH_MAX or lp < MIN_AVG_LOGPROB:
                        logger.info("환각으로 보고 버린다: no_speech=%.3f logprob=%.3f %r",
                                    nsp, lp, (x.text or "").strip()[:40])
                        continue
                    kept.append(x)
                text = "".join(x.text for x in kept).strip()
                text = self._drop_prompt_echo(text, extra_vocabulary)
                self._last_used = time.time()
            return {
                "ok": True,
                "text": text,
                "ms": int((time.perf_counter() - t0) * 1000),
                "model": mname,
                "language": getattr(info, "language", lang),
            }
        except Exception as e:
            logger.error("STT 실패: %s", e, exc_info=True)
            return {"ok": False, "text": "", "error": str(e),
                    "ms": int((time.perf_counter() - t0) * 1000),
                    "model": mname}

    def _drop_prompt_echo(self, text: str, extra: Optional[str]) -> str:
        """받아적은 것이 사실은 **내가 준 어휘 목록**이면 버린다.

        마지막 그물이다. Whisper 는 들을 것이 없으면 initial_prompt 를 이어 쓰는 성질이
        있어서, 그 결과가 그대로 사용자 발화로 둔갑한다. 어휘 목록에만 있는 낱말로
        이루어진 결과는 사람이 한 말일 리 없다 — 사람은 쉼표로 단어를 나열하지 않는다.
        """
        if not text:
            return text
        prompt = self.prompt(extra)
        if not prompt:
            return text
        words = {w.strip() for w in prompt.split(",") if w.strip()}
        parts = [p.strip(" .,").strip() for p in text.replace("、", ",").split(",")]
        parts = [p for p in parts if p]
        if len(parts) >= 2 and all(p in words for p in parts):
            logger.warning("STT 결과가 어휘 프롬프트의 메아리라 버린다: %r", text[:60])
            return ""
        return text

    @staticmethod
    def _as_input(audio, sample_rate: int):
        """faster-whisper 가 먹을 수 있는 형태로 바꾼다.

        ⚠ 원본 PCM 을 그대로 넘기면 안 된다 — faster-whisper 는 bytes 를 **파일로**
          해석하려 든다. numpy float32 [-1,1] 로 바꿔 넘겨야 한다.
        """
        if isinstance(audio, (str, os.PathLike)):
            return str(audio)
        if not isinstance(audio, (bytes, bytearray)):
            return audio                       # ndarray 등은 그대로

        raw = bytes(audio)
        if raw[:4] == b"RIFF":                 # WAV 면 헤더에서 규격을 읽는다
            import io as _io
            with wave.open(_io.BytesIO(raw)) as w:
                if w.getsampwidth() != 2 or w.getnchannels() != 1:
                    # 흔치 않은 경우다. 파일로 넘겨 faster-whisper 가 처리하게 둔다.
                    return _io.BytesIO(raw)
                frames = w.readframes(w.getnframes())
                sample_rate = w.getframerate()
            raw = frames

        # 길이로 먼저 거른다. 홀수 바이트면 16-bit PCM 이 아니고, 100ms 도 안 되면
        # 사람이 한 말이 아니다.
        if len(raw) < MIN_PCM_BYTES or len(raw) % 2 != 0:
            return None

        import numpy as np
        pcm = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        if sample_rate != 16000:
            # 선형 보간 리샘플. 품질을 따질 자리가 아니다 — 16k 로만 오게 돼 있고,
            # 다른 값이 왔다면 그건 어딘가 잘못된 것이라 소리라도 나게 해 둔다.
            logger.warning("STT 입력이 %dHz 다 — 16kHz 로 맞춰 보낸다.", sample_rate)
            n = int(len(pcm) * 16000 / float(sample_rate))
            if n > 0:
                pcm = np.interp(np.linspace(0, len(pcm) - 1, n),
                                np.arange(len(pcm)), pcm).astype(np.float32)
        return pcm
