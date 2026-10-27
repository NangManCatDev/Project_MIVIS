# -*- coding: utf-8 -*-
"""로컬 STT 엔진 검사.

모델을 실제로 올리는 검사는 **GPU 와 1GB 다운로드**를 요구하므로 기본으로 돌리지 않는다.
여기서 지키는 것은 그 바깥의 계약이다 — 설정 해석, 어휘 프롬프트, 입력 판별,
그리고 **실패가 성공처럼 보이지 않는가**.

실제 인식까지 보려면:  python tests/test_stt_engine.py --real
"""
import io
import os
import struct
import sys
import wave

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8")

from main.speech.stt_engine import MIN_PCM_BYTES, SttEngine  # noqa: E402

_fail = []


def ok(cond, what, extra=""):
    print(("  OK   " if cond else "  FAIL ") + what + (" | " + str(extra) if extra else ""))
    if not cond:
        _fail.append(what)


def engine(**stt):
    return SttEngine(lambda: {"stt": stt})


def pcm(seconds=1.0, rate=16000):
    """무음 16-bit 모노 PCM."""
    return b"\x00\x00" * int(rate * seconds)


print("[1] 설정 해석")
ok(engine().enabled, "기본은 켜짐")
ok(not engine(enabled=False).enabled, "enabled=False 면 꺼짐")
for v in ("false", "0", "off", "끔", "꺼짐", "FALSE"):
    ok(not engine(enabled=v).enabled, "문자열 %r 도 꺼짐으로 읽는다" % v)
ok(engine(enabled="true").enabled, "문자열 'true' 는 켜짐")

print("\n[2] 모델 선택 — CPU 에서 int8_float16 을 고르지 않는다")
e = engine(model="medium", device="cpu")
ok(e._key() == ("medium", "cpu", "int8"), "cpu 면 compute_type 이 int8", e._key())
ok(engine(device="cpu", compute_type="float32")._key()[2] == "float32",
   "명시한 compute_type 은 그대로 쓴다")

print("\n[3] 어휘 프롬프트 (실측상 정확도를 가장 크게 바꾼 손잡이)")
ok(engine().prompt() is None, "어휘가 없으면 프롬프트도 없다(빈 문자열이 아니다)")
ok(engine(vocabulary=[]).prompt() is None, "빈 목록도 None")
ok(engine(vocabulary=["NVRAM", "LCL"]).prompt() == "NVRAM, LCL", "목록을 쉼표로 잇는다")
ok(engine(vocabulary="NVRAM, LCL").prompt() == "NVRAM, LCL", "문자열도 받는다")
ok(engine(vocabulary=["A", "", "  ", "B"]).prompt() == "A, B", "빈 항목은 버린다")
p = engine(vocabulary=["가나다"] * 300).prompt()
ok(p is not None and len(p) <= 400,
   "프롬프트가 길면 자른다 — Whisper 창(224토큰)을 넘기면 조용히 앞이 잘린다", len(p))
ok(engine(vocabulary=["X"]).prompt("추가어") == "X, 추가어", "호출 시 어휘를 더할 수 있다")

print("\n[4] 입력 판별 — **깨진 입력을 '말이 없었다' 로 만들지 않는다**")
conv = SttEngine._as_input
ok(conv(b"not audio at all", 16000) is None, "짧은 쓰레기는 거절한다")
ok(conv(b"\x00" * (MIN_PCM_BYTES - 2), 16000) is None, "100ms 미만은 발화가 아니다")
ok(conv(b"\x00" * (MIN_PCM_BYTES + 1), 16000) is None, "홀수 바이트는 16-bit PCM 이 아니다")
arr = conv(pcm(1.0), 16000)
ok(arr is not None and len(arr) == 16000, "정상 PCM 은 통과한다", None if arr is None else len(arr))
ok(str(conv("C:/x/y.wav", 16000)) == "C:/x/y.wav", "경로는 그대로 넘긴다")

print("\n[5] 리샘플 — 16kHz 가 아니면 맞춰 보낸다")
a = conv(pcm(1.0, rate=22050), 22050)
ok(a is not None and abs(len(a) - 16000) <= 2, "22050Hz → 16000 샘플", None if a is None else len(a))

print("\n[6] WAV 바이트도 받는다")
buf = io.BytesIO()
with wave.open(buf, "wb") as w:
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
    w.writeframes(pcm(0.5))
a = conv(buf.getvalue(), 16000)
ok(a is not None and abs(len(a) - 8000) <= 2, "WAV 헤더를 읽어 프레임만 쓴다",
   None if a is None else len(a))

print("\n[7] 못 쓸 때의 태도 — 앱을 죽이지 않는다")
off = engine(enabled=False)
ok(not off.available, "꺼져 있으면 available=False")
r = off.transcribe(pcm(1.0))
ok(r["ok"] is False and r["text"] == "", "꺼진 엔진은 실패를 실패라고 답한다", r.get("error"))
ok("error" in r, "사유가 붙는다")

print("\n[8] 성공과 침묵을 구분한다")
# ok:True + text:"" 는 '들었는데 말이 없었다'. ok:False 는 '음성이 아니었다'.
# 이 둘이 섞이면 화면이 "다시 말해 주세요" 와 "연결을 확인하세요" 를 못 가른다.
src = io.open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "..", "main", "speech", "stt_engine.py"), encoding="utf-8").read()
ok('"error": "음성이라고 볼 수 없는 입력이다"' in src, "음성이 아닌 입력에는 전용 사유가 있다")
ok("MIN_PCM_BYTES" in src, "최소 길이 상수가 코드에 있다")
# ⚠ 문자열 등장 여부가 아니라 **호출**을 본다. 이 모듈의 docstring 은
# recognize_google 을 왜 대체하는지 설명하느라 그 이름을 적고 있다.
ok("recognize_google(" not in src, "구글로 나가는 경로를 호출하지 않는다(§2.2 근거 보존)")

print()
print("[8-2] 회귀 — 무음에 프롬프트가 받아적히지 않는다")
# 실측 사고: vad_filter 를 끄면 1초 무음에 'GSC 개루프, 웨어 레벨링' 이 나왔다.
# PTT 를 눌렀다 말을 안 하면 **하지도 않은 명령**이 MIVIS 로 들어간다.
ok("vad_filter=bool(" in src, "vad_filter 가 기본 켜짐이다")
ok("NO_SPEECH_MAX" in src, "no_speech_prob 그물이 있다")
ok("_drop_prompt_echo" in src, "프롬프트 메아리를 걸러내는 마지막 그물이 있다")

ee = engine(vocabulary=["NVRAM", "LCL 필터", "PSIM"])
ok(ee._drop_prompt_echo("NVRAM, LCL 필터", None) == "", "어휘만 나열된 결과는 버린다")
ok(ee._drop_prompt_echo("PSIM 시뮬 돌려줘", None) == "PSIM 시뮬 돌려줘",
   "어휘가 섞인 **진짜 문장**은 남긴다")
ok(ee._drop_prompt_echo("NVRAM", None) == "NVRAM",
   "한 낱말은 남긴다 — 사람이 그렇게 말할 수 있다")

print()
print("[8-3] 회귀 — 잔향에서 어휘 낱말이 지어져 나오지 않는다")
# 실측 사고(2026-08-20 전이중 실험): 잔향밖에 없는 소리에서 'GSC 개루프' 가 나와
# **대화에 들어갔다**. no_speech 가 0.547 이라 당시 문턱 0.6 을 아슬아슬하게 밑돌았다.
#             RMS            no_speech      avg_logprob
#   실제 발화  0.082~0.089    0.007~0.025    -0.21 ~ -0.30
#   잔향       0.0007~0.0016  0.547~0.681    -0.93 ~ -1.13
from main.speech.stt_engine import MIN_AVG_LOGPROB, MIN_SPEECH_RMS, NO_SPEECH_MAX  # noqa: E402

ok(NO_SPEECH_MAX <= 0.5, "no_speech 문턱이 실측 잔향(0.547)보다 아래다", NO_SPEECH_MAX)
ok(0.0016 < MIN_SPEECH_RMS < 0.082,
   "RMS 문턱이 잔향과 발화 사이에 있다", MIN_SPEECH_RMS)
ok(-1.13 < MIN_AVG_LOGPROB < -0.30,
   "logprob 문턱이 잔향과 발화 사이에 있다", MIN_AVG_LOGPROB)
ok("MIN_AVG_LOGPROB" in src and "avg_logprob" in src, "logprob 그물이 코드에 걸려 있다")
ok("quiet" in src, "조용한 입력은 quiet 로 표시해 돌려준다")

print()
print("[8-4] 조용한 입력은 모델을 부르지 않는다")
qe = engine(model="medium", language="ko")
# 무음 2초 — RMS 0. 모델을 안 부르므로 GPU 없이도 빠르게 끝나야 한다.
qr = qe.transcribe(pcm(2.0))
if qe.available:
    ok(qr["ok"] and qr["text"] == "", "조용하면 성공 + 빈 문자열", qr.get("quiet"))
    ok(qr.get("quiet") is True, "quiet 표시가 붙는다")
else:
    ok(True, "faster-whisper 가 없어 건너뜀")

if "--real" in sys.argv:
    print("\n[9] 실제 모델 (GPU · 모델 다운로드 필요)")
    e = engine(model=os.environ.get("STT_MODEL", "medium"), language="ko",
               vocabulary=["NVRAM", "DcLinkOvThresh", "LCL 필터", "PSIM"])
    ok(e.available, "faster-whisper 가 있다")
    if e.available:
        ok(e.warm(), "모델이 올라간다")
        r = e.transcribe(pcm(1.0))
        ok(r["ok"], "무음도 성공으로 처리한다(말이 없었을 뿐)", r)
        ok(r["text"] == "" or len(r["text"]) < 20, "무음에서 긴 환각이 나오지 않는다", r["text"])
        e.close()

print()
print("결과: " + ("전부 통과" if not _fail else "*** 실패 있음 ***"))
sys.exit(0 if not _fail else 1)
