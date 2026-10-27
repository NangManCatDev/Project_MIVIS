# -*- coding: utf-8 -*-
"""FCM 웨이크 — 폰을 깨우기만 하고 내용은 tailnet 에서 인출한다(설계서 §2.2 · §7.3 · F-6).

이 층에서 조용히 잘못될 수 있는 것들:
  ① 페이로드에 제목·본문이 실리면 업무 내용이 **Google 을 경유한다**. 이 구조의 목적
     (b) 가 통째로 무너지는데 화면에서는 아무 차이도 안 보인다 — 오히려 알림이 더
     예뻐 보인다. 그래서 코드로 막고, 그 막이가 살아 있는지 여기서 본다.
  ② 폰을 재설치하면 옛 토큰은 **영원히** 실패한다. 안 지우면 실패가 쌓이고 진짜 고장이
     그 소음에 묻힌다. 반대로 지하철에서 끊긴 걸로 지우면 멀쩡한 폰이 알림을 잃는다.
  ③ access token 캐시가 안 먹으면 이벤트마다 구글에 왕복이 하나 더 붙는다.
     (google-auth 의 expiry 는 naive UTC 라 그냥 timestamp() 하면 KST 에서 9시간 과거다)
  ④ 전송이 발행 스레드를 막으면 MIVIS 본체가 알림 때문에 느려진다.
  ⑤ 자격증명이 없는데 "보냈다"고 답하면 사용자는 폰만 붙잡고 원인을 못 찾는다.
"""
import hmac
import io
import json
import logging
import os
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, ".")

_STATE = tempfile.mkdtemp(prefix="mivis-pushtest-")
os.environ["MIVIS_STATE_DIR"] = _STATE      # 실데이터 격리 (characters/·config.json 불가침)

from main.mobile import mobile_push as mp
from main.mobile.mobile_push import (MobilePush, TokenBook, PushPayloadError, PushStoreError,
                              WAKE_KEYS, wake_payload, jwt_assertion)

logging.disable(logging.CRITICAL)
ok = True

TOKEN = "t" * 40
TS = "2026-08-19T18:26:00+09:00"

# 설계서 §7.2 의 실제 이벤트. 제목·요약이 붙어 있는 그대로 넣어 본다.
EVENT = {
    "id": "e2",
    "cat": "작업",
    "ts": TS,
    "unread": True,
    "title": "NVRAM 파라미터 테이블 diff 완료",
    "sub": "851 u16 · 100 f32 대조 — 변경 12건, 타입 불일치 2건",
    "acts": [{"label": "결과 열기", "kind": "prim", "action": "job:job_0819_nvram_diff"}],
}
SECRETS = ("NVRAM", "851", "12건", "불일치", "job_0819")


def check(label, cond, extra=""):
    global ok
    print(("  OK   " if cond else "  FAIL ") + label + ((" | " + str(extra)) if extra else ""))
    if not cond:
        ok = False


def wait_for(fn, sec=3.0):
    end = time.time() + sec
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.02)
    return bool(fn())


class FakeCreds:
    """access token 발급을 대신한다 — 검사에 네트워크를 끌어들이지 않는다."""
    project_id = "mivis-test"
    mode = "fake"

    def __init__(self):
        self.mints = 0

    def access_token(self):
        self.mints += 1
        return "at-1"


class FakeFcm:
    """FCM 대역. 토큰별로 답을 정해 두고, 나간 요청을 전부 기록한다."""

    def __init__(self, rules=None, delay=0.0):
        self.rules = dict(rules or {})
        self.delay = delay
        self.reqs = []

    def __call__(self, url, headers, payload):
        if self.delay:
            time.sleep(self.delay)
        self.reqs.append((url, dict(headers), json.loads(json.dumps(payload, ensure_ascii=False))))
        return self.rules.get(payload["message"]["token"], (200, {"name": "projects/x/messages/1"}))


UNREGISTERED = (404, {"error": {"code": 404, "status": "NOT_FOUND",
                                "message": "Requested entity was not found.",
                                "details": [{"errorCode": "UNREGISTERED"}]}})
NO_NETWORK = (0, {"error": {"message": "지금 인터넷이 없다"}})


def fresh_store(name, cfg=None, post=None, live=True):
    store = MobilePush(Path(_STATE) / name, cfg or {}, http_post=post)
    if live:                       # 자격증명이 있는 것처럼 세운다
        store.creds = FakeCreds()
        store.reason = ""
    return store


print("\n[1] 페이로드 — 업무 내용이 Google 을 지나가지 않는가")

data = wake_payload(EVENT)
check("웨이크는 정확히 네 키뿐이다(id·cat·ts·peek)",
      sorted(data.keys()) == sorted(WAKE_KEYS), data)
blob = json.dumps(data, ensure_ascii=False)
leaked = [s for s in SECRETS if s in blob]
check("★ 제목·요약·수치가 한 조각도 실리지 않는다", not leaked, leaked)
check("peek 는 원문이 아니라 무해한 라벨이다", data["peek"] == "작업 완료", data["peek"])
check("id 는 그대로 간다(폰이 이걸로 내용을 인출한다)", data["id"] == "e2", data)
check("ts 도 그대로", data["ts"] == TS, data)

sneaky = wake_payload(dict(EVENT, peek="NVRAM diff 12건 변경"))
check("★ 이벤트가 제목을 peek 에 실어 보내도 버린다",
      sneaky["peek"] == "작업 완료", sneaky["peek"])
check("정해 둔 안전 문구는 통과한다",
      wake_payload(dict(EVENT, peek="새 메시지"))["peek"] == "새 메시지")

# 예전엔 모르는 분류를 '기타'로 접어 내보냈다. 그건 계약(§7.2·§7.3·F-6, v9 CATS)에 없는
# 값이고 폰에 그런 채널이 없다 — 없는 채널로 간 알림은 Android 가 조용히 버린다. 즉
# "보냈다"고 세어 놓고 폰에는 아무것도 안 뜨는 상태였다. 지금은 거절한다.
folded = ""
try:
    folded = wake_payload(dict(EVENT, cat="2번 펌프 기동 지연"))["cat"]
except PushPayloadError:
    folded = ""
check("★ 모르는 분류는 웨이크를 만들지 않는다(폰에 '기타' 채널이 없어 조용히 버려진다)",
      folded == "", folded)
check("★ 모르는 분류를 아는 넷 중 하나로 갈아 끼우지도 않는다(꺼 둔 채널로 새면 안 된다)",
      folded not in mp.CATS, folded)
badfcm = FakeFcm()
noisy_cat = fresh_store("badcat", post=badfcm)
noisy_cat.book.add("dev1")
check("모르는 분류가 와도 발행 쪽이 죽지 않는다(wake 가 False 로 답한다)",
      noisy_cat.wake(dict(EVENT, id="ex1", cat="2번 펌프")) is False)
check("그래서 아무것도 안 나간다", badfcm.reqs == [], badfcm.reqs)
noisy_cat.stop()

for c in ("대화", "작업", "일정", "시스템"):
    if wake_payload(dict(EVENT, cat=c))["cat"] != c:
        check("아는 분류 %s 는 그대로" % c, False)
check("아는 분류 넷은 그대로 간다", True)

try:
    wake_payload(dict(EVENT, id="아무 문장이나 id 로"))
    bad = False
except PushPayloadError:
    bad = True
check("실을 수 없는 id 는 다듬지 않고 거절한다(엉뚱한 걸 인출하게 만들지 않는다)", bad)

try:
    mp._assert_wake_only({"id": "e2", "cat": "작업", "ts": TS, "peek": "작업 완료",
                          "title": "NVRAM 파라미터 테이블 diff 완료"})
    guarded = False
except PushPayloadError as e:
    guarded = "title" in str(e)
check("★ 허용 키 밖의 것이 섞이면 전송 직전에 예외로 세운다", guarded)

check("빈 ts 는 지금 시각으로 갈음하고 웨이크는 보낸다",
      len(wake_payload(dict(EVENT, ts=""))["ts"]) > 10)
check("대화·시스템만 high 로 보낸다(F-6 채널 우선순위)",
      mp._priority("대화") == "high" and mp._priority("시스템") == "high"
      and mp._priority("작업") == "normal" and mp._priority("일정") == "normal")

msg = mp._message("dev1", data, "normal")["message"]
check("★ notification 블록을 만들지 않는다(넣는 순간 제목·본문이 실린다)",
      "notification" not in msg, list(msg.keys()))
check("data 전용 메시지다", set(msg["data"]) == set(WAKE_KEYS), msg["data"])
check("오래된 웨이크는 만료시킨다(며칠 뒤 도착해 봐야 이미 읽은 항목이다)",
      msg["android"]["ttl"].endswith("s"), msg["android"])
# F-6 의 'group key' 는 폰이 알림을 묶는 방식(setGroup)이지 FCM 의 collapse_key 가 아니다.
# collapse_key 는 '미전달 메시지 대체'라, 폰이 Doze/오프라인인 동안 같은 키의 웨이크는
# 마지막 한 건만 남고 구글이 나머지를 버린다. 웨이크에는 id 하나뿐이라 폰은 버려진
# 이벤트의 **존재 자체를 모른다** — 밤새 쌓인 알림이 아침에 한 건으로 줄어 있다.
check("★ collapse_key 를 싣지 않는다(구글이 나머지를 버려도 폰은 그 사실조차 모른다)",
      "collapse_key" not in msg["android"], msg["android"])
for c in mp.CATS:
    if "collapse_key" in mp._message("d", wake_payload(dict(EVENT, cat=c)), "normal"
                                     )["message"]["android"]:
        check("분류 %s 에도 collapse_key 가 없다" % c, False)
check("분류 넷 어디에도 collapse_key 가 없다", True)


print("\n[2] 등록부 — 파일에 남고 중복이 없는가")

book_path = Path(_STATE) / "book" / mp.TOKEN_FILE
book = TokenBook(book_path)
check("처음엔 비어 있다", book.count() == 0)
check("등록하면 새 기기라고 답한다", book.add("dev1") is True)
check("같은 토큰 재등록은 갱신만(폰은 켤 때마다 등록을 다시 부른다)",
      book.add("dev1") is False and book.count() == 1)
book.add("dev2", "android")
check("다른 기기는 따로 쌓인다", book.count() == 2)
check("파일로 남는다(앱을 껐다 켜도 알림이 계속 온다)", book_path.is_file())

again = TokenBook(book_path)
check("다시 읽어도 그대로다", sorted(again.tokens()) == ["dev1", "dev2"], again.tokens())
check("등록 해제", again.remove("dev2") and again.count() == 1)
check("없는 토큰 해제는 조용히 False", again.remove("없다") is False)
try:
    book.add("   ")
    empty_ok = False
except ValueError:
    empty_ok = True
check("빈 토큰은 거절한다(등록됐다고 답해 놓고 못 보내면 안 된다)", empty_ok)

try:
    book.add("x" * (mp.MAX_TOKEN_LEN + 1))
    long_ok = False
except ValueError:
    long_ok = True
check("말도 안 되게 긴 토큰도 거절한다", long_ok)

broken = Path(_STATE) / "broken" / mp.TOKEN_FILE
broken.parent.mkdir(parents=True, exist_ok=True)
broken.write_text("{ 반쯤 쓰다 만 파일", encoding="utf-8")
check("깨진 등록부로 앱을 세우지 않는다(폰이 다시 등록하면 복구된다)",
      TokenBook(broken).count() == 0)

# 문법은 멀쩡한데 **모양**이 다른 파일들. 예전엔 try 가 json.loads 까지만 감싸서 전부
# AttributeError 가 났고, 그 예외가 MobilePush.__init__ 밖으로 새어 게이트웨이의 push
# 모듈 등록이 통째로 실패했다 — 등록부 한 줄 때문에 알림 기능 전체를 잃었다.
for i, shape in enumerate(("[]", "null", "123", '"hello"', '{"tokens":"abc"}',
                           '{"tokens":["abc"]}', '{"tokens":[null]}', '{"tokens":null}')):
    p = Path(_STATE) / ("shape%d" % i) / mp.TOKEN_FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(shape, encoding="utf-8")
    try:
        got = TokenBook(p).count()
    except Exception as e:
        got = "%s: %s" % (type(e).__name__, e)
    if got != 0:
        check("★ 모양이 다른 등록부(%s)로도 죽지 않는다" % shape, False, got)
check("★ 모양이 다른 등록부 여덟 가지 전부 빈 등록부로 시작한다(죽지 않는다)", True)
mixed = Path(_STATE) / "mixed" / mp.TOKEN_FILE
mixed.parent.mkdir(parents=True, exist_ok=True)
mixed.write_text(json.dumps({"version": 1, "tokens": ["쓰레기", {"token": "dev9"}, 7]}),
                 encoding="utf-8")
check("알아볼 수 있는 항목만 건져 온다(나머지는 건너뛴다)",
      TokenBook(mixed).tokens() == ["dev9"], TokenBook(mixed).tokens())

# 저장 실패는 실패다. 상태 폴더 자리에 파일이 있으면 mkdir 이 안 된다.
blocked_dir = Path(_STATE) / "blocked-book"
blocked_dir.write_text("나는 폴더가 아니라 파일이다", encoding="utf-8")
blocked = TokenBook(blocked_dir / mp.TOKEN_FILE)
try:
    said = blocked.add("dev1")
except PushStoreError as e:
    said = "PushStoreError"
check("★ 저장 못 하면 add 가 성공이라고 답하지 않는다(폰은 등록됐다고 믿는데 알림이 영영 안 온다)",
      said == "PushStoreError", said)
check("정말로 파일이 안 생겼다", not (blocked_dir / mp.TOKEN_FILE).exists())
check("재시작하면 등록 기기 0대다(그래서 성공이라 하면 안 됐다)",
      TokenBook(blocked_dir / mp.TOKEN_FILE).count() == 0)
try:
    blocked.remove("dev1")
    rm_said = "조용히 True/False"
except PushStoreError:
    rm_said = "PushStoreError"
check("등록 해제도 저장 못 하면 실패라고 말한다(안 그러면 재시작하며 되살아난다)",
      rm_said == "PushStoreError", rm_said)
try:
    blocked.add("dev2")            # 메모리에는 남는다(이번 실행 동안은 알림이 간다)
except PushStoreError:
    pass
try:
    dropped_ok = blocked.drop("dev2", "UNREGISTERED")
except PushStoreError as e:
    dropped_ok = "예외가 샜다: %s" % e
check("★ 죽은 토큰 정리(drop)는 저장 실패를 삼킨다(전송 루프 한가운데라 여기서 예외가 "
      "나면 남은 기기들이 이번 웨이크를 통째로 잃는다)",
      dropped_ok is True, dropped_ok)


print("\n[3] 자격증명 — 없으면 조용히 비활성, 있으면 캐시하는가")

silent = MobilePush(Path(_STATE) / "silent", {})
check("서비스 계정이 없으면 비활성이다", not silent.enabled)
check("왜 못 보내는지 사유가 남는다(화면에서 원인을 찾을 수 있게)",
      "service_account" in silent.reason, silent.reason)
check("★ 비활성일 때 wake 는 보냈다고 답하지 않는다", silent.wake(EVENT) is False)
off = MobilePush(Path(_STATE) / "off", {"enabled": False})
check("설정에서 끄면 그 사유가 나온다", "꺼져 있음" in off.reason, off.reason)
# config.json 은 사람이 손으로 고치는 파일이라 "false"·0 이 흔하다. 예전엔 `is False` 만
# 봐서, 껐다고 생각한 사용자에게 알림이 계속 갔다.
for raw in ("false", "False", "0", 0, "off", "끔", "no"):
    o = MobilePush(Path(_STATE) / "off2", {"enabled": raw})
    if "꺼져 있음" not in o.reason:
        check("★ enabled=%r 도 끈 것으로 본다" % (raw,), False, o.reason)
check("★ enabled 가 \"false\"·0·\"끔\" 이어도 꺼진다(껐다고 믿는데 알림이 오면 안 된다)", True)
for raw in (True, "true", 1, "on", None):
    o = MobilePush(Path(_STATE) / "on2", {"enabled": raw})
    if "꺼져 있음" in o.reason:
        check("enabled=%r 는 켠 것으로 본다" % (raw,), False, o.reason)
check("켜 둔 값은 그대로 켠 것으로 본다", True)
missing = MobilePush(Path(_STATE) / "gone", {"service_account": "없는파일.json",
                                             "project_id": "p"})
check("파일이 없으면 경로까지 말한다", "없음" in missing.reason, missing.reason)

# 로그 도배 방지 — 미설정 로그는 **한 번만**
class Recorder(logging.Handler):
    def __init__(self):
        logging.Handler.__init__(self)
        self.lines = []

    def emit(self, record):
        try:
            self.lines.append(record.getMessage())
        except Exception:
            pass


rec = Recorder()
logging.disable(logging.NOTSET)
mp.logger.addHandler(rec)
mp.logger.setLevel(logging.DEBUG)
noisy = MobilePush(Path(_STATE) / "noisy", {})
for i in range(5):
    noisy.wake(dict(EVENT, id="e%d" % i))
mp.logger.removeHandler(rec)
logging.disable(logging.CRITICAL)
check("★ 'FCM 미설정' 로그는 한 번만 난다(이벤트마다 남기면 로그가 도배된다)",
      len([l for l in rec.lines if "FCM 미설정" in l]) == 1,
      [l for l in rec.lines if "FCM" in l])

creds = mp._Credentials("p", Path("x.json"), "svc@x.iam", "KEY", mp.GOOGLE_TOKEN_URI, "stdlib")
mints = []
creds._mint = lambda: (mints.append(1), ("tok-1", time.time() + 3600))[1]
check("첫 호출에 발급한다", creds.access_token() == "tok-1" and len(mints) == 1)
check("★ 두 번째부터는 캐시를 쓴다(이벤트마다 구글 왕복을 붙이지 않는다)",
      creds.access_token() == "tok-1" and len(mints) == 1, mints)
creds._exp = time.time() + 30
creds.access_token()
check("만료 60초 전이면 미리 갈아 끼운다", len(mints) == 2, mints)

# google-auth 의 expiry 는 naive UTC — 그냥 timestamp() 하면 KST 에서 9시간 과거다
naive = (datetime.now(timezone.utc) + timedelta(hours=1)).replace(tzinfo=None)
check("★ naive UTC 만료를 로컬 시각으로 오독하지 않는다(오독하면 캐시가 늘 만료다)",
      abs(mp._expiry_ts(naive) - (time.time() + 3600)) < 60,
      mp._expiry_ts(naive) - time.time())
aware = datetime.now(timezone.utc) + timedelta(hours=1)
check("tz 가 붙어 있으면 그대로 쓴다",
      abs(mp._expiry_ts(aware) - (time.time() + 3600)) < 60)
check("만료를 모르면 1시간으로 본다", abs(mp._expiry_ts(None) - (time.time() + 3600)) < 5)

# 401 을 받고도 캐시를 안 버리면 만료 시각을 믿는 동안(최대 한 시간) 모든 웨이크가 같은
# 죽은 토큰으로 나가 전부 실패한다. 캐시를 버릴 손잡이가 있어야 한다.
creds.invalidate()
check("★ invalidate() 하면 다음 호출이 다시 발급한다(401 을 받고도 한 시간을 버티면 안 된다)",
      creds.access_token() == "tok-1" and len(mints) == 3, mints)

# 상대경로는 cwd 가 아니라 상태 폴더 기준이다 — cwd 는 `python run.py` 와 exe 가 다르다.
# (서명 라이브러리가 없는 PC 에서는 자격증명이 아예 안 서므로 이 묶음을 건너뛴다 —
#  남의 환경 때문에 이 검사가 빨개지면 안 된다. 그 경로는 [8] 이 따로 본다.)
CAN_SIGN = bool(mp._signer_mode()[0])
sa_dir = Path(_STATE) / "sa-home"
sa_dir.mkdir(parents=True, exist_ok=True)
(sa_dir / "sa.json").write_text(json.dumps({
    "client_email": "svc@x.iam.gserviceaccount.com", "private_key": "KEY",
    "project_id": "mivis-rel"}), encoding="utf-8")
check("상태 폴더에 없으면 찾은 경로를 사유에 적는다",
      str(Path(_STATE) / "sa-none") in mp._load_credentials(
          {"service_account": "sa.json"}, Path(_STATE) / "sa-none")[1],
      mp._load_credentials({"service_account": "sa.json"}, Path(_STATE) / "sa-none")[1])
check("★ 상대경로를 cwd 로 풀지 않는다(레포 루트에 우연히 같은 이름이 있어도 안 집는다)",
      str(Path.cwd()) not in mp._load_credentials(
          {"service_account": "sa.json"}, Path(_STATE) / "sa-none")[1],
      mp._load_credentials({"service_account": "sa.json"}, Path(_STATE) / "sa-none")[1])

if not CAN_SIGN:
    print("  OK   서명 라이브러리가 없어 자격증명 재확인 묶음을 건너뛴다")
else:
    rel_creds, rel_why = mp._load_credentials({"service_account": "sa.json"}, sa_dir)
    check("★ 상대경로를 상태 폴더 기준으로 푼다(cwd 는 run.py 와 exe 가 다르다)",
          rel_creds is not None and rel_creds.project_id == "mivis-rel", rel_why)
    check("절대경로는 그대로 쓴다",
          mp._load_credentials({"service_account": str(sa_dir / "sa.json")}, Path(_STATE))[0]
          is not None)

    # 설정을 나중에 넣어도 재시작 전까지 '지정되지 않음'이던 문제. 물어볼 때 다시 본다.
    late_cfg = {}
    late = MobilePush(sa_dir, dict(late_cfg), cfg_provider=lambda: dict(late_cfg))
    check("처음엔 지정되지 않음이다", late.enabled is False and "지정되지 않음" in late.reason,
          late.reason)
    late_cfg["service_account"] = "sa.json"      # 사용자가 설정 화면에서 넣었다
    late._cred_checked_at = 0.0                  # 재확인 간격만 앞당긴다(디스크는 그때 한 번)
    late_status = late.status()
    check("★ 설정을 나중에 넣으면 재시작 없이 먹는다(status 가 옛 사실을 말하면 엉뚱한 곳을 고친다)",
          late_status["enabled"] is True and late_status["project"] == "mivis-rel", late_status)
    same = late.creds
    late._cred_checked_at = 0.0
    late.status()
    check("★ 안 바뀌었으면 자격증명을 다시 세우지 않는다(캐시한 access token 이 살아 있어야 한다)",
          late.creds is same)
    late.status()
    check("재확인 간격 안에서는 아예 다시 보지 않는다(물어볼 때마다 디스크를 때리지 않는다)",
          late.refresh_credentials() is False)
    late_cfg["enabled"] = "false"                # 설정에서 끄면 그것도 곧 먹는다
    late._cred_checked_at = 0.0
    check("설정에서 끄면 다음 확인에서 꺼진다", late.status()["enabled"] is False, late.status())


print("\n[4] 전송 — 죽은 토큰만 지우는가")

fcm = FakeFcm({"dead": UNREGISTERED, "flaky": NO_NETWORK})
store = fresh_store("send", post=fcm)
for t in ("live", "dead", "flaky"):
    store.book.add(t)
res = store.send_now(EVENT)
check("살아 있는 기기에는 갔다", res["sent"] == 1, res)
check("나머지는 실패로 센다", res["failed"] == 2, res)
check("★ UNREGISTERED 토큰은 지운다(폰을 재설치하면 옛 토큰은 영영 실패한다)",
      "dead" not in store.book.tokens(), store.book.tokens())
check("★ 네트워크가 끊긴 기기는 안 지운다(지하철에서 끊긴 걸로 폰을 잃으면 안 된다)",
      "flaky" in store.book.tokens(), store.book.tokens())
check("보낸 뒤 상태가 갱신된다", store.sent == 1 and store.dropped == 1, store.status())

sent_body = json.dumps(fcm.reqs[0][2], ensure_ascii=False)
leaked = [s for s in SECRETS if s in sent_body]
check("★ 실제로 나간 요청 본문에도 업무 내용이 없다", not leaked, leaked)
check("Authorization 헤더가 붙는다", fcm.reqs[0][1].get("Authorization") == "Bearer at-1")
check("프로젝트 id 로 주소를 만든다", "mivis-test" in fcm.reqs[0][0], fcm.reqs[0][0])
check("작업 알림은 normal 우선순위",
      fcm.reqs[0][2]["message"]["android"]["priority"] == "normal")

store.send_now(dict(EVENT, id="e9", cat="대화"))
check("대화 알림은 high 우선순위(F-6)",
      fcm.reqs[-1][2]["message"]["android"]["priority"] == "high")

dead_only = fresh_store("deadonly", post=FakeFcm({"dead": UNREGISTERED}))
dead_only.book.add("dead")
res = dead_only.send_now(EVENT)
check("★ 아무에게도 못 갔으면 성공이라고 답하지 않는다", res["ok"] is False, res)
check("실패 사유를 그대로 전한다", "not found" in (res["error"] or "").lower(), res)

empty = fresh_store("empty", post=FakeFcm())
check("등록된 기기가 없으면 그렇게 답한다",
      empty.send_now(EVENT) == {"ok": False, "error": "등록된 기기가 없다",
                                "sent": 0, "failed": 0, "dropped": 0},
      empty.send_now(EVENT))

nocred = fresh_store("nocred", post=FakeFcm(), live=False)
nocred.book.add("dev1")
check("자격증명이 없으면 사유를 달아 실패로 답한다", nocred.send_now(EVENT)["ok"] is False)

# FCM 계약은 error 가 객체지만, 중간 프록시(회사 프록시·로드밸런서·tailnet 앞단)는
# {"error": "..."} 처럼 문자열을 준다. 예전엔 그걸 그대로 .get() 해서 AttributeError 가
# 났고, '알림이 왜 안 오지' 버튼이 502+사유가 아니라 **500 스택트레이스**로 답했다.
WEIRD = [
    ("error 가 문자열", (502, {"error": "upstream unavailable"}), "upstream"),
    ("details 가 문자열", (500, {"error": {"details": "boom", "message": "서버가 아프다"}}), "아프다"),
    ("details 가 문자열 목록", (500, {"error": {"details": ["boom"]}}), ""),
    ("details 가 dict", (404, {"error": {"details": {"errorCode": "UNREGISTERED"}}}), "UNREGISTERED"),
    ("error 가 목록", (500, {"error": ["a", "b"]}), ""),
    ("error 가 숫자", (500, {"error": 7}), ""),
    ("본문이 통째로 목록", (500, {"raw": ["nope"]}), "nope"),
    ("본문이 비었다", (503, {}), "503"),
    ("본문이 None", (503, None), "503"),
]
for label, resp, want in WEIRD:
    st = fresh_store("weird-" + str(abs(hash(label))), post=FakeFcm({"dev1": resp}))
    st.book.add("dev1")
    try:
        res = st.send_now(EVENT)
    except Exception as e:
        check("★ 이상한 응답(%s)에도 죽지 않는다" % label, False, "%s: %s" % (type(e).__name__, e))
        continue
    if res["ok"] is not False or not res["error"] or (want and want not in res["error"]):
        check("★ 이상한 응답(%s)을 사유로 옮긴다" % label, False, res)
check("★ 계약 밖 응답 아홉 가지에도 죽지 않고 사유를 싣는다(서버가 이상한 걸 줬다는 "
      "사실 자체가 진단 정보다)", True)
check("코드를 못 캐면 빈 문자열이다(문자열 error 에 .get 을 부르지 않는다)",
      mp._fcm_error_code({"error": "upstream unavailable"}) == "",
      repr(mp._fcm_error_code({"error": "upstream unavailable"})))
check("UNREGISTERED 는 여전히 캐낸다", mp._fcm_error_code(UNREGISTERED[1]) == "UNREGISTERED")
weird_status = fresh_store("weird-status", post=FakeFcm({"dev1": ("200", {})}))
weird_status.book.add("dev1")
try:
    ws_res = weird_status.send_now(EVENT)
except Exception as e:
    ws_res = "%s: %s" % (type(e).__name__, e)
check("상태코드가 문자열로 와도 죽지 않는다(전송 스레드에서 나는 예외는 조용하다)",
      isinstance(ws_res, dict) and ws_res["sent"] == 1, ws_res)

# 401 을 받고도 캐시를 안 버리면 최대 한 시간 동안 모든 웨이크가 같은 죽은 토큰으로 나간다.
class FlakyCreds:
    """처음 준 토큰은 죽어 있고, 다시 받으면 살아 있는 자격증명."""
    project_id = "mivis-test"
    mode = "fake"

    def __init__(self):
        self.n = 0
        self.invalidated = 0

    def access_token(self):
        self.n += 1
        return "at-%d" % self.n

    def invalidate(self):
        self.invalidated += 1


class AuthFcm:
    """at-1 은 401, 그 뒤 토큰은 통과."""

    def __init__(self, code="UNAUTHENTICATED", http=401):
        self.reqs = []
        self.code, self.http = code, http

    def __call__(self, url, headers, payload):
        self.reqs.append(headers.get("Authorization"))
        if headers.get("Authorization") == "Bearer at-1":
            return (self.http, {"error": {"code": 401, "status": self.code,
                                          "message": "Request had invalid authentication credentials."}})
        return (200, {"name": "projects/x/messages/1"})


afcm = AuthFcm()
auth_store = fresh_store("auth401", post=afcm, live=False)
auth_store.creds, auth_store.reason = FlakyCreds(), ""
auth_store.book.add("dev1")
res = auth_store.send_now(EVENT)
check("★ 401 을 받으면 캐시를 버리고 한 번 재발급해 다시 보낸다(안 그러면 한 시간 내내 실패한다)",
      res["ok"] is True and res["sent"] == 1, res)
check("정말로 캐시를 버렸다", auth_store.creds.invalidated == 1, auth_store.creds.invalidated)
check("새 토큰으로 다시 보냈다", afcm.reqs == ["Bearer at-1", "Bearer at-2"], afcm.reqs)

# 재발급해도 계속 401 이면 **무한 재시도 금지** — 자격증명 자체가 틀린 것이다.
class AlwaysAuthFcm(AuthFcm):
    def __call__(self, url, headers, payload):
        self.reqs.append(headers.get("Authorization"))
        return (401, {"error": {"status": "UNAUTHENTICATED", "message": "bad creds"}})


always = AlwaysAuthFcm()
bad_auth = fresh_store("auth401b", post=always, live=False)
bad_auth.creds, bad_auth.reason = FlakyCreds(), ""
for t in ("dev1", "dev2"):
    bad_auth.book.add(t)
res = bad_auth.send_now(EVENT)
check("★ 재발급해도 401 이면 거기서 멈춘다(무한 재시도 금지)",
      bad_auth.creds.invalidated == 1 and len(always.reqs) == 3, (bad_auth.creds.invalidated, always.reqs))
check("그리고 실패로 답한다", res["ok"] is False and res["failed"] == 2, res)
check("★ 401 로는 토큰을 지우지 않는다(내 자격증명 문제지 폰이 사라진 게 아니다)",
      sorted(bad_auth.book.tokens()) == ["dev1", "dev2"], bad_auth.book.tokens())

# 설계서 §7.3 미리보기 정책. `끔` 이면 peek 를 아예 싣지 않는다 — 폰이 감추는 건 늦다,
# 그 문자열은 이미 Google 을 지나간 뒤다.
offpeek_fcm = FakeFcm()
offpeek = fresh_store("peek-off", cfg={"peek": "끔"}, post=offpeek_fcm)
offpeek.book.add("dev1")
offpeek.send_now(EVENT)
sent_data = offpeek_fcm.reqs[-1][2]["message"]["data"]
check("★ 미리보기 '끔' 이면 peek 를 아예 안 싣는다(폰이 감추는 것으로는 늦다)",
      "peek" not in sent_data, sent_data)
check("나머지 셋은 그대로 간다(폰이 내용을 인출할 열쇠다)",
      set(sent_data) == {"id", "cat", "ts"}, sent_data)
check("정책은 status 에도 보인다(설정 화면이 사실을 말할 수 있게)",
      offpeek.status()["peek"] == "끔", offpeek.status()["peek"])
offpeek.stop()

for pol, want in (("항상", True), ("연결됐을 때만", True), ("", True), ("모르는값", True),
                  ("off", False), ("never", False), ("꺼짐", False)):
    f = FakeFcm()
    st = fresh_store("peek-" + str(abs(hash(pol))), cfg={"peek": pol}, post=f)
    st.book.add("dev1")
    st.send_now(EVENT)
    if ("peek" in f.reqs[-1][2]["message"]["data"]) is not want:
        check("미리보기 정책 %r 을 지킨다" % pol, False, f.reqs[-1][2]["message"]["data"])
    st.stop()
check("★ '연결됐을 때만' 은 라벨을 싣고 표시는 폰이 정한다(그릴 때의 연결 상태는 폰만 안다)",
      True)

peek_bg_fcm = FakeFcm()
peek_bg = fresh_store("peek-bg", cfg={"peek": "끔"}, post=peek_bg_fcm)
peek_bg.book.add("dev1")
peek_bg.wake(EVENT)
check("배경 전송도 같은 정책을 지킨다(테스트만 되고 실제는 다르면 진단이 무의미하다)",
      wait_for(lambda: peek_bg_fcm.reqs and
               "peek" not in peek_bg_fcm.reqs[-1][2]["message"]["data"]), peek_bg_fcm.reqs)
peek_bg.stop()


print("\n[5] 라우트 — 문이 잠겨 있고 토큰 값이 새지 않는가")

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient


def make_api(name):
    api = FastAPI()

    def auth(request):
        got = request.headers.get("authorization") or ""
        if not got.lower().startswith("bearer ") or not hmac.compare_digest(got[7:].strip(), TOKEN):
            raise HTTPException(status_code=401, detail="unauthorized")

    @api.exception_handler(HTTPException)
    async def _err(request, exc):        # noqa: ANN001
        return JSONResponse({"ok": False, "error": exc.detail}, status_code=exc.status_code)

    deps = SimpleNamespace(
        auth=auth,
        app=SimpleNamespace(config={"mobile": {"fcm": {}}}),
        calls=None,
        state_dir=lambda: Path(_STATE) / name,
        character=lambda: "",
        registry={},
    )
    store = mp.register(api, deps)
    return api, deps, store


api, deps, rstore = make_api("routes")
client = TestClient(api)
H = {"Authorization": "Bearer " + TOKEN}
PATHS = ("/v1/push/register", "/v1/push/unregister", "/v1/push/test")

codes = [client.post(p, json={"token": "x"}).status_code for p in PATHS]
codes.append(client.get("/v1/push/status").status_code)
check("토큰 없이 들어오면 전부 401", set(codes) == {401}, codes)
check("★ 422 가 아니다 — Request 애노테이션이 모듈 전역에서 풀린다는 증거", 422 not in codes)

r = client.post("/v1/push/register", headers=H, json={})
check("token 없는 등록은 400", r.status_code == 400, r.text)

r = client.post("/v1/push/register", headers=H, json={"token": "dev-abc", "platform": "android"})
check("등록이 된다", r.status_code == 200 and r.json()["ok"], r.text)
check("새 기기라고 알려 준다", r.json()["new"] is True and r.json()["tokens"] == 1, r.json())
check("★ 등록 응답이 '못 보내는 상태'를 숨기지 않는다(나중에 '알림이 왜 안 와'가 된다)",
      r.json()["enabled"] is False and r.json()["reason"], r.json())

r = client.post("/v1/push/register", headers=H, json={"token": "dev-abc"})
check("재등록은 갱신만", r.json()["new"] is False and r.json()["tokens"] == 1, r.json())

s = client.get("/v1/push/status", headers=H)
body = s.text
check("상태를 돌려준다", s.status_code == 200 and s.json()["tokens"] == 1, body)
check("★ 응답에 토큰 값이 실리지 않는다(개수만)", "dev-abc" not in body, body[:200])
check("왜 못 보내는지 말한다", s.json()["reason"], s.json())

r = client.post("/v1/push/test", headers=H)
check("자격증명이 없으면 테스트가 사실대로 실패한다", r.status_code == 503, r.text)
check("그 사유가 응답에 담긴다", "service_account" in r.json().get("error", ""), r.text)

rstore.creds = FakeCreds()
rstore.reason = ""
rfcm = FakeFcm()
rstore._post = rfcm
r = client.post("/v1/push/test", headers=H)
check("자격증명이 서면 테스트 웨이크가 나간다",
      r.status_code == 200 and r.json()["sent"] == 1, r.text)
check("테스트도 네 키만 싣는다",
      set(rfcm.reqs[-1][2]["message"]["data"]) == set(WAKE_KEYS), rfcm.reqs[-1][2])

# 이 store 는 이벤트 발행기에 못 붙었다(registry 에 events 가 없다). 테스트 웨이크는
# 여기서 직접 보내니 나가지만, **진짜 이벤트는 폰을 하나도 못 깨운다.** '알림이 왜 안
# 오지'를 답하는 버튼이 그걸 숨기면 그 버튼은 없느니만 못하다.
check("★ 구독을 못 했다는 사실을 테스트 응답이 숨기지 않는다",
      r.json().get("subscribed") is False and r.json().get("warning"), r.text)
check("경고에 사유가 담긴다", "이벤트" in (r.json().get("warning") or ""), r.text)
check("status 에도 같은 사실이 남는다",
      client.get("/v1/push/status", headers=H).json()["attach_reason"],
      client.get("/v1/push/status", headers=H).json()["subscribed"])

# FCM 이 계약 밖 응답을 줘도 이 버튼은 사유를 말해야 한다(500 스택트레이스가 아니라).
rstore._post = FakeFcm({"dev-abc": (502, {"error": "upstream unavailable"})})
r = client.post("/v1/push/test", headers=H)
check("★ 이상한 FCM 응답에 500 이 아니라 502+사유로 답한다",
      r.status_code == 502 and "upstream" in r.json()["error"], r.text)
rstore._post = rfcm

r = client.post("/v1/push/unregister", headers=H, json={"token": "dev-abc"})
check("등록 해제가 된다", r.json()["removed"] is True and r.json()["tokens"] == 0, r.text)
r = client.post("/v1/push/test", headers=H)
check("기기가 없으면 테스트가 그걸 말한다",
      r.status_code == 503 and "등록된 기기" in r.json()["error"], r.text)

r = client.post("/v1/push/register",
                headers=dict(H, **{"Content-Type": "application/json"}),
                content="{깨진 json")
check("망가진 본문은 400 으로 답한다", r.status_code == 400, r.text)

# 상태 폴더 자리에 파일이 있으면 등록부를 못 쓴다. 예전엔 그래도 ok:true, tokens:1 이
# 나갔다 — 폰은 등록 성공을 봤는데 파일은 없고, 재시작하면 등록 기기 0대였다.
(Path(_STATE) / "ro-routes").write_text("나는 폴더가 아니다", encoding="utf-8")
roapi, rodeps, rostore = make_api("ro-routes")
roclient = TestClient(roapi)
r = roclient.post("/v1/push/register", headers=H, json={"token": "dev-ro"})
check("★ 등록을 저장 못 하면 200 이 아니라 5xx 로 답한다(폰이 다시 시도할 수 있게)",
      r.status_code >= 500, r.text)
check("사유에 등록부 이야기가 담긴다", "등록부" in r.json().get("error", ""), r.text)
check("★ 그리고 정말로 안 남았다(재시작하면 0대)",
      TokenBook(Path(_STATE) / "ro-routes" / mp.TOKEN_FILE).count() == 0)

check("store 를 registry 에 넣는다(다른 모듈이 웨이크를 부를 수 있게)",
      deps.registry.get("push") is rstore)


print("\n[6] 배경 전송 — publish 를 막지 않는가")

slow = FakeFcm(delay=0.35)
bg = fresh_store("bg", post=slow)
bg.book.add("dev1")
t0 = time.time()
queued = bg.wake(EVENT)
elapsed = time.time() - t0
check("wake 는 큐에 넣기만 한다", queued is True)
check("★ 전송을 기다리지 않는다(기다리면 MIVIS 본체가 알림 때문에 느려진다)",
      elapsed < 0.1, "%.3f초" % elapsed)
check("백그라운드에서 실제로 나간다", wait_for(lambda: len(slow.reqs) == 1), slow.reqs)

check("같은 이벤트를 두 번 발행해도 폰은 한 번만 운다", bg.wake(EVENT) is False)
bg.wake(dict(EVENT, id="e3"))
check("다른 이벤트는 나간다", wait_for(lambda: len(slow.reqs) == 2), len(slow.reqs))
bg.stop()

# 예전엔 중복 표시를 큐에 넣기 **전에** 남겼다. 그래서 큐가 넘쳐 버려진 웨이크의 id 가
# 이미 _recent 에 박혀, 발행기가 같은 이벤트를 다시 발행해도 '중복'으로 걸러졌다 —
# 큐가 뚫린 뒤에도 그 알림은 영영 안 온다(영구 유실). 순서 한 줄이 만든 조용한 고장이다.
import queue as _queue
full_fcm = FakeFcm()
full = fresh_store("full", post=full_fcm)
full.book.add("dev1")
full._q = _queue.Queue(maxsize=1)
full._q.put(({"id": "자리채우기", "cat": "작업", "ts": TS, "peek": "작업 완료"}, "normal"))
check("큐가 꽉 차면 폐기하고 False 로 답한다", full.wake(dict(EVENT, id="lost1")) is False)
check("★ 유실을 셀 수 있다(status.queue_dropped) — 안 보이면 몇 주 뒤에나 알아챈다",
      full.status()["queue_dropped"] == 1, full.status())
check("보내 본 적 없으니 failed 로는 세지 않는다", full.status()["failed"] == 0, full.status())
full._q.get()                                   # 큐가 뚫렸다
check("★ 버려진 웨이크는 재발행하면 다시 나간다(폐기된 id 가 중복 표시에 박히면 영구 유실이다)",
      full.wake(dict(EVENT, id="lost1")) is True)
check("정말로 나간다", wait_for(lambda: any(r[2]["message"]["data"]["id"] == "lost1"
                                            for r in full_fcm.reqs)), full_fcm.reqs)
check("그래도 중복 방어는 살아 있다", full.wake(dict(EVENT, id="lost1")) is False)
full.stop()


print("\n[7] 이벤트 연결 — 등록 순서에 기대지 않는가")


class FakeEvents:
    """다른 모듈이 만드는 발행기 대역. 계약은 subscribe(cb) 하나뿐이다."""

    def __init__(self):
        self.subs = []

    def subscribe(self, cb):
        self.subs.append(cb)

    def publish(self, ev):
        for cb in list(self.subs):
            cb(ev)


api2, deps2, estore = make_api("events")
check("이벤트 모듈이 아직 없어도 register 는 성공한다(등록 순서에 안 기댄다)",
      estore is not None and estore.status()["subscribed"] is False)

check("★ 못 붙은 이유가 status 에 남는다(테스트 웨이크는 가는데 진짜 이벤트는 안 오는 상태다)",
      estore.status()["attach_reason"], estore.status())

events = FakeEvents()
deps2.registry["events"] = events
# 게이트웨이가 attach 를 다시 안 불러 줘도, 상태를 물어보는 순간 스스로 다시 붙어 본다.
check("★ status 가 스스로 재시도해 붙는다(한 번 실패했다고 영영 포기하면 알림이 영영 안 온다)",
      estore.status()["subscribed"] is True, estore.status())
check("붙고 나면 사유가 사라진다", estore.status()["attach_reason"] == "", estore.status())
check("나중에 attach 하면 붙는다", estore.attach() is True)
check("두 번 불러도 구독은 한 번만", estore.attach() is True and len(events.subs) == 1)

efcm = FakeFcm()
estore.creds = FakeCreds()
estore.reason = ""
estore._post = efcm
estore.book.add("dev1")

events.publish(EVENT)
check("새 이벤트가 폰을 깨운다", wait_for(lambda: len(efcm.reqs) == 1), efcm.reqs)
sent = efcm.reqs[0][2]["message"]["data"]
check("★ 발행된 이벤트의 제목이 웨이크에 실리지 않는다",
      not [s for s in SECRETS if s in json.dumps(sent, ensure_ascii=False)], sent)

events.publish(dict(EVENT, id="e5", unread=False))
time.sleep(0.15)
check("이미 읽은 이벤트는 깨우지 않는다", len(efcm.reqs) == 1, efcm.reqs)

events.publish({"쓰레기": 1})
events.publish(None)
check("이상한 발행에도 구독자가 죽지 않는다(죽으면 그 뒤로 알림이 영영 안 온다)",
      True)
events.publish(dict(EVENT, id="e6", cat="대화"))
check("그 뒤에도 계속 깨운다", wait_for(lambda: len(efcm.reqs) == 2), len(efcm.reqs))
estore.stop()


print("\n[8] 표준 라이브러리 서명 경로 — google-auth 가 없는 날 처음 터지지 않게")

try:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding, rsa
    have_crypto = True
except Exception:
    have_crypto = False

if not have_crypto:
    check("cryptography 가 없어 서명 경로를 건너뛴다(비활성으로 떨어지는 것이 정상)",
          mp._signer_mode()[0] in ("google-auth", ""), mp._signer_mode())
else:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM,
                            serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode("ascii")
    tok = jwt_assertion("svc@x.iam.gserviceaccount.com", pem, mp.GOOGLE_TOKEN_URI, now=1000)
    parts = tok.split(".")
    check("JWT 는 세 토막이다", len(parts) == 3, len(parts))

    def unb64(seg):
        return json.loads(__import__("base64").urlsafe_b64decode(seg + "=" * (-len(seg) % 4)))

    head, claims = unb64(parts[0]), unb64(parts[1])
    check("RS256 으로 서명한다(구글이 받는 유일한 알고리즘)", head["alg"] == "RS256", head)
    check("aud 가 토큰 엔드포인트다", claims["aud"] == mp.GOOGLE_TOKEN_URI, claims)
    check("scope 가 firebase.messaging 이다", claims["scope"] == mp.FCM_SCOPE, claims)
    check("만료가 1시간(구글 상한)", claims["exp"] - claims["iat"] == 3600, claims)
    sig = __import__("base64").urlsafe_b64decode(parts[2] + "=" * (-len(parts[2]) % 4))
    try:
        key.public_key().verify(sig, (".".join(parts[:2])).encode("ascii"),
                                padding.PKCS1v15(), hashes.SHA256())
        verified = True
    except Exception as e:
        verified = str(e)
    check("★ 서명이 실제로 검증된다", verified is True, verified)


print("\n[9] 계약 — 게이트웨이가 배선할 수 있는 모양인가")

src = io.open("main/mobile/mobile_push.py", encoding="utf-8").read()
check("register(api, deps) 를 노출한다", "def register(api, deps):" in src)
check("FastAPI 타입을 모듈 최상단에서 import 한다(안에서 하면 전부 422)",
      "from fastapi import HTTPException, Request" in src.split("def ")[0])
check("모든 엔드포인트가 첫 줄에서 인증한다",
      src.count("deps.auth(request)") == len(PATHS) + 1,
      src.count("deps.auth(request)"))
check("registry 를 호출 시점에 꺼낸다(등록 순서에 기대지 않는다)",
      'reg.get("events")' in src)
check("★ notification 블록을 만들지 않는다", '"notification"' not in src.split("def _message")[1][:600])
check("★ collapse_key 를 어디서도 만들지 않는다(F-6 의 group key 는 폰의 setGroup 이다)",
      '"collapse_key"' not in src, "collapse_key")
# 값과 근거가 어긋나 있었다 — 86400초는 하루인데 옆 주석은 '사흘'이라 적혀 있었다.
ttl_line = [l for l in src.splitlines() if l.startswith("WAKE_TTL_SEC")][0]
check("★ 웨이크 TTL 의 값과 근거가 맞는다(86400초는 하루다)",
      mp.WAKE_TTL_SEC == 86400 and "사흘" not in ttl_line, ttl_line)
check("설계서 §7.3 미리보기 정책 셋을 그대로 안다",
      mp.PEEK_POLICIES == ("항상", "연결됐을 때만", "끔"), mp.PEEK_POLICIES)
check("웨이크 어휘는 설계서·프로토타입과 같은 넷이다",
      mp.CATS == ("대화", "작업", "일정", "시스템"), mp.CATS)
for name in ("register", "unregister", "status", "test"):
    if ('"/v1/push/%s"' % name) not in src:
        check("라우트 /v1/push/%s 가 있다" % name, False)
check("라우트 넷이 설계서/프로토타입 경로와 같다", True)

print("\n[10] 이웃 모듈과의 아귀 — 진짜 이벤트가 웨이크가 되는가")

# 이벤트 저장소는 다른 모듈이 만든다. **없거나 아직 안 익었으면 건너뛴다** — 남의 파일
# 때문에 이 검사가 빨개지면 안 된다. 그래도 붙여 보는 이유는 id 형식·분류 어휘가
# 어긋나는 것이 여기서만 잡히기 때문이다(어긋나면 알림이 통째로 안 간다).
try:
    from main.mobile.mobile_events import MobileEventStore
    real = MobileEventStore(Path(_STATE) / "real" / "events.db")
    rec = real.publish("작업", "NVRAM 파라미터 테이블 diff 완료",
                       "변경 12건, 타입 불일치 2건")
    ready = True
except Exception as e:
    print("  OK   이벤트 저장소가 아직 없어 건너뛴다 | %s" % e)
    ready = False

if ready:
    rstore2 = fresh_store("real-push", post=FakeFcm())
    real.subscribe(rstore2._on_event)
    rstore2.book.add("dev1")
    pay = wake_payload(rec)
    check("★ 실제 발행 레코드의 id 가 웨이크에 실린다(형식이 어긋나면 알림이 통째로 안 간다)",
          pay["id"] == rec["id"], (pay["id"], rec["id"]))
    check("실제 분류가 '기타'로 접히지 않는다(CATS 어휘가 맞다)",
          pay["cat"] == rec["cat"], (pay["cat"], rec["cat"]))
    check("실제 ts 가 그대로 실린다", pay["ts"] == rec["ts"], (pay["ts"], rec["ts"]))
    check("★ 실제 제목이 웨이크에 없다",
          rec["title"] not in json.dumps(pay, ensure_ascii=False), pay)
    rec2 = real.publish("대화", "먼저 말을 걸어옴", "2번 펌프 건")
    check("발행이 실제로 폰을 깨운다",
          wait_for(lambda: any(r[2]["message"]["data"]["id"] == rec2["id"]
                               for r in rstore2._post.reqs)), rstore2._post.reqs)
    rstore2.stop()
    try:
        real.close()
    except Exception:
        pass


print()
print("결과:", "전부 통과" if ok else "*** 실패 있음 ***")
sys.exit(0 if ok else 1)
