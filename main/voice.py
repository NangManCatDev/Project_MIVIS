"""
음성 인식 및 음성 합성 모듈
"""
import os
import sys
import threading
import queue
import random
import time
from typing import Optional, Callable, List, Dict, Tuple
import logging
from pathlib import Path

logger = logging.getLogger(__name__)

# 립싱크 엔벨로프 창 길이(ms). 엔벨로프 생성과 재생 위치 인덱싱이
# **같은 값**을 써야 입이 어긋나지 않는다.
WIN_MS = 25


def _app_root() -> Path:
    """GPT-SoVITS / TTS_Models 등 '동봉 데이터'의 기준 루트.

    - 개발(스크립트) 실행: 프로젝트 루트(= main/ 의 부모).
    - frozen(PyInstaller): 번들 데이터가 풀리는 위치. PyInstaller 는 --add-data 를
      sys._MEIPASS 아래 둔다(onedir 는 exe 옆 _internal/, onefile 은 임시 추출 폴더).
      따라서 _MEIPASS 를 기준으로 잡아야 동봉한 GPT-SoVITS·TTS_Models 를 찾는다.
      (_MEIPASS 가 없을 때만 exe 폴더로 폴백 — 사용자가 데이터를 exe 옆에 직접 둔 경우.)
    """
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        return Path(meipass) if meipass else Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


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


def scan_tts_models(base_path: Optional[Path] = None) -> List[Dict[str, str]]:
    """
    TTS_Models 폴더에서 사용 가능한 모델 목록 스캔
    
    Returns:
        List[Dict[str, str]]: 모델 정보 리스트. 각 항목은 {"name": 모델명, "path": 경로} 형식
    """
    if base_path is None:
        base_path = _app_root() / "TTS_Models"
    else:
        base_path = Path(base_path)
    
    if not base_path.exists():
        logger.warning(f"TTS_Models 폴더를 찾을 수 없습니다: {base_path}")
        return []
    
    models = []
    for model_dir in base_path.iterdir():
        if not model_dir.is_dir():
            continue
        
        # 모델 디렉토리 구조 확인
        # logs_s1_v2Pro/ckpt/*.ckpt와 logs_s2_v2Pro/G_*.pth가 있어야 함
        gpt_dir = model_dir / "logs_s1_v2Pro" / "ckpt"
        sovits_dir = model_dir / "logs_s2_v2Pro"
        
        has_gpt = gpt_dir.exists() and list(gpt_dir.glob("*.ckpt"))
        has_sovits = sovits_dir.exists() and list(sovits_dir.glob("G_*.pth"))
        
        if has_gpt and has_sovits:
            # 상대 경로로 저장
            rel_path = model_dir.relative_to(base_path.parent)
            models.append({
                "name": model_dir.name,
                "path": str(rel_path)
            })
            logger.debug(f"TTS 모델 발견: {model_dir.name} ({rel_path})")
    
    return sorted(models, key=lambda x: x["name"])


import re

# GPT-SoVITS export(추론용) 가중치 폴더. 학습하면 캐릭터별로 epoch 마다 export 가중치가 쌓인다.
#   GPT:    GPT-SoVITS/GPT_weights_v2Pro/<name>-e<N>.ckpt
#   SoVITS: GPT-SoVITS/SoVITS_weights_v2Pro/<name>_e<N>_s<M>.pth
# (학습 중간 체크포인트 logs_s1/s2 와 달리 epoch 별로 여러 개 — 사용자가 고를 대상)
GPT_EXPORT_DIR = "GPT-SoVITS/GPT_weights_v2Pro"
SOVITS_EXPORT_DIR = "GPT-SoVITS/SoVITS_weights_v2Pro"


def _epoch_of(fname: str) -> int:
    """export 가중치 파일명에서 epoch 숫자 추출(정렬용). 못 찾으면 -1.
    예: 'Yuuka-e25.ckpt'→25, 'Yuuka_e20_s1760.pth'→20."""
    m = re.search(r'[-_]e(\d+)', fname)
    return int(m.group(1)) if m else -1


def _sort_by_epoch(names: List[str]) -> List[str]:
    """epoch 오름차순 정렬(같으면 파일명). 자동 선택 시 마지막=최신 epoch."""
    return sorted(names, key=lambda n: (_epoch_of(n), n))


def _latest_export(export_dir, pattern: str):
    """export 폴더에서 최신 epoch 가중치 하나. 없으면 None.

    '자동(최신)' 의 뜻은 **콤보에 뜨는 목록의 마지막** 이어야 한다 — 사용자가 콤보에서
    보는 것과 자동이 고르는 것이 다르면 "왜 내가 학습한 모델이 안 쓰이지" 가 된다.
    """
    try:
        if not export_dir.exists():
            return None
        names = _sort_by_epoch([f.name for f in export_dir.glob(pattern)])
        return (export_dir / names[-1]) if names else None
    except Exception:
        return None


def scan_model_files(model_path) -> Dict[str, List[str]]:
    """캐릭터의 GPT(ckpt) / SoVITS(pth) export 가중치 목록을 반환.

    캐릭터 이름은 model_path(TTS_Models/<name>)의 마지막 폴더명에서 얻고, 그 이름으로
    export 폴더의 파일을 접두사 필터한다(GPT='<name>-', SoVITS='<name>_').

    Args:
        model_path: TTS_Models/<name> 폴더(상대/절대) 또는 캐릭터 이름. 상대면 루트 기준.
    Returns:
        {"gpt": [파일명...], "sovits": [파일명...]} — 전체 경로가 아닌 파일명만,
        epoch 오름차순(마지막=최신). 해당 캐릭터 export 가 없으면 빈 리스트.
        (호출부에서 export 폴더와 결합해 절대경로를 만든다.)
    """
    name = Path(model_path).name  # 'TTS_Models/Yuuka'→'Yuuka', 'Yuuka'→'Yuuka'
    if not name:
        return {"gpt": [], "sovits": []}
    root = _app_root()
    gpt_dir = root / GPT_EXPORT_DIR
    sov_dir = root / SOVITS_EXPORT_DIR
    gpt = _sort_by_epoch([f.name for f in gpt_dir.glob(f"{name}-*.ckpt")]) if gpt_dir.exists() else []
    sov = _sort_by_epoch([f.name for f in sov_dir.glob(f"{name}_*.pth")]) if sov_dir.exists() else []
    return {"gpt": gpt, "sovits": sov}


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
        self._recognition_thread = threading.Thread(target=self._listen_loop, daemon=True)
        self._recognition_thread.start()
        logger.info("음성 인식 시작")
        return True
    
    def stop_listening(self):
        """음성 인식 중지"""
        self.is_listening = False
        logger.info("음성 인식 중지")
    
    def _listen_loop(self):
        """음성 인식 루프"""
        import speech_recognition as sr
        
        while self.is_listening:
            try:
                with self.microphone as source:
                    # 배경 소음 조정
                    self.recognizer.adjust_for_ambient_noise(source, duration=0.5)
                    logger.debug("음성 대기 중...")
                    audio = self.recognizer.listen(source, timeout=1, phrase_time_limit=5)
                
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
                    import time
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


class VoiceSynthesis:
    """음성 합성 (Text-to-Speech)"""
    
    def __init__(self, tts_type: str = "gpt-sovits", model_path: Optional[str] = None,
                 api_url: Optional[str] = None,
                 gpt_file: Optional[str] = None, sovits_file: Optional[str] = None,
                 ref_audio_dir: Optional[str] = None,
                 use_api_server: bool = False):
        """
        Args:
            tts_type: "gpt-sovits" (유일한 엔진). 다른 값이면 음성이 나가지 않는다.
            model_path: GPT-SoVITS 모델 폴더 경로 (tts_type이 "gpt-sovits"일 때 필요)
            api_url: GPT-SoVITS API 서버 URL (선택사항, 기본값: "http://localhost:9880/tts")
            use_api_server: True 면 라이브러리를 직접 로드하지 않고 api_url 의 HTTP
                서버로 합성을 위임한다. 엔진 교체(예: Style-Bert-VITS2)를 Javis
                바깥에서 처리하기 위한 스위치. 기본 False = 기존 동작 그대로.
            gpt_file: 사용할 GPT ckpt 파일명(폴더 기준). None 이면 자동(최신 epoch).
            sovits_file: 사용할 SoVITS pth 파일명(폴더 기준). None 이면 자동(정렬 마지막).
            ref_audio_dir: 캐릭터별 감정 참조오디오 루트(.../static/characters/<Name>/ref_audio).
                None 이면 감정별 선택을 끄고 기존 5-wav32k 자동선택(_ref_audio_path)만 쓴다.
        """
        self.is_speaking = False
        self._tts_type = tts_type
        self._model_path = model_path
        # 캐릭터별 감정 참조 오디오 루트: .../static/characters/<Name>/ref_audio/<emotion>/*.wav
        self._ref_audio_dir = Path(ref_audio_dir) if ref_audio_dir else None
        # 감정별 후보 캐시: {emotion: [(abs_path, duration, prompt_text), ...]} (지연 빌드)
        self._emotion_ref_cache: Dict[str, List[Tuple[str, float, str]]] = {}
        self._emotion_cache_lock = threading.Lock()
        self._REF_MIN_SEC = 3.0
        self._REF_MAX_SEC = 10.0
        self._VALID_EMOTIONS = {"neutral", "calm", "talk", "happy", "smug",
                                "surprised", "flustered", "unamused", "sad"}
        # 빈 문자열('')은 "명시적 자동" 의도이므로 None 으로 뭉개지 않고 그대로 보존한다.
        # (auto-선택은 _initialize_gpt_sovits 가 falsy 값으로 동일하게 처리하므로 동작은 동일.)
        self._gpt_file = gpt_file
        self._sovits_file = sovits_file
        self._api_url = api_url or "http://localhost:9880/tts"
        self._gpt_sovits_model = None
        self._ref_audio_path = None
        self._g_model_path = None
        self._use_api_server = bool(use_api_server)
        self._tts_pipeline = None
        self._prompt_text = None
        self._original_cwd = None
        self._pygame_initialized = False

        # ── 재생 레벨 콜백 (FR-AUD-03 / FR-STG-04) ──
        # 이 클래스는 GUI 를 모른다(순환 참조 방지). app.py 가 콜백을 꽂아 렌더러로 넘긴다.
        # 값은 0~1. 재생이 끝나거나 끊기면 0 을 한 번 보낸다 — 안 보내면 입이 열린 채 얼어붙는다.
        self._level_cb = None
        self._level_last = -1.0
        self._level_at = 0.0
        self._tts_lock = threading.Lock()    # 합성/재생 직렬화 — 동시 발화 시 음성 섞임 방지
        self._interrupt = threading.Event()  # set 되면 진행 중 합성/재생 중단 (barge-in)
        # lazy/백그라운드 initialize 지원: speak() 가 이 이벤트로 완료 대기
        self._ready_event = threading.Event()
        self._ready_result: Optional[bool] = None
        self._init_started = False

        # 무음 알림(고품질 음성을 못 쓸 때). 세션당 한 번만 띄운다.
        self._silent_cb = None
        self._silent_notified = False

    def initialize(self) -> bool:
        """음성 합성 초기화"""
        self._init_started = True
        try:
            if self._tts_type == "gpt-sovits":
                result = self._initialize_gpt_sovits()
            else:
                result = self._silent(f"지원하지 않는 음성 엔진: {self._tts_type}")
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

    def _initialize_gpt_sovits(self) -> bool:
        """GPT-SoVITS 초기화 (직접 라이브러리 사용)"""
        # API 서버 위임 모드: 라이브러리·가중치를 전혀 건드리지 않는다.
        # _tts_pipeline 을 None 으로 두면 _speak_gpt_sovits 가 HTTP 경로로 떨어진다.
        if self._use_api_server:
            logger.info(f"TTS를 API 서버에 위임합니다: {self._api_url}")
            self._wait_api_server()
            return True
        try:
            import sys
            import os
            import librosa
            
            # GPT-SoVITS 경로 설정
            gpt_sovits_path = _app_root() / "GPT-SoVITS"
            if not gpt_sovits_path.exists():
                logger.error(f"GPT-SoVITS 경로를 찾을 수 없습니다: {gpt_sovits_path}")
                return self._silent("고품질 음성(GPT-SoVITS) 폴더를 찾을 수 없습니다")
            
            # sys.path에 GPT-SoVITS 경로 추가
            now_dir = str(gpt_sovits_path)
            if now_dir not in sys.path:
                sys.path.append(now_dir)
            if f"{now_dir}/GPT_SoVITS" not in sys.path:
                sys.path.append(f"{now_dir}/GPT_SoVITS")
            
            # 작업 디렉토리 변경 (GPT-SoVITS 내부 import를 위해 필요)
            original_cwd = os.getcwd()
            os.chdir(now_dir)
            self._original_cwd = original_cwd
            
            # 모델 경로 설정
            if self._model_path:
                model_path = Path(self._model_path)
                if not model_path.is_absolute():
                    model_path = _app_root() / model_path
            else:
                # 기본 모델 경로
                model_path = _app_root() / "TTS_Models" / "frieren"
            
            model_path = model_path.resolve()
            
            if not model_path.exists():
                logger.error(f"GPT-SoVITS 모델 경로를 찾을 수 없습니다: {model_path}")
                os.chdir(original_cwd)
                return self._silent("고품질 음성(GPT-SoVITS) 초기화 실패")
            
            # export 가중치 폴더(캐릭터별 epoch 여러 개). 지정 파일은 여기서 해석한다.
            root_dir = _app_root()
            gpt_export_dir = root_dir / GPT_EXPORT_DIR
            sovits_export_dir = root_dir / SOVITS_EXPORT_DIR

            # GPT 모델 찾기 — 지정 → 자동(export 최신) → 자동(학습 체크포인트) 순.
            #
            # ⚠ '자동' 은 **콤보에 뜨는 목록과 같은 폴더**를 봐야 한다. 예전엔 자동이
            #   logs_s1_v2Pro/ckpt(학습 중간 체크포인트)를 봐서, 사용자가 학습해 export 한
            #   가중치(Yuuka-e25.ckpt)를 놔두고 epoch=24-step=525.ckpt 를 쓰고 있었다.
            #   "콤보에는 e25 가 보이는데 실제로는 다른 게 로드된다" 는 상태였다.
            #   export 가 하나도 없는 설치(학습만 하고 export 안 함)를 위해 logs 폴백은 남긴다.
            char_name = model_path.name
            gpt_model_ckpt_dir = model_path / "logs_s1_v2Pro" / "ckpt"
            gpt_model = None
            if self._gpt_file:
                chosen = gpt_export_dir / self._gpt_file
                if chosen.exists():
                    gpt_model = chosen
                    logger.info(f"GPT 모델 선택(지정/export): {gpt_model.name}")
                else:
                    logger.warning(f"지정한 GPT 파일이 없어 자동 선택합니다: {self._gpt_file}")
            if gpt_model is None:
                gpt_model = _latest_export(gpt_export_dir, f"{char_name}-*.ckpt")
                if gpt_model is not None:
                    logger.info(f"GPT 모델 발견(자동/export 최신): {gpt_model.name}")
            if gpt_model is None and gpt_model_ckpt_dir.exists():
                ckpt_files = list(gpt_model_ckpt_dir.glob("*.ckpt"))
                if ckpt_files:
                    # export 가 없을 때만. 이름 정렬이라 G_9 > G_10 역전이 가능하지만
                    # 이 폴더는 보통 파일이 하나뿐이라 그대로 둔다.
                    gpt_model = sorted(ckpt_files, key=lambda x: x.name)[-1]
                    logger.info(f"GPT 모델 발견(자동/학습 체크포인트): {gpt_model.name}")

            if gpt_model is None:
                logger.error(f"GPT 모델 파일을 찾을 수 없습니다: {gpt_model_ckpt_dir}")
                os.chdir(original_cwd)
                return self._silent("고품질 음성(GPT-SoVITS) 초기화 실패")

            # SoVITS 모델 찾기 — GPT 와 같은 규칙(지정 → export 최신 → 학습 체크포인트).
            sovits_model_dir = model_path / "logs_s2_v2Pro"
            sovits_model = None
            if self._sovits_file:
                chosen = sovits_export_dir / self._sovits_file
                if chosen.exists():
                    sovits_model = chosen
                    logger.info(f"SoVITS 모델 선택(지정/export): {sovits_model.name}")
                else:
                    logger.warning(f"지정한 SoVITS 파일이 없어 자동 선택합니다: {self._sovits_file}")
            if sovits_model is None:
                sovits_model = _latest_export(sovits_export_dir, f"{char_name}_*.pth")
                if sovits_model is not None:
                    logger.info(f"SoVITS 모델 발견(자동/export 최신): {sovits_model.name}")
            if sovits_model is None and sovits_model_dir.exists():
                sovits_files = list(sovits_model_dir.glob("G_*.pth"))
                if sovits_files:
                    sovits_model = sorted(sovits_files, key=lambda x: x.name)[-1]
                    logger.info(f"SoVITS 모델 발견(자동): {sovits_model.name}")

            if sovits_model is None:
                logger.error(f"SoVITS 모델 파일을 찾을 수 없습니다: {sovits_model_dir}")
                os.chdir(original_cwd)
                return self._silent("고품질 음성(GPT-SoVITS) 초기화 실패")
            
            # 3~10초 범위의 참조 오디오 찾기
            wav_dir = model_path / "5-wav32k"
            ref_audio = None
            prompt_text = "안녕하세요"  # 기본값
            
            if wav_dir.exists():
                # 먼저 output0.wav 확인
                test_audio = wav_dir / "output0.wav"
                if test_audio.exists():
                    try:
                        audio, sr = librosa.load(str(test_audio), sr=16000)
                        duration = len(audio) / sr
                        if 3 <= duration <= 10:
                            ref_audio = test_audio
                            logger.info(f"참조 오디오: {test_audio.name} ({duration:.2f}초)")
                    except Exception as e:
                        logger.debug(f"output0.wav 로드 실패: {e}")
                
                # 적절한 파일이 없으면 다른 파일 찾기
                if ref_audio is None:
                    for wav_file in sorted(wav_dir.glob("*.wav")):
                        try:
                            audio, sr = librosa.load(str(wav_file), sr=16000)
                            duration = len(audio) / sr
                            if 3 <= duration <= 10:
                                ref_audio = wav_file
                                logger.info(f"참조 오디오: {wav_file.name} ({duration:.2f}초)")
                                break
                        except Exception as e:
                            logger.debug(f"{wav_file.name} 로드 실패: {e}")
                            continue
                
                # 참조 텍스트 찾기
                if ref_audio:
                    ref_name = ref_audio.name
                    name2text_file = model_path / "2-name2text.txt"
                    if name2text_file.exists():
                        try:
                            with open(name2text_file, 'r', encoding='utf-8') as f:
                                for line in f:
                                    if line.startswith(ref_name):
                                        parts = line.strip().split('\t')
                                        if len(parts) >= 4:
                                            prompt_text = parts[3]
                                        break
                        except Exception as e:
                            logger.debug(f"참조 텍스트 로드 실패: {e}")
            
            if ref_audio is None:
                logger.error("3~10초 범위의 참조 오디오를 찾을 수 없습니다!")
                os.chdir(original_cwd)
                return self._silent("고품질 음성(GPT-SoVITS) 초기화 실패")
            
            self._ref_audio_path = str(ref_audio.resolve())
            self._prompt_text = prompt_text
            
            # TTS 파이프라인 초기화
            try:
                from GPT_SoVITS.TTS_infer_pack.TTS import TTS, TTS_Config
                
                # GPU 자동 감지
                try:
                    import torch
                    device = "cuda" if torch.cuda.is_available() else "cpu"
                    is_half = device == "cuda"  # GPU에서만 half precision 사용
                    if device == "cuda":
                        # Ampere TF32 — fp32 경로 무손실 수준 가속 (공짜)
                        torch.backends.cuda.matmul.allow_tf32 = True
                        torch.backends.cudnn.allow_tf32 = True
                    logger.info(f"TTS 디바이스: {device}")
                except ImportError:
                    device = "cpu"
                    is_half = False

                config_dict = {
                    "device": device,
                    "is_half": is_half,
                    "version": "v2Pro",
                    "t2s_weights_path": str(gpt_model.resolve()),
                    "vits_weights_path": str(sovits_model.resolve()),
                    "cnhuhbert_base_path": "GPT_SoVITS/pretrained_models/chinese-hubert-base",
                    "bert_base_path": "GPT_SoVITS/pretrained_models/chinese-roberta-wwm-ext-large",
                }
                
                logger.info("TTS 파이프라인 초기화 중...")
                tts_config = TTS_Config(config_dict)
                self._tts_pipeline = TTS(tts_config)
                logger.info("GPT-SoVITS 초기화 완료!")

                # pygame.mixer 사전 초기화 (fragment 재생 시 재사용)
                try:
                    import pygame
                    if not pygame.mixer.get_init():
                        pygame.mixer.init(frequency=32000, size=-16, channels=1, buffer=1024)
                    self._pygame_initialized = True
                    logger.info("pygame.mixer 사전 초기화 완료")
                except Exception as e:
                    logger.warning(f"pygame 사전 초기화 실패: {e}")

                # 성공 시 CWD 복원 (변경하지 않으면 이후 상대경로 파일 접근이 전부 GPT-SoVITS 폴더 기준이 됨)
                os.chdir(original_cwd)

                # 더미 1회 합성으로 CUDA 커널/cuDNN/g2p 를 미리 데움 → 첫 실제 요청 콜드스타트 제거.
                # (백그라운드 init 스레드에서 부팅 중 실행되므로 사용자에겐 대부분 가려짐)
                self._warmup()
                return True
                
            except ImportError as e:
                logger.error(f"GPT-SoVITS 라이브러리 import 실패: {e}")
                os.chdir(original_cwd)
                return self._silent("고품질 음성(GPT-SoVITS) 초기화 실패")
            except Exception as e:
                logger.error(f"TTS 파이프라인 초기화 실패: {e}")
                import traceback
                traceback.print_exc()
                os.chdir(original_cwd)
                return self._silent("고품질 음성(GPT-SoVITS) 초기화 실패")
            
        except Exception as e:
            logger.error(f"GPT-SoVITS 초기화 실패: {e}")
            import traceback
            traceback.print_exc()
            if hasattr(self, '_original_cwd'):
                os.chdir(self._original_cwd)
            return self._silent("고품질 음성(GPT-SoVITS) 초기화 중 오류")
    
    def _warmup(self):
        """더미 1회 합성으로 CUDA 커널 컴파일·cuDNN autotune·g2p 로딩을 미리 끝낸다.
        백그라운드 init 스레드에서 부팅 중 실행돼 첫 실제 발화의 콜드스타트를 없앤다.
        실패해도 init 은 성공으로 둔다(best-effort)."""
        if not self._tts_pipeline:
            return
        try:
            import time as _t
            t0 = _t.time()
            req = {
                "text": "안녕하세요.",
                "text_lang": "ko",
                "ref_audio_path": self._ref_audio_path,
                "prompt_text": self._prompt_text,
                "prompt_lang": _detect_lang(self._prompt_text) if self._prompt_text else "ko",
                "text_split_method": "cut5",
                "batch_size": 1,
                "parallel_infer": True,
                "return_fragment": True,
                "fragment_interval": 0.2,
                "streaming_mode": False,
            }
            for _ in self._tts_pipeline.run(req):
                pass   # 오디오는 폐기 (재생 안 함)
            logger.info(f"TTS 워밍업 완료 ({_t.time() - t0:.1f}s)")
        except Exception as e:
            logger.debug(f"TTS 워밍업 스킵: {e}")

    # ─── 감정별 참조 오디오 선택 ────────────────────────────────────────────────
    def _prompt_text_for_wav(self, wav: Path) -> str:
        """<wav>.txt 형제 파일을 우선 읽고, 없으면 기본 프롬프트."""
        sidecar = wav.with_suffix(".txt")
        try:
            if sidecar.exists():
                t = sidecar.read_text(encoding="utf-8").strip()
                if t:
                    return t
        except Exception as e:
            logger.debug(f"prompt_text 사이드카 로드 실패({sidecar.name}): {e}")
        return self._prompt_text or "안녕하세요"

    def _build_emotion_candidates(self, emotion: str) -> List[Tuple[str, float, str]]:
        """한 감정 폴더를 1회 스캔해 (절대경로, 길이, prompt_text) 후보 리스트를 만들어 캐시.
        3~10초 밖이거나 길이측정 실패한 파일은 제외(디버그 로그). 길이는 soundfile 헤더(sf.info)만
        읽어 마이크로초 수준 — librosa.load 로 전체 디코드하면 첫 발화가 _tts_lock 잡은 채 폴더
        전체를 디코드하느라 멈춘다(그래서 헤더만 읽음)."""
        cached = self._emotion_ref_cache.get(emotion)
        if cached is not None:
            return cached
        candidates: List[Tuple[str, float, str]] = []
        if self._ref_audio_dir is not None:
            folder = self._ref_audio_dir / emotion
            if folder.is_dir():
                try:
                    import soundfile as sf
                except Exception as e:
                    logger.debug(f"soundfile 미로드 — 감정 참조 스캔 스킵: {e}")
                    sf = None
                if sf is not None:
                    n_kept = 0
                    for wav in sorted(folder.glob("*.wav")):
                        try:
                            info = sf.info(str(wav))          # 헤더만 — 디코드 안 함
                            duration = info.frames / float(info.samplerate or 1)
                        except Exception as e:
                            logger.debug(f"{wav.name} 길이측정 실패 — 제외: {e}")
                            continue
                        if self._REF_MIN_SEC <= duration <= self._REF_MAX_SEC:
                            candidates.append((str(wav.resolve()), duration,
                                               self._prompt_text_for_wav(wav)))
                            n_kept += 1
                        else:
                            logger.debug(f"{wav.name} {duration:.2f}s 범위 밖 — 제외")
                    logger.info(f"감정 참조 스캔[{emotion}]: 채택 {n_kept}개")
        with self._emotion_cache_lock:
            # 다른 스레드가 먼저 넣었으면 그걸 쓴다(중복 스캔 무해, 결과 동일)
            if emotion not in self._emotion_ref_cache:
                self._emotion_ref_cache[emotion] = candidates
            return self._emotion_ref_cache[emotion]

    def _resolve_ref_for_emotion(self, emotion: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
        """감정 → (ref_audio_path, prompt_text). 폴백: <emotion> → neutral → legacy(self._ref_audio_path).
        매 발화 random.choice 로 폴더 안에서 다른 톤을 고른다(같은 감정도 톤 다양)."""
        order: List[str] = []
        if emotion and emotion in self._VALID_EMOTIONS:
            order.append(emotion)
        if "neutral" not in order:
            order.append("neutral")
        for emo in order:
            cands = self._build_emotion_candidates(emo)
            if cands:
                path, _dur, ptext = random.choice(cands)
                logger.debug(f"감정 참조 선택: emotion={emotion}->{emo}, {Path(path).name}")
                return path, ptext
        # 최종 폴백: 기존 5-wav32k 자동선택 ref
        return self._ref_audio_path, self._prompt_text

    def clear_emotion_cache(self):
        """감정 참조 캐시 비우기 — 폴더에 wav 를 추가한 뒤 재스캔하고 싶을 때(설정 저장 등)."""
        with self._emotion_cache_lock:
            self._emotion_ref_cache.clear()

    # ─── 런타임 가중치 교체 / VRAM teardown (TTS 학습 탭 연동) ──────────────────
    def is_pipeline_loaded(self) -> bool:
        """GPT-SoVITS 추론 파이프라인이 메모리(VRAM)에 올라와 있는가."""
        return self._tts_pipeline is not None

    def swap_weights(self, gpt_abs: Optional[str] = None,
                     sovits_abs: Optional[str] = None) -> bool:
        """학습으로 새로 만든 가중치를 앱 재시작 없이 적용(hot-swap).

        GPT-SoVITS TTS 객체의 set_gpt_weights/set_sovits_weights 를 _tts_lock 으로
        직렬화해 호출한다(진행 중 합성과 충돌 방지). 무거운 full initialize() 회피.
        파이프라인이 안 떠 있으면(teardown 상태) False — 호출부가 config 영속 +
        재구축/재시작 안내로 폴백한다.

        Args:
            gpt_abs: GPT(.ckpt) 절대경로. None/빈값이면 GPT 는 교체 안 함.
            sovits_abs: SoVITS(.pth) 절대경로. None/빈값이면 SoVITS 는 교체 안 함.
        """
        if self._tts_pipeline is None:
            logger.info("swap_weights: 파이프라인 미로드 — config 영속/재구축 폴백 필요")
            return False
        with self._tts_lock:                       # 합성 중이면 끝날 때까지 대기 후 교체
            self._interrupt.set()                  # 진행 중 발화가 있으면 중단
            try:
                if gpt_abs and Path(gpt_abs).exists():
                    self._tts_pipeline.set_gpt_weights(str(Path(gpt_abs).resolve()))
                    self._gpt_file = Path(gpt_abs).name
                    logger.info(f"GPT 가중치 교체: {Path(gpt_abs).name}")
                if sovits_abs and Path(sovits_abs).exists():
                    self._tts_pipeline.set_sovits_weights(str(Path(sovits_abs).resolve()))
                    self._sovits_file = Path(sovits_abs).name
                    logger.info(f"SoVITS 가중치 교체: {Path(sovits_abs).name}")
            except Exception as e:
                logger.error(f"swap_weights 실패: {e}")
                return False
            finally:
                self._interrupt.clear()
        return True

    def teardown_pipeline(self):
        """추론 파이프라인을 내려 VRAM 을 비운다(학습 시작 전 호출용).
        이후 speak() 가 lazy 재초기화하거나 rebuild_pipeline() 으로 명시 재구축."""
        with self._tts_lock:
            self._interrupt.set()
            try:
                self._tts_pipeline = None
                self._ready_event.clear()
                self._ready_result = None
                self._init_started = False
                try:
                    import torch
                    if torch.cuda.is_available():
                        torch.cuda.empty_cache()
                except Exception:
                    pass
                logger.info("TTS 파이프라인 teardown — VRAM 반환")
            finally:
                self._interrupt.clear()

    def rebuild_pipeline(self) -> bool:
        """teardown 후 추론 파이프라인을 다시 올린다(학습/적용 종료 후 호출용)."""
        if self._tts_pipeline is not None:
            return True
        return self.initialize()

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

    def speak(self, text: str, async_mode: bool = True, emotion: Optional[str] = None):
        """텍스트를 음성으로 변환하여 재생. emotion: 한국어 답변의 [emotion:xxx] 값(참조오디오 선택용)."""
        # 백그라운드에서 initialize 가 진행 중이면 완료 대기 (lazy loading 호환)
        if self._init_started and not self._ready_event.is_set():
            logger.info("TTS 초기화 완료 대기 중...")
            self._ready_event.wait()

        # 이미 초기화됐으면 재초기화 금지 — 안 그러면 발화마다 모델 전체를 다시 로딩한다.
        # API 위임 모드에서는 _tts_pipeline 이 None 이라 _use_api_server 도 함께 본다.
        if not (self._tts_pipeline or self._use_api_server):
            if not self.initialize():
                return False

        if async_mode:
            # 비동기로 재생
            thread = threading.Thread(target=self._speak_sync, args=(text, emotion), daemon=True)
            thread.start()
        else:
            self._speak_sync(text, emotion)

        return True
    
    def interrupt(self):
        """진행 중인 합성/재생을 즉시 중단(barge-in). 새 발화가 끼어들 때 호출."""
        self._interrupt.set()
        try:
            import pygame
            if pygame.mixer.get_init():
                pygame.mixer.music.stop()
        except Exception:
            pass

    def _speak_sync(self, text: str, emotion: Optional[str] = None):
        """동기 음성 재생 — lock 으로 직렬화(동시 발화 음성 섞임 방지)."""
        try:
            self.is_speaking = True
            logger.info(f"음성 재생: {text}")

            with self._tts_lock:          # 한 번에 하나만 합성/재생
                self._interrupt.clear()   # 이 발화가 현재 활성 발화
                if self._tts_type == "gpt-sovits":
                    self._speak_gpt_sovits(text, emotion)
                else:
                    self._silent(f"지원하지 않는 음성 엔진: {self._tts_type}")

            self.is_speaking = False
        except Exception as e:
            logger.error(f"음성 재생 오류: {e}")
            self.is_speaking = False

    def _speak_gpt_sovits(self, text: str, emotion: Optional[str] = None):
        """GPT-SoVITS로 음성 재생 (직접 라이브러리 사용)"""
        try:
            # 직접 라이브러리 사용 모드
            if hasattr(self, '_tts_pipeline') and self._tts_pipeline:
                import os
                import soundfile as sf

                try:
                    import pygame
                    # 사전 초기화가 안 됐으면 여기서 init
                    if not self._pygame_initialized and not pygame.mixer.get_init():
                        pygame.mixer.init(frequency=32000, size=-16, channels=1, buffer=1024)
                        self._pygame_initialized = True
                    pygame_available = True
                except ImportError:
                    pygame_available = False
                    logger.warning("pygame이 설치되지 않았습니다. Windows 기본 오디오를 사용합니다.")

                # 감정별 참조 오디오/프롬프트 선택(폴백: emotion→neutral→legacy). _tts_lock 보유 중이라 직렬화됨.
                req_ref_path, req_prompt_text = self._resolve_ref_for_emotion(emotion)

                # 텍스트/프롬프트 언어 감지 (모듈 함수 _detect_lang 공유 — 워밍업과 동일 로직)
                text_lang = _detect_lang(text)
                prompt_lang = _detect_lang(req_prompt_text) if req_prompt_text else "ko"

                logger.debug(f"TTS 생성: text_lang={text_lang}, prompt_lang={prompt_lang}, emotion={emotion}")
                
                # 문장 단위로 끊되 너무 짧은 문장은 병합해 덩어리(chunk)를 만든다.
                # 합성기 내장 분할(cut5)은 짧은 조각을 너무 많이 만들어 조각마다 합성 대기
                # (= 텀)가 생겼다. 우리가 적절히 묶은 덩어리를 cut0(분할 안 함)로 넘겨
                # 조각 수를 줄이고, 합성 시간 동안 재생이 끊기지 않게 한다.
                chunks = split_into_chunks(text, min_words=6) or [text]
                logger.debug(f"TTS 덩어리 {len(chunks)}개로 분할")

                # 재생 큐 생성 (덩어리 오디오를 저장)
                play_queue = queue.Queue()

                def generate_fragments():
                    """덩어리를 순서대로 합성해 큐에 넣는 스레드.
                    각 덩어리는 cut0(추가 분할 없음)로 통째 합성 → 덩어리당 오디오 1개."""
                    try:
                        fragment_count = 0
                        for chunk in chunks:
                            if self._interrupt.is_set():   # barge-in — 생성 중단
                                break
                            req = {
                                "text": chunk,
                                "text_lang": _detect_lang(chunk),
                                "ref_audio_path": req_ref_path,
                                "prompt_text": req_prompt_text,
                                "prompt_lang": prompt_lang,
                                "text_split_method": "cut0",  # 우리가 이미 묶었으므로 더 쪼개지 않음
                                "batch_size": 1,
                                "parallel_infer": True,
                                "return_fragment": False,     # 덩어리 단위로 한 번에 반환
                                "fragment_interval": 0.2,
                                "streaming_mode": False,
                            }
                            for frag_sr, audio_fragment in self._tts_pipeline.run(req):
                                if self._interrupt.is_set():
                                    break
                                fragment_count += 1
                                logger.debug(f"TTS 덩어리 {fragment_count} 생성 완료 (길이: {len(audio_fragment)/frag_sr:.2f}초)")
                                play_queue.put((frag_sr, audio_fragment, fragment_count))

                        play_queue.put(None)  # 종료 신호
                        logger.info(f"TTS 덩어리 생성 완료 (총 {fragment_count}개)")
                    except Exception as e:
                        logger.error(f"TTS 덩어리 생성 오류: {e}")
                        play_queue.put(None)

                def play_fragments():
                    """큐에서 fragment를 꺼내서 순차적으로 재생하는 스레드"""
                    import io
                    fragment_count = 0
                    while True:
                        item = play_queue.get()
                        if item is None or self._interrupt.is_set():  # 종료 신호 / barge-in
                            try:
                                if pygame_available and pygame.mixer.get_init():
                                    pygame.mixer.music.stop()
                            except Exception:
                                pass
                            break

                        frag_sr, audio_fragment, frag_num = item
                        fragment_count += 1
                        logger.debug(f"TTS fragment {frag_num} 재생 시작 (길이: {len(audio_fragment)/frag_sr:.2f}초)")

                        if pygame_available:
                            try:
                                # 재생 전에 창 단위 RMS 를 미리 계산해 둔다(FR-AUD-03 / FR-STG-04).
                                # 재생 중에 계산하면 틱마다 배열을 훑어 CPU 를 먹는다.
                                env = self._rms_envelope(audio_fragment, frag_sr, WIN_MS)

                                # 메모리 버퍼로 재생 (파일 I/O 없음)
                                buf = io.BytesIO()
                                sf.write(buf, audio_fragment, frag_sr, format='WAV')
                                buf.seek(0)
                                pygame.mixer.music.load(buf)
                                pygame.mixer.music.play()
                                while pygame.mixer.music.get_busy():
                                    if self._interrupt.is_set():   # barge-in — 재생 즉시 중단
                                        pygame.mixer.music.stop()
                                        break
                                    if env:
                                        # get_pos() 는 재생 시작부터의 ms. 구현에 따라 -1 이
                                        # 나올 수 있어 범위를 클램프한다(어긋나면 입만 이상해진다).
                                        pos = pygame.mixer.music.get_pos()
                                        idx = int(pos / WIN_MS) if pos and pos > 0 else 0
                                        self._emit_level(env[min(max(idx, 0), len(env) - 1)])
                                    pygame.time.wait(10)
                            except Exception as e:
                                logger.error(f"pygame fragment 재생 오류: {e}")
                            finally:
                                # 프래그먼트가 끝나거나 끊겼다 — 입을 닫는다.
                                # 이걸 빼먹으면 마지막 레벨에서 입이 열린 채 얼어붙는다.
                                self._emit_level(0.0, force=True)
                        else:
                            # pygame이 없으면 임시 파일 경유
                            import tempfile, subprocess, platform
                            with tempfile.NamedTemporaryFile(suffix='.wav', delete=False) as tmp_file:
                                tmp_path = tmp_file.name
                                sf.write(tmp_path, audio_fragment, frag_sr)
                            try:
                                if platform.system() == "Windows":
                                    import winsound
                                    winsound.PlaySound(tmp_path, winsound.SND_FILENAME)
                                else:
                                    subprocess.run(["aplay", tmp_path], check=False)
                            finally:
                                try:
                                    os.unlink(tmp_path)
                                except Exception:
                                    pass

                        play_queue.task_done()

                    logger.info(f"TTS 재생 완료 (총 {fragment_count}개 fragment)")
                
                # 생성 스레드 시작 (백그라운드에서 fragment 생성)
                gen_thread = threading.Thread(target=generate_fragments, daemon=True)
                gen_thread.start()
                
                # 재생 스레드 시작 (큐에서 순차적으로 재생)
                play_thread = threading.Thread(target=play_fragments, daemon=True)
                play_thread.start()
                
                # 재생 완료까지 대기
                play_thread.join()
                
                return
            
            # 방법 1: GPT-SoVITS API 서버 사용 (폴백)
            if self._use_api_server:
                # 필요한 모듈 import 확인
                try:
                    import requests
                except ImportError:
                    logger.error("requests 모듈이 설치되지 않았습니다.")
                    logger.error("다음 명령어로 설치하세요: pip install requests")
                    self._silent("requests 모듈이 없어 음성 서버를 부를 수 없습니다")
                    return

                try:
                    import tempfile
                    import os
                except ImportError:
                    logger.error("필수 모듈을 import할 수 없습니다.")
                    self._silent("필수 모듈을 불러오지 못했습니다")
                    return
                
                try:
                    import pygame
                    pygame_available = True
                except ImportError:
                    pygame_available = False
                    logger.warning("pygame이 설치되지 않았습니다. Windows 기본 오디오를 사용합니다.")
                
                # API 서버에 요청
                try:
                    # GPT-SoVITS API 형식에 맞게 요청
                    # 엔드포인트는 루트(/)이고, refer_wav_path를 사용
                    api_endpoint = self._api_url.rstrip('/tts') if self._api_url.endswith('/tts') else self._api_url.rstrip('/')
                    if not api_endpoint.endswith('/'):
                        api_endpoint += '/'
                    
                    # 참조 오디오 경로를 절대 경로로 변환
                    ref_audio_abs_path = str(Path(self._ref_audio_path).resolve()) if self._ref_audio_path else None
                    
                    # 참조 오디오의 텍스트 찾기 (2-name2text.txt에서)
                    prompt_text = ""
                    if self._ref_audio_path:
                        try:
                            ref_audio_name = Path(self._ref_audio_path).stem
                            name2text_file = Path(self._ref_audio_path).parent.parent / "2-name2text.txt"
                            if name2text_file.exists():
                                with open(name2text_file, 'r', encoding='utf-8') as f:
                                    for line in f:
                                        if line.startswith(ref_audio_name):
                                            parts = line.strip().split('|', 1)
                                            if len(parts) > 1:
                                                prompt_text = parts[1].strip()
                                                break
                        except Exception as e:
                            logger.debug(f"참조 텍스트 로드 실패: {e}")
                    
                    # prompt_text가 없으면 기본값 사용
                    if not prompt_text:
                        prompt_text = "안녕하세요"  # 기본값
                    
                    logger.debug(f"GPT-SoVITS API 요청: text={text[:50]}..., refer_wav_path={ref_audio_abs_path}, prompt_text={prompt_text}")
                    
                    response = requests.post(
                        api_endpoint,
                        json={
                            "text": text,
                            "text_language": "ko",  # 한국어
                            "refer_wav_path": ref_audio_abs_path,
                            "prompt_text": prompt_text,
                            "prompt_language": "ko"  # 한국어
                        },
                        timeout=60,  # 타임아웃 증가 (모델 추론 시간 고려)
                        stream=False  # 스트리밍 비활성화
                    )
                    
                    if response.status_code == 200:
                        # 오디오 데이터 받기
                        audio_data = response.content
                        
                        if not audio_data or len(audio_data) < 100:
                            logger.error(f"GPT-SoVITS API 응답이 비어있거나 너무 짧습니다: {len(audio_data) if audio_data else 0} bytes")
                            self._silent("음성 서버가 빈 오디오를 돌려줬습니다")
                            return
                        
                        # 임시 파일로 저장
                        with tempfile.NamedTemporaryFile(suffix='.wav', delete=False) as tmp_file:
                            tmp_file.write(audio_data)
                            tmp_path = tmp_file.name
                        
                        logger.debug(f"오디오 파일 저장 완료: {tmp_path} ({len(audio_data)} bytes)")
                        
                        # pygame으로 재생
                        if pygame_available:
                            pygame.mixer.init()
                            pygame.mixer.music.load(tmp_path)
                            pygame.mixer.music.play()
                            while pygame.mixer.music.get_busy():
                                pygame.time.wait(100)
                            pygame.mixer.quit()
                        else:
                            # pygame이 없으면 다른 방법 시도
                            import subprocess
                            import platform
                            if platform.system() == "Windows":
                                import winsound
                                winsound.PlaySound(tmp_path, winsound.SND_FILENAME)
                            else:
                                subprocess.run(["aplay", tmp_path], check=False)
                        
                        # 임시 파일 삭제
                        try:
                            os.unlink(tmp_path)
                        except:
                            pass
                    else:
                        logger.error(f"GPT-SoVITS API 오류: {response.status_code} - {response.text}")
                        self._silent(f"음성 서버가 오류를 돌려줬습니다 ({response.status_code})")

                except requests.exceptions.ConnectionError as e:
                    logger.error(f"GPT-SoVITS API 서버에 연결할 수 없습니다: {e}")
                    self._silent("음성 서버에 연결하지 못했습니다")
                except requests.exceptions.Timeout as e:
                    logger.error(f"GPT-SoVITS API 서버 응답 시간 초과 (60초): {e}")
                    logger.warning("서버가 모델을 로드하는 중일 수 있습니다. 잠시 후 다시 시도하세요.")
                    self._silent("음성 서버 응답이 없습니다(모델 로딩 중일 수 있음)")
                except requests.exceptions.ChunkedEncodingError as e:
                    logger.error(f"GPT-SoVITS API 응답 수신 중 오류: {e}")
                    self._silent("음성 데이터를 받는 중 끊겼습니다")
                except requests.exceptions.RequestException as e:
                    logger.error(f"GPT-SoVITS API 서버 오류: {e}")
                    self._silent("음성 서버 요청이 실패했습니다")

            else:
                logger.error("GPT-SoVITS가 초기화되지 않았습니다.")
                self._silent("고품질 음성이 초기화되지 않았습니다")

        except Exception as e:
            logger.error(f"GPT-SoVITS 음성 재생 오류: {e}")
            import traceback
            traceback.print_exc()
            self._silent("음성 재생 중 오류가 발생했습니다")
    
    def stop(self):
        """음성 재생 중지"""
        # pygame 재생 중지
        try:
            import pygame
            if pygame.mixer.get_init():
                pygame.mixer.music.stop()
                pygame.mixer.quit()
        except:
            pass
        self.is_speaking = False



