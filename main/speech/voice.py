"""
음성 인식 및 음성 합성 모듈
"""
import threading
import time
from typing import Callable, List, Optional
import logging

from .speech_text import clean_for_speech

logger = logging.getLogger(__name__)

# 립싱크 엔벨로프 창 길이(ms). 엔벨로프 생성과 재생 위치 인덱싱이
# **같은 값**을 써야 입이 어긋나지 않는다.
WIN_MS = 25


def _detect_lang(s: str) -> str:
    """TTS 언어 감지 (우선순위: 가나 → 한글 → 한자).
    - 가나(ひらがな/カタカナ)가 있으면 ja: 한국어엔 가나가 없으므로, 일본어 문장에 한국어
      단어가 조금 섞여도 일본어로 본다(예: '인공지능은、人間の…' → ja). 이게 없으면 일본어가
      한국어 엔진으로 처리돼 발음이 안 됨.
    - 가나 없이 한글이면 ko(한자 섞여도 — 한국어+한자가 zh 로 새어 Chinese g2pw 받다 죽는 것 방지).
    - 가나·한글 모두 없고 한자만이면 zh."""
    if any((0x3040 <= ord(c) <= 0x309F) or (0x30A0 <= ord(c) <= 0x30FF) for c in s):
        return "ja"
    if any(0xAC00 <= ord(c) <= 0xD7A3 for c in s):       # 한글 음절
        return "ko"
    if any(0x4E00 <= ord(c) <= 0x9FFF for c in s):       # CJK 한자(가나·한글 없음)
        return "zh"
    return "ko"


# 문장 끝 부호(한/영/일/중 공통). 이 부호 뒤에서 문장을 나눈다.
_SENT_END = ".!?…。！？\n"


def _count_words(s: str) -> int:
    """대략적 단어 수. 공백 토큰 + CJK 글자수(공백이 없는 한/중/일 대비)의 절충.
    공백으로 나뉜 토큰이 있으면 그 개수, CJK 위주로 공백이 거의 없으면 글자수/2 정도로 본다."""
    toks = [t for t in s.split() if t.strip()]
    cjk = sum(1 for c in s if 0x3040 <= ord(c) <= 0x9FFF or 0xAC00 <= ord(c) <= 0xD7A3)
    # 공백 토큰 수와 'CJK 글자수/3' 중 큰 값 — 둘 다 너무 짧으면 짧은 문장으로 본다.
    return max(len(toks), cjk // 3)


def split_into_chunks(text: str, min_words: int = 6) -> List[str]:
    """텍스트를 문장 단위로 끊되, 단어가 너무 적은(min_words 미만) 문장은 다음 문장과
    합쳐 한 덩어리로 만든다. 합성기에 이미 적절히 묶인 덩어리를 넘겨 조각 수를 줄이고
    조각 사이 빈 텀을 없애기 위함.

    Returns:
        합성 단위 문자열 리스트(각각 1개 이상의 문장). 빈 입력이면 빈 리스트.
    """
    text = (text or "").strip()
    if not text:
        return []

    # 1) 문장 끝 부호를 경계로 분할(부호는 앞 문장에 붙여 유지).
    sentences: List[str] = []
    buf = []
    for ch in text:
        buf.append(ch)
        if ch in _SENT_END:
            s = "".join(buf).strip()
            if s:
                sentences.append(s)
            buf = []
    tail = "".join(buf).strip()
    if tail:
        sentences.append(tail)
    if not sentences:
        return []

    # 2) 짧은 문장을 인접 문장과 병합. 누적 덩어리가 min_words 를 넘으면 확정.
    chunks: List[str] = []
    cur = ""
    for s in sentences:
        cur = (cur + " " + s).strip() if cur else s
        if _count_words(cur) >= min_words:
            chunks.append(cur)
            cur = ""
    if cur:
        # 마지막 자투리가 너무 짧으면 직전 덩어리에 흡수(혼자 떨어지면 텀이 생김).
        if chunks and _count_words(cur) < min_words:
            chunks[-1] = chunks[-1] + " " + cur
        else:
            chunks.append(cur)
    return chunks















class VoiceRecognition:
    """음성 인식 (Speech-to-Text)"""
    
    def __init__(self, language: str = "ko-KR"):
        """language: 인식 언어 코드(config 의 voice.language). 예: ko-KR, ja-JP, en-US.

        예전엔 이 인자가 없어 recognize_google 호출부에 'ko-KR' 이 박혀 있었다 —
        설정 화면의 '음성 언어' 는 저장만 되고 아무도 읽지 않는 죽은 스위치였다.
        """
        self.language = (language or "ko-KR").strip() or "ko-KR"
        self.is_listening = False
        self.callback: Optional[Callable[[str], None]] = None
        self._recognition_thread: Optional[threading.Thread] = None
        # True 를 돌려주면 듣지 않는다 — 이 PC 스피커로 TTS 가 나가는 동안(app 이 꽂는다).
        # 예전엔 재생 여부를 안 봐서 스피커 소리를 다시 알아들을 수 있었다(감사).
        self.should_pause: Optional[Callable[[], bool]] = None
        self._gen = 0                       # 켤 때마다 올린다 — 옛 루프가 스스로 빠지게
        
    def initialize(self) -> bool:
        """음성 인식 초기화"""
        try:
            import speech_recognition as sr
            self.recognizer = sr.Recognizer()
            self.microphone = sr.Microphone()
            
            # 마이크 캘리브레이션
            logger.info("마이크 캘리브레이션 중...")
            with self.microphone as source:
                self.recognizer.adjust_for_ambient_noise(source, duration=1)
            logger.info("음성 인식 초기화 완료")
            return True
        except ImportError:
            logger.error("speech_recognition 라이브러리가 설치되지 않았습니다.")
            logger.error("pip install SpeechRecognition pyaudio")
            return False
        except Exception as e:
            logger.error(f"음성 인식 초기화 실패: {e}")
            return False
    
    def set_callback(self, callback: Callable[[str], None]):
        """음성 인식 결과 콜백 설정"""
        self.callback = callback
    
    def start_listening(self) -> bool:
        """음성 인식 시작"""
        if self.is_listening:
            return False
        
        if not hasattr(self, 'recognizer'):
            if not self.initialize():
                return False
        
        self.is_listening = True
        self._gen += 1
        # 끄고 바로 켜면 옛 루프가 아직 listen() 안에 있다 — 새 루프가 그 끝을 기다린 뒤 마이크를 잡는다.
        # 예전엔 두 루프가 같은 마이크를 다퉜다(감사). 기다림은 새 스레드에서 해 GUI 를 막지 않는다.
        prev = self._recognition_thread
        self._recognition_thread = threading.Thread(target=self._listen_loop, args=(self._gen, prev),
                                                    daemon=True)
        self._recognition_thread.start()
        logger.info("음성 인식 시작")
        return True
    
    def stop_listening(self):
        """음성 인식 중지"""
        self.is_listening = False
        self._gen += 1
        logger.info("음성 인식 중지")
    
    def _paused(self) -> bool:
        try:
            return bool(self.should_pause and self.should_pause())
        except Exception:
            return False

    def _listen_loop(self, gen: int = 0, prev: Optional[threading.Thread] = None):
        """음성 인식 루프"""
        import speech_recognition as sr

        if prev is not None and prev.is_alive():
            prev.join(timeout=15)
        # 배경 소음 보정은 initialize() 에서 한 번(1초) 하고, 그 뒤로는 recognizer 의 동적 문턱이 따라간다.
        # 예전엔 반복마다 0.5초씩 다시 보정해, 그 0.5초에 말을 시작하면 그 목소리가 소음으로 잡혀
        # 문턱이 오르고 발화를 놓쳤다(감사).
        self.recognizer.dynamic_energy_threshold = True
        while self.is_listening and gen == self._gen:
            if self._paused():
                time.sleep(0.2)
                continue
            try:
                with self.microphone as source:
                    logger.debug("음성 대기 중...")
                    audio = self.recognizer.listen(source, timeout=1, phrase_time_limit=5)
                if self._paused() or gen != self._gen:
                    continue            # 듣는 사이 스피커 재생이 시작됐다 — 제 목소리일 수 있어 버린다

                try:
                    # Google Speech Recognition 사용
                    text = self.recognizer.recognize_google(audio, language=self.language)
                    logger.info(f"음성 인식 결과: {text}")
                    
                    if self.callback:
                        self.callback(text)
                except sr.UnknownValueError:
                    logger.debug("음성을 인식할 수 없습니다.")
                except sr.RequestError as e:
                    logger.error(f"음성 인식 서비스 오류: {e}")
                    
            except sr.WaitTimeoutError:
                continue
            except Exception as e:
                logger.error(f"음성 인식 오류: {e}")
                if self.is_listening:
                    time.sleep(0.5)
    
    def listen_once(self) -> Optional[str]:
        """한 번만 음성 인식 (동기)"""
        if not hasattr(self, 'recognizer'):
            if not self.initialize():
                return None
        
        try:
            import speech_recognition as sr
            with self.microphone as source:
                self.recognizer.adjust_for_ambient_noise(source, duration=0.5)
                logger.debug("음성 대기 중...")
                audio = self.recognizer.listen(source, timeout=5, phrase_time_limit=10)
            
            text = self.recognizer.recognize_google(audio, language=self.language)
            logger.info(f"음성 인식 결과: {text}")
            return text
        except sr.UnknownValueError:
            logger.debug("음성을 인식할 수 없습니다.")
            return None
        except sr.RequestError as e:
            logger.error(f"음성 인식 서비스 오류: {e}")
            return None
        except Exception as e:
            logger.error(f"음성 인식 오류: {e}")
            return None


class AudioSink:
    """합성된 WAV 가 나갈 곳 — 발화의 '어디로' 를 '무엇을' 에서 떼어낸다.

    왜 필요한가
    ----------
    예전엔 VoiceSynthesis 가 합성과 재생을 한 몸으로 했고, 재생은 언제나 이 PC 의
    pygame 이었다. 전화 채널이 붙으면 **같은 합성 결과가 폰으로** 나가야 한다.

    락이 여기 있는 이유
    -------------------
    직렬화 락을 VoiceSynthesis 인스턴스에 두면(예전 `_tts_lock`), 통화 발화가 데스크톱
    발화가 끝나길 기다리며 줄을 선다 — **서로 다른 장치인데도**. 락은 "같은 스피커에
    두 소리가 겹치지 않게" 하려는 것이므로 스피커(=sink)가 소유해야 맞다.
    """

    def __init__(self, name: str = "sink"):
        self.name = name
        self.lock = threading.Lock()          # 이 출구에 한 번에 하나만
        self._interrupt = threading.Event()   # set 되면 진행 중 재생 중단 (barge-in)

    def interrupt(self):
        """이 출구의 진행 중 재생을 중단(barge-in)."""
        self._interrupt.set()

    def begin(self):
        """새 발화 시작 — 이전 중단 신호를 지운다. `_speak_sync` 가 락 안에서 부른다."""
        self._interrupt.clear()

    def aborted(self) -> bool:
        return self._interrupt.is_set()

    def play(self, wav: bytes) -> bool:
        raise NotImplementedError

    def stop(self):
        """자원 정리(종료 시)."""


class LocalSpeakerSink(AudioSink):
    """이 PC 스피커. 예전 `_speak_engine` 의 재생부를 그대로 옮겨 왔다."""

    def __init__(self, name: str = "local"):
        super().__init__(name)
        # 재생 레벨을 내보낼 곳(VoiceSynthesis._emit_level). 이 PC 스피커만 단다 — 통화 레그의 소리는
        # 이 PC 의 오디오 패널·덕킹·립싱크와 상관없다.
        self.level_cb = None
        self.playing = False      # 지금 이 스피커로 소리가 나가는가 — 데스크톱 STT 가 그동안 듣지 않는다

    def _level(self, v: float, force: bool = False):
        cb = self.level_cb
        if cb is not None:
            cb(v, force)

    @staticmethod
    def _envelope(wav: bytes, win_ms: int):
        """WAV 바이트 → 창 단위 레벨 배열. PCM 이 아니거나 읽지 못하면 None(레벨 없이 재생만)."""
        import io
        import wave
        try:
            import numpy as np
            with wave.open(io.BytesIO(wav), "rb") as w:
                sr, ch, width = w.getframerate(), w.getnchannels(), w.getsampwidth()
                frames = w.readframes(w.getnframes())
            dtype = {1: np.uint8, 2: np.int16, 4: np.int32}.get(width)
            if dtype is None:
                return None
            a = np.frombuffer(frames, dtype=dtype).astype(np.float32)
            if width == 1:
                a -= 128.0
            if ch > 1:
                a = a[: a.size - a.size % ch].reshape(-1, ch)
            return VoiceSynthesis._rms_envelope(a, sr, win_ms)
        except Exception:
            return None

    def play(self, wav: bytes) -> bool:
        import os
        import tempfile

        try:
            import pygame
            pygame_available = True
        except ImportError:
            pygame_available = False
            logger.warning("pygame이 설치되지 않았습니다. Windows 기본 오디오를 사용합니다.")

        if self.aborted():
            return False

        # 임시 파일로 저장
        with tempfile.NamedTemporaryFile(suffix='.wav', delete=False) as tmp_file:
            tmp_file.write(wav)
            tmp_path = tmp_file.name

        logger.debug("오디오 파일 저장 완료: %s (%d bytes)", tmp_path, len(wav))

        self.playing = True
        try:
            if pygame_available:
                # 재생 레벨(오디오 패널 '재생 중'·웹 소리 덕킹·Live2D 립싱크) — 창 단위 RMS 를 미리 구해
                # 재생 위치(get_pos, ms)로 찾아 보낸다. 엔진을 외부 서버로 빼면서 이 송신이 통째로 빠져
                # 오디오 패널은 늘 '대기', 덕킹·립싱크는 멈춰 있었다(감사).
                win_ms = 25
                env = self._envelope(wav, win_ms) if self.level_cb is not None else None
                pygame.mixer.init()
                pygame.mixer.music.load(tmp_path)
                pygame.mixer.music.play()
                # 예전엔 get_busy() 만 봤다. interrupt() 가 mixer.music.stop() 을 불러
                # 루프가 풀리긴 했지만, 중단 신호(Event) 자체는 아무도 읽지 않는
                # 죽은 값이었다. 여기서 함께 본다 — stop() 이 실패해도 빠져나온다.
                while pygame.mixer.music.get_busy():
                    if self.aborted():
                        try:
                            pygame.mixer.music.stop()
                        except Exception:
                            pass
                        break
                    if env:
                        pos = pygame.mixer.music.get_pos()
                        if pos >= 0:
                            self._level(env[min(len(env) - 1, pos // win_ms)])
                    pygame.time.wait(20 if env else 100)
                pygame.mixer.quit()
            else:
                import platform
                import subprocess
                if platform.system() == "Windows":
                    import winsound
                    winsound.PlaySound(tmp_path, winsound.SND_FILENAME)
                else:
                    subprocess.run(["aplay", tmp_path], check=False)
        finally:
            self.playing = False
            # 끝나거나 끊기면 0 을 강제로 — 안 보내면 입이 열린 채, 패널은 '재생 중'인 채 얼어붙는다.
            self._level(0.0, True)
            try:
                os.unlink(tmp_path)
            except Exception:
                pass
        return not self.aborted()

    def interrupt(self):
        super().interrupt()
        # 재생 루프가 다음 틱에 깨는 것보다 먼저 소리를 끊는다(체감 지연 제거).
        try:
            import pygame
            if pygame.mixer.get_init():
                pygame.mixer.music.stop()
        except Exception:
            pass

    def stop(self):
        try:
            import pygame
            if pygame.mixer.get_init():
                pygame.mixer.music.stop()
                pygame.mixer.quit()
        except Exception:
            pass


class CallSink(AudioSink):
    """통화 레그 — 재생하지 않고 WAV 조각을 콜백으로 넘긴다.

    이 PC 에서는 **소리가 나지 않는다**. 게이트웨이가 콜백으로 받은 조각을 순서 번호와
    함께 스트림으로 내보내고, 폰이 이어 붙여 재생한다.
    """

    def __init__(self, name: str, on_chunk):
        super().__init__(name)
        self._on_chunk = on_chunk
        self._seq = 0

    def play(self, wav: bytes) -> bool:
        if self.aborted():
            return False
        self._seq += 1
        try:
            self._on_chunk(self._seq, wav)
        except Exception as e:
            logger.error("통화 오디오 전달 실패(%s, seq=%d): %s", self.name, self._seq, e)
            return False
        return True


class VoiceSynthesis:
    """음성 합성 (Text-to-Speech)"""
    
    def __init__(self, api_url: Optional[str] = None,
                 use_api_server: bool = True):
        """
        합성은 **외부 엔진 서버**가 한다(HTTP). 이 클래스는 문장을 덩어리로 나누고,
        받은 WAV 를 재생하고, 재생 레벨을 올려 보내는 일만 한다.

        예전에는 GPT-SoVITS 라이브러리를 이 프로세스에 직접 올리는 경로가 함께 있었다.
        가중치 로드로 기동이 수십 초 늘고 VRAM 을 상시 물었으며, 학습·가중치 교체까지
        여기 얽혀 있었다. 엔진을 바깥으로 빼면서 전부 걷어냈다.

        Args:
            api_url: 엔진 서버 주소. 기본 http://localhost:9880/tts
                (서버를 다른 기계로 옮기면 이 값만 바꾸면 된다.)
            use_api_server: False 면 합성하지 않는다(무음). 설정에서 끌 수 있게 남긴다.
        """
        self.is_speaking = False
        self._api_url = api_url or "http://localhost:9880/tts"
        self._use_api_server = bool(use_api_server)
        self._pygame_initialized = False

        # ── 재생 레벨 콜백 (FR-AUD-03 / FR-STG-04) ──
        # 이 클래스는 GUI 를 모른다(순환 참조 방지). app.py 가 콜백을 꽂아 렌더러로 넘긴다.
        # 값은 0~1. 재생이 끝나거나 끊기면 0 을 한 번 보낸다 — 안 보내면 입이 열린 채 얼어붙는다.
        self._level_cb = None
        self._level_last = -1.0
        self._level_at = 0.0
        # 재생 출구. 기본은 이 PC 스피커 — sink 를 넘기지 않는 호출자는 예전과 똑같이 동작한다.
        # 직렬화 락과 중단 신호는 **sink 가** 들고 있다(AudioSink 주석 참조): 인스턴스에 두면
        # 통화 발화가 데스크톱 발화 뒤에 줄을 선다.
        self.local_sink = LocalSpeakerSink("local")
        self.local_sink.level_cb = self._emit_level
        self._sinks = {"local": self.local_sink}   # interrupt_all 용 등록부
        # lazy/백그라운드 initialize 지원: speak() 가 이 이벤트로 완료 대기
        self._ready_event = threading.Event()
        self._ready_result: Optional[bool] = None
        self._init_started = False

        # 무음 알림(고품질 음성을 못 쓸 때). 세션당 한 번만 띄운다.
        self._silent_cb = None
        self._silent_notified = False
        # 엔진 서버가 실제로 응답했는가. None = 아직 모름 / 서버 모드가 아님.
        # 부팅 화면의 '음성 엔진' 단계가 이 값을 완료/실패 판정에 쓴다.
        self.api_ready = None

    def initialize(self) -> bool:
        """음성 합성 초기화.

        합성은 **전부 외부 엔진 서버가 한다**(HTTP). 예전에는 GPT-SoVITS 라이브러리를
        이 프로세스에 직접 올리는 경로가 함께 있었는데, 가중치 로드로 기동이 수십 초
        늘고 VRAM 을 상시 물고 있었다. 지금은 서버가 준비될 때까지 기다리기만 한다 —
        기다리지 않으면 첫 발화만 서버 기동을 앞질러 무음이 된다(실측).
        """
        self._init_started = True
        try:
            if not self._api_url:
                result = self._silent("TTS 서버 주소(tts.api_url)가 설정되지 않았습니다")
            else:
                logger.info("TTS를 엔진 서버에 위임합니다: %s", self._api_url)
                # ⚠ 반환값을 버리지 말 것. 서버가 끝내 응답하지 않아도 여기는 True 를
                #   유지한다(늦게 뜬 서버로도 다음 발화부터 정상 동작해야 하므로).
                #   하지만 **응답을 받았는지 아닌지는 별개의 사실**이고, 부팅 화면이
                #   그걸 알아야 한다 — 안 그러면 서버가 없는데 '음성 엔진 완료'로 보고된다.
                self.api_ready = self._wait_api_server()
                result = True
            self._ready_result = result
            return result
        finally:
            # 백그라운드에서 initialize 가 끝나길 기다리는 speak() 호출을 해제
            self._ready_event.set()

    # ─── 무음 처리 ──────────────────────────────────────────────────────────
    # 예전엔 GPT-SoVITS 를 못 쓰면 pyttsx3(Windows SAPI)로 떨어졌다. 두 가지가 나빴다:
    #   ① 기계음이 캐릭터 목소리 자리를 대신해 몰입을 깬다.
    #   ② 폴백이 조용해서 "고품질 음성이 안 떴다" 는 사실 자체가 묻힌다 — 소리는 나니까.
    # 이제 소리를 내지 않고, 이유를 **세션에 한 번만** 화면으로 알린다.

    def set_silent_callback(self, cb):
        """음성이 불가능해졌을 때 사용자에게 알릴 콜백(app.py 가 채팅으로 연결)."""
        self._silent_cb = cb

    def _notify_silent_once(self, reason: str):
        """무음 사유를 세션당 한 번만 알린다(매번 띄우면 성가시다)."""
        if self._silent_notified or not self._silent_cb:
            return
        self._silent_notified = True
        try:
            self._silent_cb(reason)
        except Exception as e:
            logger.debug("무음 알림 실패: %s", e)

    def _silent(self, reason: str) -> bool:
        """음성을 포기하고 무음으로 진행. 항상 False 를 돌려준다."""
        logger.warning("음성 합성 불가 — 무음으로 진행: %s", reason)
        self._notify_silent_once(reason)
        return False

    def _api_base(self) -> str:
        """`/health` 등을 붙일 서버 베이스 URL. `_api_url` 은 `/tts` 로 끝날 수 있다."""
        base = (self._api_url or "").rstrip("/")
        if base.endswith("/tts"):
            base = base[: -len("/tts")]
        return base

    def _wait_api_server(self, timeout: float = 90.0) -> bool:
        """API 서버가 응답할 때까지 대기.

        외부 엔진 서버는 모델 로드+웜업에 십수 초가 걸린다. 기다리지 않으면
        **첫 발화만 서버 기동을 앞질러** ConnectionError 로 무음이 된다
        (실측: 서버 준비 1초 전에 요청이 나갔다).

        이 함수는 백그라운드 초기화 스레드에서 돌고, `speak()` 는 `_ready_event`
        를 기다리므로 UI 기동을 막지 않으면서 첫 발화만 자연스럽게 늦춘다.
        타임아웃되어도 True 경로를 유지한다 — 서버가 늦게 떠도 다음 발화부터
        정상 동작하고, 그동안의 발화만 소리 없이 지나간다.
        """
        import time as _t
        import urllib.request

        url = self._api_base() + "/health"
        deadline = _t.time() + timeout
        while _t.time() < deadline:
            try:
                with urllib.request.urlopen(url, timeout=2) as r:
                    if r.status == 200:
                        logger.info("TTS API 서버 준비 확인: %s", url)
                        return True
            except Exception:
                pass
            _t.sleep(1.0)
        logger.warning("TTS API 서버가 %.0f초 내에 응답하지 않음 — 첫 발화가 폴백될 수 있음",
                       timeout)
        return False

    









    def set_level_callback(self, callback):
        """재생 중 오디오 레벨(0~1) 콜백. VoiceRecognition.set_callback 과 같은 방식이다.

        호출은 **TTS 재생 스레드**에서 일어난다. 콜백에서 예외가 나면 재생 루프가 죽으므로
        내부에서 전부 삼킨다. 초당 수십 회 호출되니 콜백은 가벼워야 한다."""
        self._level_cb = callback

    def _emit_level(self, v: float, force: bool = False):
        """레벨 전송 — 40ms 쓰로틀 + 값이 거의 같으면 생략.
        10ms 재생 틱에서 그대로 보내면 초당 100건이 WS 로 나가 렌더러가 밀린다."""
        cb = self._level_cb
        if cb is None:
            return
        try:
            v = 0.0 if v is None else max(0.0, min(1.0, float(v)))
            now = time.time()
            if not force:
                if (now - self._level_at) < 0.04:
                    return
                if abs(v - self._level_last) < 0.02:
                    return
            self._level_at = now
            self._level_last = v
            cb(v)
        except Exception:
            pass          # 재생 스레드를 절대 죽이지 않는다

    @staticmethod
    def _rms_envelope(audio, sr: int, win_ms: int = 25):
        """프래그먼트 → 창 단위 RMS 배열(0~1 정규화). 실패하면 None.

        시간 인덱싱을 쓰므로 창 길이(ms)만 알면 pygame 의 get_pos()(ms)로 바로 찾을 수 있다
        — 샘플 수로 인덱싱하면 frag_sr 이 mixer 주파수와 다를 때 립싱크가 어긋난다."""
        try:
            import numpy as np
            a = np.asarray(audio, dtype=np.float32)
            if a.ndim > 1:
                a = a.mean(axis=1)
            if a.size == 0 or sr <= 0:
                return None
            # int16 로 들어오면 -1~1 로 맞춘다
            peak = float(np.max(np.abs(a))) or 1.0
            if peak > 1.5:
                a = a / 32768.0
                peak = float(np.max(np.abs(a))) or 1.0
            n = max(1, int(sr * win_ms / 1000))
            pad = (-a.size) % n
            if pad:
                a = np.concatenate([a, np.zeros(pad, dtype=np.float32)])
            rms = np.sqrt(np.mean(a.reshape(-1, n) ** 2, axis=1))
            top = float(rms.max()) or 1.0
            # 입 모양은 절대 음압이 아니라 '지금 얼마나 크게 말하나' 다 → 프래그먼트 내 정규화.
            # 제곱근으로 눌러 작은 소리에서도 입이 조금 열리게 한다.
            return (np.sqrt(rms / top)).tolist()
        except Exception:
            return None

    # ─── 출구(sink) 등록 ────────────────────────────────────────────────────
    def register_sink(self, sink: AudioSink) -> AudioSink:
        """통화 등 새 출구를 등록. 같은 이름이면 덮어쓴다."""
        self._sinks[sink.name] = sink
        return sink

    def unregister_sink(self, name: str):
        """통화 종료 등으로 출구를 뗀다. 기본 스피커는 떼지 않는다."""
        if name and name != "local":
            self._sinks.pop(name, None)

    def speak(self, text: str, async_mode: bool = True, emotion: Optional[str] = None,
              sink: Optional[AudioSink] = None):
        """텍스트를 음성으로 변환하여 재생. emotion: 한국어 답변의 [emotion:xxx] 값(참조오디오 선택용).

        sink: 합성 결과가 나갈 출구. 생략하면 이 PC 스피커 — **예전 호출자는 그대로 동작한다**.
        """
        # 백그라운드에서 initialize 가 진행 중이면 완료 대기 (lazy loading 호환)
        if self._init_started and not self._ready_event.is_set():
            logger.info("TTS 초기화 완료 대기 중...")
            self._ready_event.wait()

        # 서버 위임이 꺼져 있으면 낼 소리가 없다 — 바로 무음. 예전엔 조건이 뒤집혀 이때 발화마다
        # initialize() 가 돌아 서버 준비를 최대 90초씩 다시 기다렸다(세컨드 '재생 중'이 굳고 통화
        # answer_end 가 그만큼 늦었다, 감사). 켜져 있을 때 재초기화하지 않는 것은 예전 그대로다.
        if not self._use_api_server:
            self._silent("TTS 서버 위임이 꺼져 있습니다 (tts.use_api_server)")
            return False

        target = sink or self.local_sink

        if async_mode:
            # 비동기로 재생
            thread = threading.Thread(target=self._speak_sync, args=(text, emotion, target),
                                      daemon=True)
            thread.start()
        else:
            self._speak_sync(text, emotion, target)

        return True

    def interrupt(self, sink: Optional[AudioSink] = None):
        """진행 중인 재생을 즉시 중단(barge-in). 새 발화가 끼어들 때 호출.

        sink 생략 시 이 PC 스피커만 — 통화 중에 데스크톱에서 말을 걸어도 통화가 끊기지
        않는다(예전엔 전역이라 서로를 끊었다). 전부 멈추려면 `interrupt_all()`.
        """
        (sink or self.local_sink).interrupt()

    def interrupt_all(self):
        """등록된 모든 출구를 중단(앱 종료·전면 중단용)."""
        for s in list(self._sinks.values()):
            try:
                s.interrupt()
            except Exception:
                pass

    def _speak_sync(self, text: str, emotion: Optional[str] = None,
                    sink: Optional[AudioSink] = None):
        """동기 음성 재생 — **출구별** lock 으로 직렬화(같은 스피커에 두 소리 겹침 방지)."""
        target = sink or self.local_sink
        try:
            self.is_speaking = True
            logger.info("음성 재생[%s]: %s", target.name, text)

            with target.lock:        # 이 출구에 한 번에 하나만
                target.begin()       # 이 발화가 이 출구의 현재 활성 발화
                wav = self.synthesize(text, emotion)
                if wav and not target.aborted():
                    target.play(wav)

            self.is_speaking = False
        except Exception as e:
            logger.error(f"음성 재생 오류: {e}")
            self.is_speaking = False

    def synthesize(self, text: str, emotion: Optional[str] = None) -> Optional[bytes]:
        """엔진 서버로 합성해 **WAV 바이트를 돌려준다**(재생하지 않는다).

        재생과 갈라 둔 이유: 같은 합성 결과가 이 PC 스피커로도, 통화 레그로도 나가야
        한다. 어디로 보낼지는 호출자가 sink 로 정한다(AudioSink 참조).

        여기엔 락이 없다 — HTTP 요청은 동시에 여러 개가 나가도 안전하고, 직렬화가
        필요한 건 재생 쪽뿐이다. 락을 여기 두면 통화 합성이 데스크톱 합성 뒤에 줄 선다.

        합성은 전부 HTTP 다. `emotion` 은 지금 쓰지 않는다 — 예전 엔진은 감정마다 참조
        오디오를 바꿔 끼웠지만, 지금 엔진(Style-Bert-VITS2)은 감정을 **모델의 스타일**로
        갖는다. 스타일은 서버가 들고 있으므로 발화마다 보낼 것이 없다.
        (모델이 여러 스타일을 가지면 여기서 스타일을 실어 보내도록 넓힐 수 있다.)

        Returns:
            WAV 바이트. 합성 실패·무음 사유 발생 시 None.
        """
        # 화면용 마크다운(**강조**·# 제목·- 목록·[링크](주소)·`코드`·표)을 말할 글로. 모든 발화
        # 경로(일반 답·일본어 대사·선제 발화·브리핑·통화)가 여기를 지나는 마지막 관문이다(speech_text.py).
        text = clean_for_speech(text)
        if not text:
            # 코드 블록뿐이던 답 등 — 말할 게 없다. 무음 알림(_silent)을 띄울 일이 아니다.
            logger.debug("TTS: 마크다운을 걷고 나니 말할 글이 없어 건너뜀")
            return None
        try:
            if self._use_api_server:
                # 필요한 모듈 import 확인
                try:
                    import requests
                except ImportError:
                    logger.error("requests 모듈이 설치되지 않았습니다.")
                    logger.error("다음 명령어로 설치하세요: pip install requests")
                    self._silent("requests 모듈이 없어 음성 서버를 부를 수 없습니다")
                    return

                # API 서버에 요청
                try:
                    # 이 엔진 서버의 계약: 엔드포인트는 **루트(/)** 다.
                    # api_url 이 '/tts' 로 끝나면 떼어 낸다 — 옛 설정값 호환.
                    #
                    # ⚠ 여기 rstrip('/tts') 를 쓰면 안 된다. rstrip 은 접미사가 아니라
                    #   **문자 집합**을 깎아서 'http://host/tts' 가 'http://ho' 가 된다
                    #   (호스트나 경로가 t·s 로 끝나면 조용히 망가진다). 실제로 그 코드가
                    #   있었고, 지금 설정값이 우연히 숫자로 끝나 티가 안 났을 뿐이다.
                    api_endpoint = self._api_url.rstrip('/').removesuffix('/tts').rstrip('/') + '/'
                    
                    # 요청 본문은 이 엔진 서버의 계약이다. 예전 엔진이 쓰던
                    # refer_wav_path / prompt_text / text_language 는 **보내지 않는다** —
                    # Style-Bert-VITS2 는 화자를 모델 가중치에 담고 있어 참조 오디오가
                    # 필요 없고, 서버도 그 필드를 받으면 버린다.
                    #
                    # ⚠ 이 엔진은 일본어 전용이다. 한글이 섞여 가면 서버가 400 을 돌려준다
                    #   (pyopenjtalk 정규화가 한글을 삭제해 빈 음소열이 되기 때문).
                    #   그래서 tts.voice_agent(한국어 답변 → 일본어 대사)가 반드시 켜져 있어야 한다.
                    logger.debug("TTS 요청: %s", text[:60])

                    response = requests.post(
                        api_endpoint,
                        json={"text": text},
                        timeout=60,  # 타임아웃 증가 (모델 추론 시간 고려)
                        stream=False  # 스트리밍 비활성화
                    )
                    
                    if response.status_code == 200:
                        # 오디오 데이터 받기
                        audio_data = response.content
                        
                        if not audio_data or len(audio_data) < 100:
                            logger.error(f"TTS 엔진 서버 응답이 비어있거나 너무 짧습니다: {len(audio_data) if audio_data else 0} bytes")
                            self._silent("음성 서버가 빈 오디오를 돌려줬습니다")
                            return
                        
                        # 재생하지 않는다 — 어디로 보낼지는 호출자(sink)가 정한다.
                        return audio_data
                    else:
                        logger.error(f"TTS 엔진 서버 오류: {response.status_code} - {response.text}")
                        self._silent(f"음성 서버가 오류를 돌려줬습니다 ({response.status_code})")

                except requests.exceptions.ConnectionError as e:
                    logger.error(f"TTS 엔진 서버에 연결할 수 없습니다({self._api_url}): {e}")
                    self._silent("음성 서버에 연결하지 못했습니다")
                except requests.exceptions.Timeout as e:
                    logger.error(f"TTS 엔진 서버 응답 시간 초과 60초({self._api_url}): {e}")
                    logger.warning("서버가 모델을 로드하는 중일 수 있습니다. 잠시 후 다시 시도하세요.")
                    self._silent("음성 서버 응답이 없습니다(모델 로딩 중일 수 있음)")
                except requests.exceptions.ChunkedEncodingError as e:
                    logger.error(f"TTS 엔진 서버 응답 수신 중 오류: {e}")
                    self._silent("음성 데이터를 받는 중 끊겼습니다")
                except requests.exceptions.RequestException as e:
                    logger.error(f"TTS 엔진 서버 요청 오류: {e}")
                    self._silent("음성 서버 요청이 실패했습니다")

            else:
                self._silent("TTS 서버 위임이 꺼져 있습니다 (tts.use_api_server)")

        except Exception as e:
            logger.error(f"음성 합성 오류: {e}")
            import traceback
            traceback.print_exc()
            self._silent("음성 합성 중 오류가 발생했습니다")

        return None

    def stop(self):
        """음성 재생 중지 — 등록된 모든 출구를 정리한다."""
        for s in list(self._sinks.values()):
            try:
                s.stop()
            except Exception:
                pass
        self.is_speaking = False



