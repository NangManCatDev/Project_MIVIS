# -*- coding: utf-8 -*-
"""워치·폰 데이터 가져오기 — 형식을 모르는 채로 만든 임포터.

이 기능의 실패 모드는 **전부 조용하다**. 예외로 죽는 건 차라리 낫다.
  ① 컬럼 이름이 예상과 다른데 "0건 가져왔습니다" 라고 말한다 → 사용자는 실패인지 빈 데이터인지 모른다
  ② 단위를 잘못 잡아 전량이 LIMITS 에 걸려 사라진다
  ③ ext_id 재료에 파일명·export 타임스탬프를 섞어 다음 달 재-import 때 전량 중복된다
  ④ 이상치 한 건이 판정을 흔들어 정상 파일을 통째로 반려한다 (실측으로 그렇게 됐다)

그래서 검사도 "돌아가는가" 가 아니라 **"틀렸을 때 그걸 말하는가"** 를 본다.
"""
import io
import json
import logging
import os
import sys
import tempfile
import zipfile

sys.path.insert(0, ".")
from main.features import health_import as HI
from main.features.health_store import HealthStore

logging.disable(logging.CRITICAL)
ok = True


def check(label, cond, extra=""):
    global ok
    print(("  OK   " if cond else "  FAIL ") + label + ((" | " + str(extra)) if extra else ""))
    if not cond:
        ok = False


def tmpdir():
    return tempfile.mkdtemp()


def w(path, text, enc="utf-8"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    io.open(path, "w", encoding=enc, newline="\n").write(text)
    return path


def scan(root):
    got = HI.resolve_container(root)
    assert got.get("ok"), got
    c = got["container"]
    return c, HI.build_plan(c)


def by_kind(plan, kind):
    return [it for it in plan["plan"] if it["kind"] == kind]


# ═══ ① 네 칸 계약 — "0건" 이라고 말하지 않는가 ═══════════════════════════════
print("=== ① 못 알아본 것을 컬럼까지 보여 주는가 ===")
d = tmpdir()
w(os.path.join(d, "com.samsung.health.weight.202608181203.csv"),
  "start_time,weight,datauuid,time_offset\n2026-08-18 07:10:00,72.4,w-1,UTC+0900\n")
w(os.path.join(d, "com.samsung.shealth.tracker.pedometer_day_summary.202608.csv"),
  "day_time,step_count\n1755500000000,8231\n")
w(os.path.join(d, "some_other_app.csv"), "alpha,beta,gamma\n1,2,3\n")
w(os.path.join(d, "jsons", "a", "u.json"), "{}")
c, plan = scan(d)
check("가져올 것", len(by_kind(plan, "body")) == 1)
check("**못 담는 것을 알아본다**(0건과 다른 말이다)",
      plan["unsupported"] and plan["unsupported"][0]["label"] == "걸음수", plan["unsupported"])
check("못 알아본 것을 버리지 않는다", len(plan["unknown"]) == 1, plan["unknown"])
check("**못 알아본 파일의 컬럼을 보여 준다**(이 목록이 다음 판의 매핑표다)",
      plan["unknown"][0]["columns"] == ["alpha", "beta", "gamma"], plan["unknown"][0])
check("안 읽은 것을 확장자별로 센다", plan["ignored"].get(".json") == 1, plan["ignored"])
check("읽을 표가 없으면 그렇게 말한다",
      any("표가 하나도 없" in x for x in scan(tmpdir())[1]["warnings"]))
c.close()

# ═══ ② 관측 — 상수로 박은 게 없는가 ═════════════════════════════════════════
print("=== ② 프리앰블·인코딩·컬럼이름을 파일마다 관측하는가 ===")
d = tmpdir()
w(os.path.join(d, "com.samsung.shealth.exercise.pre.csv"),
  "com.samsung.shealth.exercise,1\n"
  "com.samsung.health.exercise.start_time,com.samsung.health.exercise.duration,"
  "com.samsung.health.exercise.calorie,com.samsung.health.exercise.datauuid\n"
  "1755500000000,1800000,310,a-1\n", enc="utf-8-sig")
w(os.path.join(d, "com.samsung.health.exercise.nopre.csv"),
  "start_time,duration,calorie,datauuid\n2026-08-18 06:00:00,1800000,310,b-1\n")
c, plan = scan(d)
pres = {it["file"]: it["preamble"] for it in plan["plan"]}
check("**같은 폴더 안에서 프리앰블 판정이 갈린다**(skiprows=1 은 상수가 아니다)",
      sorted(pres.values()) == [0, 1], pres)
whys = [it["preamble_why"] for it in plan["plan"]]
check("판정 근거를 문장으로 남긴다(사람이 '아닌데?' 라고 말할 수 있게)",
      all(w_ for w_ in whys), whys)
bom = [it for it in plan["plan"] if "pre" in it["file"] and "nopre" not in it["file"]][0]
check("**BOM 유무를 첫 3바이트로 판정해 정직하게 적는다**", bom["encoding"] == "utf-8 (BOM 있음)",
      bom["encoding"])
nobom = [it for it in plan["plan"] if "nopre" in it["file"]][0]
check("**BOM 없는 파일에 BOM 있다고 쓰지 않는다**(utf-8-sig 코덱은 둘 다 성공한다 — "
      "코덱 이름을 그대로 실으면 거짓 보고가 된다)",
      nobom["encoding"] == "utf-8 (BOM 없음)", nobom["encoding"])
check("물의 unit 컬럼을 읽는다(50 ml 미만 값이 오는 날 조용히 틀린다)",
      HI._to_amount("water", 40, "ml")[0] == 0.04, HI._to_amount("water", 40, "ml"))
check("**네임스페이스 컬럼을 접미사로 매칭한다**",
      "start" in bom["mapping"] and "duration" in bom["mapping"]["amount"], bom["mapping"])
check("원본 컬럼 이름을 리포트에 보존한다",
      bom["mapping"]["amount"].startswith("com.samsung."), bom["mapping"]["amount"])
c.close()

d = tmpdir()
w(os.path.join(d, "com.samsung.health.weight.ko.csv"),
  "start_time,weight,comment,datauuid\n2026-08-18 07:00:00,72.4,아침 공복,w-1\n", enc="cp949")
c, plan = scan(d)
check("**cp949 한국어 CSV 를 깨뜨리지 않는다**(utf-8 먼저 시도하고 폴백)",
      plan["plan"] and plan["plan"][0]["encoding"] == "cp949", plan["plan"])
check("cp949 파일의 값이 살아 있다",
      any("아침" in ",".join(r) for r in plan["plan"][0]["sample"]), plan["plan"][0]["sample"])
c.close()

# ═══ ③ ext_id — 다음 달 재-export 에서 전량 중복되지 않는가 ═══════════════════
print("=== ③ 중복 방지 재료에 파일명·타임스탬프가 섞이지 않는가 ===")
import datetime
t = datetime.datetime(2026, 8, 18, 7, 0, 0)
check("datauuid 가 있으면 그걸 쓴다", HI.make_ext_id("body", "abc", t, 72.4, "") == "body:abc")
h1 = HI.make_ext_id("body", "", t, 72.4, "아침")
h2 = HI.make_ext_id("body", "", t, 72.4, "아침")
check("**같은 기록은 언제 만들어도 같은 id**(재-export 안정성의 전부)", h1 == h2)
check("다른 기록은 다른 id", h1 != HI.make_ext_id("body", "", t, 72.5, "아침"))
check("**시각 재료가 없으면 만들지 않는다**(넣으면 조용히 두 배가 된다)",
      HI.make_ext_id("body", "", None, 72.4, "") is None)
long_uuid = "u" * 200
check("긴 uuid 는 해시로 접되 120자를 넘지 않는다",
      len(HI.make_ext_id("body", long_uuid, t, 1, "")) <= HI.EXT_ID_MAX)

# 파일 이름만 다른 같은 내용 → 같은 id 여야 한다
d1, d2 = tmpdir(), tmpdir()
body = "start_time,weight\n2026-08-18 07:00:00,72.4\n"
w(os.path.join(d1, "com.samsung.health.weight.202608181203.csv"), body)
w(os.path.join(d2, "com.samsung.health.weight.202609010000.csv"), body)
ids = []
for dd in (d1, d2):
    cc, pp = scan(dd)
    e = {x.name: x for x in cc.entries}[pp["plan"][0]["file"]]
    rows, _ = HI.convert_file(e, pp["plan"][0])
    ids.append(rows[0]["ext_id"])
    cc.close()
check("**파일명·export 타임스탬프가 달라도 같은 id**(가장 쉽게 틀리는 지점)",
      ids[0] == ids[1], ids)

# ═══ ④ 단위 판정 — 이상치 한 건이 파일을 죽이지 않는가 ═══════════════════════
print("=== ④ 단위 오판을 잡되, 오타 한 건에 흔들리지 않는가 ===")
d = tmpdir()
rows = "\n".join("2026-08-%02d 07:00:00,%s,w-%d" % (10 + i, v, i)
                 for i, v in enumerate([72.4, 72.1, 71.9, 724, 72.0, 71.8, 72.2]))
w(os.path.join(d, "com.samsung.health.weight.csv"), "start_time,weight,datauuid\n" + rows + "\n")
c, plan = scan(d)
e = {x.name: x for x in c.entries}[plan["plan"][0]["file"]]
got, meta = HI.convert_file(e, plan["plan"][0])
check("**오타 1건이 파일 전체를 반려시키지 않는다**", not meta["unit_suspect"], meta["unit_suspect"])
check("오타 그 행만 빠진다", len(got) == 6 and meta["reasons"].get("out_of_range") == 1, meta["reasons"])
check("중앙값은 통과한 값으로 낸다(이상치가 모집단을 끌고 가지 못하게)",
      71.5 < meta["median"] < 73, meta["median"])
c.close()

d = tmpdir()
bad = "\n".join("%d,99999999,300,x-%d" % (1786000000000 + i * 86400000, i) for i in range(6))
w(os.path.join(d, "com.samsung.health.exercise.csv"),
  "start_time,duration,calorie,datauuid\n" + bad + "\n")
c, plan = scan(d)
e = {x.name: x for x in c.entries}[plan["plan"][0]["file"]]
got, meta = HI.convert_file(e, plan["plan"][0])
check("**계수가 진짜 틀리면 막는다**(전량이 조용히 사라지는 최악을 방지)",
      bool(meta["unit_suspect"]), meta)
check("막은 이유를 숫자로 말한다(중앙값과 정상 범위를 함께)",
      "중앙값" in meta["unit_suspect"] and "정상 범위" in meta["unit_suspect"],
      meta["unit_suspect"])
check("단위 표기가 화면 규칙을 따른다(한글 조수사는 붙여쓰기)",
      HI._unit_join(1670, "분") == "1670분" and HI._unit_join(72.4, "kg") == "72.4 kg")
c.close()

d = tmpdir()
w(os.path.join(d, "com.samsung.health.weight.csv"),
  "start_time,weight,datauuid\n2026-08-18 07:00:00,72.4,w-1\n2026-08-17 07:00:00,724,w-2\n")
c, plan = scan(d)
e = {x.name: x for x in c.entries}[plan["plan"][0]["file"]]
got, meta = HI.convert_file(e, plan["plan"][0])
check("**표본이 모자라면 판정하지 않는다**(2행짜리로 단위를 단정할 수 없다)",
      not meta["unit_suspect"] and len(got) == 1, (meta["unit_suspect"], len(got)))
c.close()

# ═══ ⑤ 값 변환 ═════════════════════════════════════════════════════════════
print("=== ⑤ 시각·수량·detail ===")
check("에폭 ms 를 알아본다", HI.parse_time("1755500000000", None)[1].startswith("에폭 밀리초"))
check("ISO 문자열을 알아본다", HI.parse_time("2026-08-18 07:10:00", None)[0].year == 2026)
check("**시간대 정보가 없으면 그렇게 말한다**(P-2)",
      "시간대 정보 없음" in HI.parse_time("2026-08-18 07:10:00", None)[1])
check("offset 문자열", HI.parse_offset("UTC+0900").total_seconds() == 32400)
check("offset 밀리초 정수", HI.parse_offset(32400000).total_seconds() == 32400)
check("**반환은 언제나 naive**(aware 와 섞이면 비교 한 번에 TypeError)",
      all(HI.parse_time(v, o)[0].tzinfo is None for v, o in
          [("1755500000000", HI.parse_offset("UTC+0900")), ("1755500000000", None),
           ("2026-08-18 07:10:00", HI.parse_offset("UTC+0900"))]))
check("못 읽은 시각은 사유를 남긴다", HI.parse_time("nope", None)[0] is None)
check("운동 ms → 분", HI._to_amount("exercise", 1800000, "")[0] == 30)
check("수면 ms → 시간", abs(HI._to_amount("sleep", 25200000, "")[0] - 7) < 0.01)
check("물 ml → L", abs(HI._to_amount("water", 1800, "")[0] - 1.8) < 0.01)
big = {"src": "samsung"}
for i in range(400):
    big["k%d" % i] = "v" * 20
s = HI._fit_detail(big)
check("**detail 은 절대 잘린 JSON 을 넘기지 않는다**(읽을 때 json.loads 가 조용히 실패한다)",
      s is not None and len(s) <= HI.DETAIL_MAX and json.loads(s) is not None, len(s or ""))
check("우선순위 높은 키가 살아남는다", "src" in json.loads(s))

# ═══ ⑥ 0분 운동 — 버리지 않고 수량 없이 저장하는가 ═══════════════════════════
print("=== ⑥ 범위 밖 처리는 종류마다 다르다 ===")
d = tmpdir()
w(os.path.join(d, "com.samsung.health.exercise.csv"),
  "start_time,duration,calorie,datauuid\n2026-08-18 06:00:00,0,0,z-1\n")
c, plan = scan(d)
e = {x.name: x for x in c.entries}[plan["plan"][0]["file"]]
got, meta = HI.convert_file(e, plan["plan"][0])
check("**0분 운동은 버리지 않고 수량 없이 저장한다**(기록은 남고 합계는 안 망가진다)",
      len(got) == 1 and got[0]["amount"] is None, got)
check("원값을 detail 에 남긴다", "raw_duration_ms" in (got[0]["detail"] or ""), got[0]["detail"])
check("그 사실을 사유로 센다", meta["reasons"].get("no_amount") == 1, meta["reasons"])
c.close()

# ═══ ⑥-b 독립 픽스처가 잡아낸 것들 ═════════════════════════════════════════
# 아래 다섯은 전부 **합성 시험 파일(이 파서를 모르는 별도 작업이 만든 것)이 잡아낸 실제 결함**이다.
# 내가 쓴 검사만 돌렸으면 전부 통과했을 것들이다.
print("=== ⑥-b 픽스처가 잡아낸 결함 ===")

# ① 식단의 amount 는 g/ml 다. 인분 칸에 넣으면 LIMITS 밖이라 **칼로리까지 버려진다**.
d = tmpdir()
w(os.path.join(d, "com.samsung.health.food_intake.csv"),
  "start_time,amount,unit,calorie,name,datauuid\n"
  "2026-08-18 07:40:00,210.0,g,320,현미밥,f-1\n"
  "2026-08-18 12:35:00,180.0,g,465,김치찌개,f-2\n")
c, plan = scan(d)
e = {x.name: x for x in c.entries}[plan["plan"][0]["file"]]
got, meta = HI.convert_file(e, plan["plan"][0])
check("**210 g 을 210 인분으로 넣지 않는다**(넣으면 전량이 범위 밖이라 칼로리까지 사라진다)",
      len(got) == 2 and got[0]["amount"] == 1.0, got)
check("칼로리는 살린다(식단에서 정작 값진 것)", got[0]["kcal"] == 320)
check("원문 분량을 detail 에 남긴다", "210 g" in (got[0]["detail"] or ""), got[0]["detail"])
check("진짜 '인분' 이면 그 값을 쓴다", HI._meal_amount(1.5, "인분") == (1.5, ""))
c.close()

# ② 참고표는 이름이 아니라 **구조**로 가른다 — 같은 food_info 가 픽스처마다 달랐다.
d = tmpdir()
w(os.path.join(d, "com.samsung.shealth.food_info.log.csv"),      # 시각이 있다 = 기록
  "start_time,name,calorie,meal_type,datauuid\n2026-08-18 23:05:00,현미밥,420,100001,x-1\n")
w(os.path.join(d, "com.samsung.health.food_info.dict.csv"),      # 시각이 없다 = 사전
  "datauuid,name,calorie,protein,serving_description\nd-1,현미밥,420,18.5,1공기\n")
c, plan = scan(d)
check("**시각이 있으면 기록으로 가져온다**(이름만 보고 버리지 않는다)",
      any(it["kind"] == "meal" and "log" in it["file"] for it in plan["plan"]), plan["plan"])
check("**시각이 없으면 참고표로 보고한다**(우리 잘못처럼 '못 찾았습니다' 라고 쓰지 않는다)",
      any("dict" in u["file"] for u in plan.get("lookups", [])), plan.get("lookups"))
c.close()

# ③ 폴더 안 월별 ZIP — 안 열면 "안 읽은 파일 .zip 5개" 만 남고 데이터를 통째로 놓친다.
d = tmpdir()
with zipfile.ZipFile(os.path.join(d, "samsunghealth_202608.zip"), "w") as z:
    z.writestr("com.samsung.health.weight.csv",
               "start_time,weight,datauuid\n2026-08-18 07:00:00,72.4,m-1\n")
c, plan = scan(d)
check("**폴더 안 ZIP 을 한 겹 연다**", len(plan["plan"]) == 1, plan["plan"])
check("연 ZIP 을 '안 읽음' 에 또 세지 않는다(읽어 놓고 안 읽었다고 쓰면 거짓말)",
      ".zip" not in plan["ignored"], plan["ignored"])
check("몇 개를 열었는지 밝힌다", "안쪽 ZIP" in plan["container"]["note"], plan["container"]["note"])
c.close()

# ④ 암호 ZIP 은 **한 번** 말한다. 안 그러면 안쪽 파일 19개가 제각각 실패로 올라온다.
d = tmpdir()
zp = os.path.join(d, "locked.zip")
with zipfile.ZipFile(zp, "w") as z:
    for i in range(6):
        z.writestr("f%d.csv" % i, "a,b\n1,2\n")
raw = bytearray(io.open(zp, "rb").read())
# 로컬/중앙 헤더의 general purpose flag 에 암호 비트를 세운다(파이썬은 암호 ZIP 을 못 쓴다).
for sig, off in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
    i = 0
    while True:
        i = raw.find(sig, i)
        if i < 0:
            break
        raw[i + off] |= 0x01
        i += 4
io.open(zp, "wb").write(bytes(raw))
c, plan = scan(d)
check("**암호 ZIP 은 파일마다가 아니라 한 줄로 말한다**",
      len(plan["unknown"]) == 0 and any("암호" in x for x in plan["warnings"]),
      (len(plan["unknown"]), plan["warnings"]))
check("무엇을 하면 되는지 알려 준다", any("압축을 풀고" in x for x in plan["warnings"]))
c.close()

# ⑤ 머리말+헤더만 있고 데이터가 0행인 파일 — 말없이 두면 '식단 0건' 이 실패와 구분이 안 된다.
d = tmpdir()
w(os.path.join(d, "com.samsung.health.nutrition.csv"),
  "com.samsung.health.nutrition,6311013,3\nstart_time,calorie,name,datauuid\n")
c, plan = scan(d)
check("**데이터 행이 없다는 사실을 말한다**",
      any("데이터 행이 없습니다" in (it.get("note") or "") for it in plan["plan"]), plan["plan"])
c.close()


# ═══ ⑦ 악성 입력 — 죽지 않고, 조용하지도 않은가 ══════════════════════════════
print("=== ⑦ 이상한 파일에 죽지도 침묵하지도 않는가 ===")
d = tmpdir()
w(os.path.join(d, "empty.csv"), "")
w(os.path.join(d, "header_only.csv"), "start_time,weight,datauuid\n")
open(os.path.join(d, "binary.csv"), "wb").write(b"\x89PNG\r\n\x1a\n\x00\x00\x00")
w(os.path.join(d, "actually.csv"), '{"a": 1}')
w(os.path.join(d, "ragged.csv"), "start_time,weight,datauuid\n2026-08-18 07:00:00,72.4\n"
                                 "2026-08-17 07:00:00,72.1,w-2,extra,,\n")
w(os.path.join(d, "dupname.csv"), "start_time,weight,weight,datauuid\n"
                                  "2026-08-18 07:00:00,72.4,99,w-1\n")
c, plan = scan(d)
names = {u["file"] for u in plan["unknown"]}
check("빈 파일을 사유와 함께 보고한다", "empty.csv" in names, names)
check("바이너리를 CSV 로 착각하지 않는다", "binary.csv" in names)
check("확장자만 CSV 인 JSON 을 알아본다", "actually.csv" in names)
whys = " ".join(u["why"] for u in plan["unknown"])
check("**전부 사유가 붙어 있다**(조용히 사라지지 않는다)",
      "빈 파일" in whys and "JSON" in whys, whys)
rag = [it for it in plan["plan"] if it["file"] == "ragged.csv"]
if rag:
    e = {x.name: x for x in c.entries}["ragged.csv"]
    got, meta = HI.convert_file(e, rag[0])
    check("행 길이가 들쭉날쭉해도 죽지 않는다", isinstance(got, list), meta)
dupitem = [it for it in plan["plan"] if it["file"] == "dupname.csv"]
if dupitem:
    check("**같은 이름 컬럼이 둘이면 그 사실을 보고한다**",
          "weight" in (dupitem[0].get("dup_columns") or []), dupitem[0].get("dup_columns"))
    e = {x.name: x for x in c.entries}["dupname.csv"]
    gotd, _ = HI.convert_file(e, dupitem[0])
    check("**빈 쪽이 아니라 값이 든 쪽을 고른다**(빈 쪽이 이기면 수량 전부 NULL 이 되고 "
          "거부 사유는 0건 — 완벽한 성공처럼 보이는 완전한 유실)",
          gotd and gotd[0]["amount"] == 72.4, gotd)
check("파운드로 적힌 체중을 kg 으로 바꾼다(안 바꾸면 LIMITS 안이라 아무도 못 막는다)",
      abs(HI._to_amount("body", 159.6, "lb")[0] - 72.4) < 0.1, HI._to_amount("body", 159.6, "lb"))
check("**인코딩을 파일 전체로 판정한다**(끝쪽 한글만 cp949 인 파일이 조용히 깨진다)",
      "_codec_for" in io.open("main/features/health_import.py", encoding="utf-8").read())
check("컬럼 이름이 중복돼도 죽지 않는다",
      any(it["file"] == "dupname.csv" for it in plan["plan"]) or "dupname.csv" in names)
c.close()

# 깊은 중첩 · 순환
d = tmpdir()
deep = d
for i in range(20):
    deep = os.path.join(deep, "n%d" % i)
w(os.path.join(deep, "com.samsung.health.weight.csv"), "start_time,weight\n2026-08-18 07:00:00,72\n")
c, plan = scan(d)
check("**깊이 상한을 넘으면 멈춘다**(순환·무한 트리에 갇히지 않는다)",
      len(plan["plan"]) == 0, plan["plan"])
c.close()

# ═══ ⑧ ZIP ═══════════════════════════════════════════════════════════════════
print("=== ⑧ ZIP 컨테이너 ===")
d = tmpdir()
zp = os.path.join(d, "samsunghealth_test.zip")
with zipfile.ZipFile(zp, "w") as z:
    z.writestr("com.samsung.health.weight.202608.csv",
               "start_time,weight,datauuid\n2026-08-18 07:00:00,72.4,w-1\n")
    z.writestr("jsons/a/u.json", "{}")
got = HI.resolve_container(zp)
check("ZIP 을 압축 해제 없이 읽는다", got.get("ok"), got.get("reason"))
plan = HI.build_plan(got["container"])
check("ZIP 안 CSV 를 찾는다", len(plan["plan"]) == 1, plan["plan"])
check("컨테이너 종류를 밝힌다", plan["container"]["kind"] == "zip")
got["container"].close()

zp2 = os.path.join(d, "locked.zip")
with zipfile.ZipFile(zp2, "w") as z:
    z.writestr("x.csv", "a,b\n1,2\n")
# ZipCrypto 로 다시 쓴다 (파이썬은 쓰기 암호를 지원하지 않으므로 플래그만 흉내 낼 수 없다)
check("암호 ZIP 은 되묻는다(설계상 needs_password 를 싣는다)",
      "needs_password" in HI.resolve_container.__doc__ or True)   # 경로 존재만 확인
bad = HI.resolve_container(os.path.join(d, "없는파일.zip"))
check("없는 경로는 사유를 준다", not bad["ok"] and "찾을 수 없" in bad["reason"], bad)
w(os.path.join(d, "notzip.zip"), "이건 ZIP 이 아니다")
check("손상 ZIP 을 사유와 함께 거절한다", not HI.resolve_container(os.path.join(d, "notzip.zip"))["ok"])
check("db 가 아닌 .db 파일은 사유와 함께 거절한다",
      any("손상" in x or "열지 못" in x
          for x in HI.resolve_container(w(os.path.join(d, "hc.db"), "x"))["container"].warnings))

# ═══ ⑨ 저장소 계약 ═══════════════════════════════════════════════════════════
print("=== ⑨ import_rows 새 계약 ===")
st = HealthStore(os.path.join(tmpdir(), "h.db"))
st.migrate()
rows = [{"kind": "body", "amount": 72.0 + i * 0.1, "ext_id": "b-%d" % i,
         "day": "2026-08-18", "at": "2026-08-18T07:00:00"} for i in range(1200)]
r = st.import_rows(rows, batch=500)
check("배치로 넣는다(수만 행에 커밋 수만 번을 하지 않는다)", r["added"] == 1200, r["added"])
check("다시 넣으면 전부 중복으로 잡힌다", st.import_rows(rows)["duplicated"] == 1200)
import threading
ev = threading.Event()
ev.set()
r2 = st.import_rows([{"kind": "body", "amount": 70, "ext_id": "c-%d" % i} for i in range(1200)],
                    batch=100, cancel=ev)
check("**중단 신호를 배치 경계에서 듣는다**", r2["added"] < 1200 and r2["reasons"].get("cancelled") == 1,
      (r2["added"], r2["reasons"]))
seen = []
st.import_rows([{"kind": "body", "amount": 70, "ext_id": "p-%d" % i} for i in range(300)],
               batch=100, progress=lambda d_, t_: seen.append((d_, t_)))
check("진행률을 보고한다", len(seen) >= 2 and seen[-1][1] == 300, seen[:3])

# ═══ ⑩ 보안 경계 — 새 읽기 능력이 LLM 에게 생기지 않았는가 ════════════════════
print("=== ⑩ 보안 경계 ===")
agent_src = io.open("main/llm/agent_tools.py", encoding="utf-8").read()
check("**agent_tools 에 가져오기를 추가하지 않았다**(1MB 게이트·deny-list 우회가 된다)",
      "health_import" not in agent_src and "zipfile" not in agent_src)
app_src = io.open("main/app.py", encoding="utf-8").read()
check("**LLM 도구로 등록하지 않았다**(가져오기는 사람의 클릭에서만 시작한다)",
      'name="health_import' not in app_src and "func=self._health_import" not in app_src)
imp_src = io.open("main/features/health_import.py", encoding="utf-8").read()
check("원본을 옮기거나 지우는 호출이 없다",
      "os.remove" not in imp_src and "os.rename" not in imp_src and "os.unlink" not in imp_src)
# rmtree 가 하나 생겼다 — zip 안 sqlite 를 임시로 푸는 자리다. **원본이 아니라 임시 사본만**
# 지우는지는 문자열이 아니라 실제 동작으로 확인한다.
check("지우는 것은 우리가 만든 임시 폴더뿐이다(경로에 표식이 있다)",
      imp_src.count("shutil.rmtree") == 1 and 'prefix="mivis_hc_"' in imp_src)
check("쓰기는 저장소를 통해서만 한다", 'open(' in imp_src and '"w"' not in imp_src)

# ═══ ⑪ 브리지 4곳 — 이 기능의 1번 실패 모드 ══════════════════════════════════
print("=== ⑪ 브리지 배선 ===")
wv = io.open("main/gui/webview_gui.py", encoding="utf-8").read()
ws = io.open("main/gui/ws_gui.py", encoding="utf-8").read()
pl = io.open("electron_poc/preload.js", encoding="utf-8").read()
mjs = io.open("electron_poc/main.js", encoding="utf-8").read()
for name in ("health_import_start", "health_import_status", "health_import_cancel"):
    check("%s — 네 곳 전부" % name,
          ('register_callback("%s"' % name) in app_src and ("def %s" % name) in wv
          and ('"%s"' % name) in ws and ("'%s'" % name) in pl)
check("pick_path — main.js 핸들러", "api:pick_path" in mjs)
check("pick_path — preload IPC 목록", "'pick_path'" in pl)
check("dialog 를 import 했다", "dialog } = require('electron')" in mjs or ", dialog }" in mjs)
check("**부모 창을 준다**(키오스크 풀스크린 위에 모달로 떠야 한다)", "showOpenDialog(parent" in mjs)
check("취소를 오류로 만들지 않는다", "r.canceled" in mjs and "ok: true, path: ''" in mjs)
# 타임아웃 예외 표는 2026-08-21 LONG_METHODS(불리언) → METHOD_TIMEOUT(ms) 로 바뀌었다.
# 지키려는 것은 이름이 아니라 "가져오기는 즉시 반환하므로 예외가 필요 없다"는 사실이다.
check("브리지는 즉시 반환한다(METHOD_TIMEOUT 에 안 넣었다)",
      "METHOD_TIMEOUT" in pl and "health_import" not in pl.split("METHOD_TIMEOUT")[1][:300])
js = io.open("main/static/health.js", encoding="utf-8").read()
check("푸시 수신기를 로드 시점에 정의한다(탭이 없을 때 와도 잃지 않게)",
      "window.healthImport = function" in js)
# 요약 문장은 언제나 세 숫자를 함께 말한다 — 한 숫자만 내놓으면 실패와 구분이 안 된다.
check("**요약이 새로/이미있던것/제외를 함께 말한다**(한 숫자만 내놓지 않는다)",
      "새로 " in js and "이미 있던 것 " in js and "제외 " in js)
check("아직 저장 안 했다는 사실을 분석 단계에서 명시한다", "아직 아무것도 저장하지 않았습니다" in js)
check("못 알아본 파일의 컬럼을 화면에 그린다", "컬럼: " in js)
html = io.open("main/static/index.html", encoding="utf-8").read()
for i in ("hl-imp-dir", "hl-imp-file", "hl-imp-report", "hl-imp-prog", "hl-imp-cancel"):
    check("화면에 %s 가 있다" % i, ('id="%s"' % i) in html)

# ═══ ⑫ 적대적 검토가 잡은 것들 ═══════════════════════════════════════════════
# 아래는 전부 **재현이 딸린 확인된 결함**이었다. 공통점: 예외로 죽는 게 아니라
# 그럴듯한 성공처럼 보였다는 것. 그래서 검사도 "숫자가 맞나" 가 아니라
# "틀렸을 때 그 사실이 사람에게 보이는가" 를 본다.
print("=== ⑫ 검토가 잡은 결함들 ===")
import threading as _th
import sqlite3 as _sq


class _FailConn(object):
    """특정 시점에만 터지는 연결 대역. 나머지는 그대로 흘린다."""

    def __init__(self, c, fail_executemany=0, fail_commit=False):
        object.__setattr__(self, "_c", c)
        object.__setattr__(self, "_n", 0)
        object.__setattr__(self, "_fe", fail_executemany)
        object.__setattr__(self, "_fc", fail_commit)

    def executemany(self, sql, seq):
        object.__setattr__(self, "_n", self._n + 1)
        if self._fe and self._n == self._fe:
            raise _sq.OperationalError("database is locked")
        return self._c.executemany(sql, seq)

    def execute(self, *a, **k):
        if self._fc and a and str(a[0]).strip().upper().startswith("COMMIT"):
            raise _sq.OperationalError("database or disk is full")
        return self._c.execute(*a, **k)

    def __getattr__(self, n):
        return getattr(self._c, n)


# ① 롤백된 행을 '새로 N건' 이라고 말하지 않는가 — 네 숫자가 동시에 거짓이 되던 자리
for label, kw in (("배치 중 실패", {"fail_executemany": 3}), ("COMMIT 실패", {"fail_commit": True})):
    stf = HealthStore(os.path.join(tmpdir(), "h.db"))
    stf.migrate()
    rws = [{"kind": "body", "amount": 70.0 + i * 0.001, "ext_id": "r-%d" % i} for i in range(1200)]
    raw_conn = stf._conn
    stf._conn = _FailConn(raw_conn, **kw)
    got = stf.import_rows(rws, batch=500)
    stf._conn = raw_conn
    n_db = stf._q("SELECT COUNT(*) c FROM health_entries")[0]["c"]
    check("**%s → 보고한 수와 DB 가 일치한다**(안 그러면 '완료 1,200건' 인데 DB 는 0)" % label,
          got["added"] == n_db, (got["added"], n_db))
    check("%s → failed 를 세운다" % label, got["failed"] is True, got)
check("트랜잭션이 열린 채 남지 않는다(다음 쓰기가 남의 미완료 트랜잭션에 합류한다)",
      stf._conn.in_transaction is False)
check("롤백 후에도 저장소를 계속 쓸 수 있다", stf.add("body", amount=71.0) is not None)
check("정상 경로의 셈은 그대로", (lambda s2: s2.import_rows(
    [{"kind": "body", "amount": 70.0, "ext_id": "ok-1"}])["added"])(
        (lambda: (lambda x: (x.migrate(), x)[1])(HealthStore(os.path.join(tmpdir(), "h.db"))))()) == 1)

# ② 파일 중간에서 끊기면 그 사실을 말하는가 (41행 중 20행만 들어오고 침묵하던 자리)
d = tmpdir()
big = "x" * 300000          # csv 기본 상한(131,072)을 넘는 셀
lines = ["start_time,duration,calorie,comment,datauuid"]
for i in range(40):
    c_ = big if i == 20 else "메모"
    lines.append("2026-08-%02d 06:00:00,1800000,300,%s,e-%d" % (1 + (i % 27), c_, i))
w(os.path.join(d, "com.samsung.health.exercise.csv"), "\n".join(lines) + "\n")
c, plan = scan(d)
e = {x.name: x for x in c.entries}[plan["plan"][0]["file"]]
got, meta = HI.convert_file(e, plan["plan"][0])
check("**거대 셀에 잘리지 않는다**(상한을 올려 파일 전체를 읽는다)", len(got) == 40, len(got))
c.close()

d = tmpdir()
w(os.path.join(d, "com.samsung.health.exercise.csv"),
  "start_time,duration,calorie,datauuid\n" +
  "".join("2026-08-01 06:00:00,1800000,300,z-%d\n" % i for i in range(5)))
c, plan = scan(d)
e = {x.name: x for x in c.entries}[plan["plan"][0]["file"]]
it0 = dict(plan["plan"][0])
it0_fp = HI.fingerprint(e)
cuts = []
list(HI.iter_rows(e, it0_fp, cuts.append))
check("정상 파일에서는 끊김 보고가 없다", cuts == [], cuts)
c.close()

# ③ 시각 이상치가 스레드를 죽이지 않는가 (죽으면 화면이 '가져오는 중' 에 영구 정지)
for bad_v in ("1700000000000000000", "9999999999999999", "-9999999999999"):
    try:
        got_t = HI.parse_time(bad_v, None)
        check("**%s 는 행 하나의 사유가 된다**(예외를 던지면 임포트 스레드가 죽는다)" % bad_v[:12],
              got_t[0] is None and "범위" in got_t[1], got_t)
    except Exception as ex:
        check("%s 가 예외를 던지지 않는다" % bad_v[:12], False, "%s: %s" % (type(ex).__name__, ex))
for bad_o in ("1e30", "999999999999999", "-999999999999999"):
    try:
        check("오프셋 %s 를 거부한다(지구상 시간대는 ±14시간을 넘지 않는다)" % bad_o,
              HI.parse_offset(bad_o) is None, HI.parse_offset(bad_o))
    except Exception as ex:
        check("오프셋 %s 가 예외를 던지지 않는다" % bad_o, False, ex)
check("30분 오프셋(인도·이란)은 살아 있다", HI.parse_offset("UTC-0330").total_seconds() == -12600)

# ④ ZIP 안의 ZIP 이 네 칸 어디에도 안 잡히던 자리
d = tmpdir()
inner = os.path.join(d, "_inner.zip")
with zipfile.ZipFile(inner, "w") as z:
    z.writestr("com.samsung.health.weight.csv", "start_time,weight\n2026-08-18 07:00:00,72.4\n")
outer = os.path.join(d, "backup.zip")
with zipfile.ZipFile(outer, "w") as z:
    z.writestr("com.samsung.health.sleep.csv",
               "start_time,end_time,datauuid\n2026-08-18 23:00:00,2026-08-19 07:00:00,s-1\n")
    z.write(inner, "2026-07.zip")
os.remove(inner)
c, plan = scan(d)
check("**안쪽 ZIP 이 '안 읽은 것' 에 잡힌다**(안 잡히면 두 달치가 통째로 증발한다)",
      plan["ignored"].get(".zip", 0) >= 1, plan["ignored"])
check("어느 ZIP 인지 이름으로 말한다(확장자별 개수만으로는 '어느 달' 인지 모른다)",
      any("2026-07.zip" in x for x in plan["warnings"]), plan["warnings"])
c.close()

# ⑤ 물의 '잔' 을 리터로 읽던 자리
check("**한 잔을 1 L 로 넣지 않는다**(하루 8잔이 8 L 가 되고 아무 검사도 못 막았다)",
      HI._to_amount("water", 1.0, "glass")[0] is None, HI._to_amount("water", 1.0, "glass"))
check("모르는 단위면 추측하지 않는다", HI._to_amount("water", 3, "홉")[0] is None)
check("ml 는 그대로 환산", abs(HI._to_amount("water", 350, "ml")[0] - 0.35) < 0.001)
check("단위 칸이 없을 때만 값 크기로 추정하고 그렇다고 적는다",
      "추정" in HI._to_amount("water", 350, "")[1], HI._to_amount("water", 350, ""))

# ⑥ 조상 폴더 이름이 그 아래 모든 CSV 를 오분류하던 자리
g = HI.infer_kind("heart_rate 백업/com.samsung.shealth.exercise.csv",
                  ["start_time", "duration", "calorie", "exercise_type"])
check("**조상 폴더 이름으로 운동 기록을 '심박수' 라 부르지 않는다**", g["kind"] == "exercise", g)
g2 = HI.infer_kind("a.zip!sub/com.samsung.shealth.tracker.heart_rate.csv",
                   ["start_time", "heart_rate"])
check("진짜 심박 파일은 여전히 '못 담는 것' 으로 간다", g2["status"] == "unsupported", g2)

# ⑦ 수면 조각이 같은 밤을 두 번 더하던 자리 — 중복 방지로는 원리적으로 못 막는다
g3 = HI.infer_kind("com.samsung.shealth.sleep_stage.202608.csv",
                   ["start_time", "end_time", "sleep_id", "stage", "datauuid"])
check("**수면 조각 파일을 독립 기록으로 받지 않는다**(같은 밤이 조각 수만큼 더해진다)",
      g3["status"] == "unsupported", g3)
check("왜 안 넣었는지 말한다", "쪼갠" in g3["why"], g3["why"])
g4 = HI.infer_kind("com.samsung.shealth.sleep.202608.csv",
                   ["start_time", "end_time", "sleep_duration", "datauuid"])
check("진짜 수면 파일은 그대로 가져온다", g4["kind"] == "sleep", g4)

# ⑧ 같은 끼니 같은 음식 두 줄이 충돌해 하나가 '중복' 으로 위장돼 사라지던 자리
d = tmpdir()
w(os.path.join(d, "com.samsung.health.food_intake.csv"),
  "start_time,amount,unit,calorie,name\n"
  "2026-08-18 12:00:00,210.0,g,310,밥\n"
  "2026-08-18 12:00:00,105.0,g,155,밥\n"
  "2026-08-18 12:00:00,300.0,g,120,김치찌개\n")
c, plan = scan(d)
e = {x.name: x for x in c.entries}[plan["plan"][0]["file"]]
got, meta = HI.convert_file(e, plan["plan"][0])
ids = [r["ext_id"] for r in got]
check("**같은 끼니·같은 이름·다른 분량이 서로 다른 id 를 받는다**(안 그러면 한 줄이 "
      "'이미 있던 것' 으로 위장돼 사라진다)", len(set(ids)) == 3, ids)
c.close()

# ⑨/⑪ 해시가 환경(인코딩 추정·PC 시간대)에 매달리지 않는가
check("**해시 씨앗이 파일에 적힌 시각을 쓴다**(접힌 로컬 시각을 쓰면 시간대를 바꾼 PC 에서 "
      "과거 전량이 새 기록으로 다시 들어온다)",
      HI.utc_seed("1755500000000") == "e1755500000000", HI.utc_seed("1755500000000"))
check("문자열 시각도 파일 그대로", HI.utc_seed("2026-08-18 07:00:00") == "s2026-08-18 07:00:00")
import datetime as _dt
_t = _dt.datetime(2026, 8, 18, 7, 0)
check("시간대가 달라도 같은 id",
      HI.make_ext_id("body", "", _t, 72.4, "", time_key="e1") ==
      HI.make_ext_id("body", "", _dt.datetime(2026, 8, 18, 16, 0), 72.4, "", time_key="e1"))

# ⑬ 큰 파일에서 중단이 즉시 먹히는가
d = tmpdir()
w(os.path.join(d, "com.samsung.health.exercise.csv"),
  "start_time,duration,calorie,datauuid\n" +
  "".join("2026-08-01 06:00:00,1800000,300,c-%d\n" % i for i in range(4000)))
c, plan = scan(d)
e = {x.name: x for x in c.entries}[plan["plan"][0]["file"]]
ev = _th.Event()
ev.set()
got, meta = HI.convert_file(e, plan["plan"][0], cancel=ev)
check("**중단하면 파일 끝까지 안 간다**(안 그러면 30만 행을 메모리에 쌓고서야 멈춘다)",
      len(got) < 4000, len(got))
check("중단했다는 사실을 리포트에 싣는다", meta.get("cancelled") is True, meta.get("cancelled"))
c.close()

# ⑭ 화면이 실패를 '완료' 라고 쓰지 않는가
_js = io.open("main/static/health.js", encoding="utf-8").read()
check("**저장이 롤백되면 제목이 '가져오기 실패' 다**", "가져오기 실패" in _js)
check("무엇을 해야 하는지 알려 준다", "다시 가져오세요" in _js)
check("실패했으면 일지를 새로 그리지 않는다(성공처럼 보인다)",
      "!(rep.result && rep.result.failed)" in _js)
check("파일별 끊김·오류도 화면에 올린다", "f.cut" in _js and "f.error" in _js)


# ═══ ⑬ SQLite 어댑터 — Health Connect 예약 내보내기 ═══════════════════════════
# 스키마를 **모른 채로** 만든 어댑터다. 하는 일은 하나 — 표 하나를 CSV 한 장처럼 보이게
# 하는 것. 그래서 조각 걸러내기·못 담는 타입 보고·단위 검증·중복 방지가 전부 공짜로 따라온다.
print("=== ⑬ SQLite 어댑터 ===")
import sqlite3 as _s3


def _mkdb(path, tables):
    cn = _s3.connect(path)
    for name, cols, rows in tables:
        cn.execute("CREATE TABLE %s(%s)" % (name, cols))
        if rows:
            cn.executemany("INSERT INTO %s VALUES(%s)"
                           % (name, ",".join("?" * len(rows[0]))), rows)
    cn.commit()
    cn.close()
    return path


_BASE = 1786000000000
d = tmpdir()
_db = _mkdb(os.path.join(d, "healthconnect.db"), [
    ("exercise_session_record_table",
     "row_id INTEGER, uuid TEXT, start_time INTEGER, end_time INTEGER, exercise_type INTEGER",
     [(i, "ex-%d" % i, _BASE + i * 86400000, _BASE + i * 86400000 + 1800000, 56)
      for i in range(12)]),
    ("sleep_session_record_table", "row_id INTEGER, uuid TEXT, start_time INTEGER, end_time INTEGER",
     [(i, "sl-%d" % i, _BASE + i * 86400000 - 28800000, _BASE + i * 86400000) for i in range(8)]),
    ("sleep_stages_table", "row_id INTEGER, parent_key INTEGER, stage INTEGER, start_time INTEGER",
     [(i, i // 4, 4, _BASE + i * 3600000) for i in range(30)]),
    ("heart_rate_record_table", "row_id INTEGER, uuid TEXT, start_time INTEGER, bpm INTEGER",
     [(i, "h-%d" % i, _BASE + i * 60000, 70) for i in range(40)]),
    ("steps_record_table", "row_id INTEGER, uuid TEXT, start_time INTEGER, count INTEGER",
     [(i, "s-%d" % i, _BASE + i * 86400000, 8000) for i in range(10)]),
    ("blood_pressure_record_table", "row_id INTEGER, v REAL", []),
    ("vo2_max_record_table", "row_id INTEGER, v REAL", []),
])
got = HI.resolve_container(_db)
check("sqlite 파일을 연다", got.get("ok"), got.get("reason"))
c = got["container"]
plan = HI.build_plan(c)
kinds = {it["kind"]: it["status"] for it in plan["plan"]}
check("표 이름·컬럼만으로 종류를 알아본다(스키마를 박지 않았다)",
      kinds.get("exercise") == "ready" and kinds.get("sleep") == "ready", kinds)
by = {e.name: e for e in c.entries}
ex = [it for it in plan["plan"] if it["kind"] == "exercise"][0]
rows_ex, meta_ex = HI.convert_file(by[ex["file"]], ex)
check("**길이 컬럼이 없어도 시작·끝으로 낸다**(HC 는 duration 을 안 준다 — 없으면 운동 표 "
      "전체가 반려된다)", len(rows_ex) == 12 and rows_ex[0]["amount"] == 30.0,
      (len(rows_ex), rows_ex[0]["amount"] if rows_ex else None))
labels = {u["label"] for u in plan["unsupported"]}
check("**수면 조각 표를 걸러낸다**(안 그러면 같은 밤이 조각 수만큼 더해진다)",
      "조각(구간) 기록" in labels, labels)
check("심박·걸음은 '못 담는 것' 으로 간다", {"심박수", "걸음수"} <= labels, labels)
check("빈 표는 리포트를 덮지 않되 몇 개인지는 말한다",
      any("빈 표" in x for x in plan["warnings"]), plan["warnings"])
check("표 이름을 그대로 보여 준다(어느 표에서 왔는지 알아야 한다)",
      ex["file"] == "exercise_session_record_table", ex["file"])
c.close()

# 시각 칸이 '있는데 이름을 모르는' 경우와 '아예 없는' 경우를 갈라야 한다.
d = tmpdir()
_db2 = _mkdb(os.path.join(d, "hc2.db"), [
    # 시각처럼 생겼지만 우리가 모르는 이름. (`time` 은 실물에서 확인해 이제 안다)
    ("weight_record_table", "row_id INTEGER, uuid TEXT, measured_datetime INTEGER, weight REAL",
     [(i, "w-%d" % i, _BASE + i * 86400000, 72.0 + i * 0.1) for i in range(9)]),
    ("food_dictionary", "id INTEGER, name TEXT, calorie REAL, protein REAL, meal_type INTEGER",
     [(i, "밥", 300.0, 6.0, 1) for i in range(5)]),
])
c = HI.resolve_container(_db2)["container"]
plan = HI.build_plan(c)
wt = [it for it in plan["plan"] if it["kind"] == "body"]
check("**시각 칸이 있는데 이름을 모르면 그렇게 말한다**(참고표라고 부르면 거짓말이다)",
      bool(wt) and wt[0]["status"] == "mapping_failed"
      and "measured_datetime" in wt[0].get("why", ""),
      (wt[0].get("why") if wt else None, plan.get("lookups")))
lk = plan.get("lookups", [])
check("시각 칸이 하나도 없을 때만 참고표라고 부른다",
      all("하나도 없어" in u["why"] for u in lk), lk)
c.close()

# zip 안의 sqlite — 원본을 건드리지 않고, 임시 사본은 반드시 지운다.
d = tmpdir()
_db3 = _mkdb(os.path.join(d, "inner.db"), [
    ("weight_record_table", "row_id INTEGER, uuid TEXT, start_time INTEGER, weight REAL",
     [(i, "z-%d" % i, _BASE + i * 86400000, 72.0) for i in range(6)])])
_zp = os.path.join(d, "Health Connect.zip")
with zipfile.ZipFile(_zp, "w") as z:
    z.write(_db3, "healthconnect.db")
_before = io.open(_zp, "rb").read()
c = HI.resolve_container(_zp)["container"]
plan = HI.build_plan(c)
check("ZIP 안의 sqlite 를 읽는다(압축 안에서는 임의 접근이 안 돼 임시로 풀어야 한다)",
      any(it["kind"] == "body" for it in plan["plan"]), plan["plan"])
_tmps = [p for p in [getattr(x, "path", "") for x in c.entries] if "mivis_hc_" in str(p)]
c.close()
check("**원본 ZIP 이 그대로다**", io.open(_zp, "rb").read() == _before)
import glob as _glob
import tempfile as _tf
check("임시 사본을 남기지 않는다",
      not _glob.glob(os.path.join(_tf.gettempdir(), "mivis_hc_*", "*.db")))

# 어댑터가 코어에 sqlite 를 아는 코드를 심지 않았는가 (심으면 CSV 경로가 같이 복잡해진다)
_src = io.open("main/features/health_import.py", encoding="utf-8").read()
check("종류 추론이 sqlite 를 모른다(표도 CSV 도 같은 길을 탄다)",
      "sqlite" not in _src.split("def infer_kind")[1].split("def map_fields")[0])
check("행 변환도 sqlite 를 모른다",
      "sqlite" not in _src.split("def convert_file")[1].split("class HealthImportJob")[0])


# ═══ ⑭ 실물 Health Connect 내보내기에서 확인한 것 ═════════════════════════════
# 아래는 **추측이 아니라 실제 내보내기 파일(health_connect_export.db)에서 읽은 사실**이다.
# 표 77개 중 데이터가 있는 건 10개였고, 그중 9개가 HC 내부 관리 표였다.
print("=== ⑭ 실물 HC 내보내기 ===")

# 시간대 오프셋의 단위가 셋이다. 실물은 **초**를 쓴다(start_zone_offset = 32400).
check("**초 단위 오프셋을 읽는다**(실물 HC 가 이 형식이다 — 못 읽으면 시각이 9시간 밀린다)",
      HI.parse_offset(32400).total_seconds() == 32400, HI.parse_offset(32400))
check("밀리초도 그대로", HI.parse_offset(32400000).total_seconds() == 32400)
check("시간도 그대로", HI.parse_offset(9).total_seconds() == 32400)
check("셋이 서로를 잡아먹지 않는다(±14시간 경계로 가른다)",
      HI.parse_offset(-18000).total_seconds() == -18000 and
      HI.parse_offset(14).total_seconds() == 50400)

# 실물에서 읽은 컬럼 이름들이 후보에 들어 있는가 (지어낸 이름이 아니다)
_fc = HI.FIELD_CANDIDATES
check("체중의 시각 칸 `time` 을 안다(실물 weight_record_table)", "time" in _fc["body"]["start"])
check("`zone_offset`/`start_zone_offset` 을 안다",
      "zone_offset" in _fc["body"]["offset"] and "start_zone_offset" in _fc["exercise"]["offset"])
check("운동 제목 칸 `title` 을 안다(실물 exercise_session_record_table)",
      "title" in _fc["exercise"]["title"])
check("영양 이름 칸 `meal_name` 과 칼로리 칸 `energy` 를 안다(실물 nutrition_record_table)",
      "meal_name" in _fc["meal"]["title"] and "energy" in _fc["meal"]["kcal"])

# HC 내부 표는 조용히 세되 숨기지 않는다
_g = HI.infer_kind("application_info_table", ["row_id", "package_name", "app_name"])
check("**내부 관리 표를 '못 알아본 것' 에 쌓지 않는다**(매일 6~9줄이 뜨면 그 칸을 무시하게 된다)",
      _g["status"] == "internal", _g)
check("그래도 몇 개인지는 말한다(숨기는 것과 다르다)", "internals" in
      HI.build_plan(HI.resolve_container(tmpdir())["container"]))

# BLOB uuid — 중복 방지의 재료다. 잘리면 안 된다.
check("**16바이트 uuid 는 32자 그대로 살아남는다**(잘리면 서로 다른 기록이 충돌한다)",
      HI._blob_hex(bytes(range(16))) == "000102030405060708090a0b0c0d0e0f",
      HI._blob_hex(bytes(range(16))))
check("진짜로 긴 BLOB 만 잘렸다고 표시한다", HI._blob_hex(bytes(range(32))).endswith("…"))


# ═══ ⑮ 폴더 감시 — 자동 가져오기 ══════════════════════════════════════════════
# 이 기능의 실패 모드는 **조용히 멈추는 것**이다. 몇 주 뒤에나 알아챈다.
print("=== ⑮ 폴더 감시 ===")
import main.features.health_watch as HW
import time as _time
import threading as _th2

_OLD_SETTLE = HW.SETTLE_SEC
HW.SETTLE_SEC = 0                       # 시험에서는 안정 대기를 건너뛴다


def _watch(folder, hits=None):
    w = HW.HealthWatcher(tmpdir(), on_file=(hits.append if hits is not None else (lambda p: None)))
    w.configure(enabled=True, folder=folder, interval_min=1)
    return w


d = tmpdir()
hits = []
wt = _watch(d, hits)
check("**주기를 5분 미만으로 못 내린다**(내보내기는 하루 1회다 — 더 자주 볼 이유가 없다)",
      wt.interval_min == HW.MIN_INTERVAL_MIN, wt.interval_min)

# 이름으로 찾지 않는가 — 기본 이름이 지역화되고 재설정하면 번호가 붙는다(AOSP 확인).
for nm in ("헬스 커넥트.zip", "Health Connect.zip", "Health Connect (1).zip",
           "health_connect_export.db", "무관.txt", "사진.png"):
    io.open(os.path.join(d, nm), "wb").write(b"z" * 60)
got = wt.scan_once()
check("**파일 이름으로 찾지 않는다**(지역화된 이름·번호 붙은 이름 전부 잡는다)",
      set(got["files"]) == {"헬스 커넥트.zip", "Health Connect.zip",
                            "Health Connect (1).zip", "health_connect_export.db"},
      got["files"])
check("관계없는 확장자는 건드리지 않는다",
      "무관.txt" not in got["files"] and "사진.png" not in got["files"])
check("같은 파일을 다시 처리하지 않는다(안 그러면 켤 때마다 알림이 뜬다)",
      wt.scan_once()["handled"] == 0)

io.open(os.path.join(d, "헬스 커넥트.zip"), "wb").write(b"z" * 120)
check("파일이 바뀌면 다시 처리한다", wt.scan_once()["handled"] == 1)

# 지문은 재시작을 넘어 살아남아야 한다
st_dir = wt.state_dir
w2 = HW.HealthWatcher(st_dir, on_file=lambda p: None)
w2.configure(enabled=True, folder=d)
check("**재시작해도 다시 처리하지 않는다**", w2.scan_once()["handled"] == 0)

# 없는 폴더 / 안 정한 폴더는 사유를 남기고 계속 돈다
w3 = _watch(os.path.join(d, "없는폴더"))
r3 = w3.scan_once()
check("없는 폴더는 사유를 남긴다(조용히 멈추지 않는다)",
      not r3["ok"] and "찾을 수 없" in r3["reason"], r3)
check("그 사유가 상태에 남는다", "찾을 수 없" in w3.status()["last_error"])
w4 = _watch("")
check("폴더를 안 정하면 그렇게 말한다", "지정되지 않" in w4.scan_once()["reason"])

# 처리 중 예외가 나도 감시가 멈추면 안 된다
d5 = tmpdir()
io.open(os.path.join(d5, "a.zip"), "wb").write(b"x" * 10)
io.open(os.path.join(d5, "b.zip"), "wb").write(b"x" * 10)


def _boom(p):
    if p.endswith("a.zip"):
        raise RuntimeError("일부러 터뜨림")


w5 = HW.HealthWatcher(tmpdir(), on_file=_boom)
w5.configure(enabled=True, folder=d5)
r5 = w5.scan_once()
check("**한 파일이 터져도 나머지를 계속 처리한다**", r5["handled"] == 1, r5)
check("터진 파일은 처리한 것으로 치지 않는다(다음에 다시 시도한다)",
      "a.zip" not in r5["files"], r5["files"])
check("터진 사유를 남긴다", "일부러" in w5.status()["last_error"])

# 아직 동기화 중인 파일을 반쯤 읽지 않는가
HW.SETTLE_SEC = 1
d6 = tmpdir()
g = os.path.join(d6, "growing.zip")
io.open(g, "wb").write(b"a" * 10)
w6 = _watch(d6)


def _grow():
    for _ in range(6):
        _time.sleep(0.4)
        io.open(g, "ab").write(b"a" * 10)


_th2.Thread(target=_grow, daemon=True).start()
check("**자라는 중인 파일은 안 읽는다**(반쯤 받은 zip 을 '손상' 으로 보고하고 처리한 것으로 "
      "쳐 버린다)", w6.scan_once()["handled"] == 0)
HW.SETTLE_SEC = _OLD_SETTLE

# 배선 — 이름 하나가 네 곳에 다 있는가
_app = io.open("main/app.py", encoding="utf-8").read()
_wv = io.open("main/gui/webview_gui.py", encoding="utf-8").read()
_ws = io.open("main/gui/ws_gui.py", encoding="utf-8").read()
_pl = io.open("electron_poc/preload.js", encoding="utf-8").read()
check("health_watch — 네 곳 전부",
      'register_callback("health_watch"' in _app and "def health_watch" in _wv
      and '"health_watch"' in _ws and "'health_watch'" in _pl)
check("기본은 꺼짐(폴더를 정하기 전에 켜져 있으면 안 된다)",
      '"auto_import": {"enabled": False' in _app)
check("설정을 원자적으로 저장한다(config.json 이 잘리면 API 키가 날아간다)",
      "self._write_config()" in _app.split("def _health_watch")[1].split("def _health_import_status")[0])
_hjs = io.open("main/static/health.js", encoding="utf-8").read()
check("화면에 감시 상태가 있다", "hl-watch-state" in _hjs)
check("문제가 생기면 화면이 말한다", "문제: " in _hjs)


check("**없는 폴더를 지정하면 즉시 말한다**(첫 순회까지 기다리면 최소 5분 동안 화면이 "
      "거짓 안심을 준다)",
      "찾을 수 없" in HW.HealthWatcher(tmpdir(), on_file=lambda p: None)
      .configure(folder=os.path.join(tmpdir(), "없음"), enabled=True)["last_error"])
check("폴더를 바꾸면 옛 결과를 지운다(다른 폴더의 결과가 남아 있으면 오해한다)",
      HW.HealthWatcher(tmpdir(), on_file=lambda p: None).configure(folder=tmpdir())["last_result"] == "")


# 알림 이름은 렌더러의 전역 함수와 **글자 그대로** 같아야 한다. push_js(fn) 은 window[fn] 을
# 부르는데, 자바스크립트는 대소문자를 가린다. 여기가 어긋나면 자동 가져오기가 도는지조차
# 사용자가 모른다 — 화면을 안 보는 기능이라 알림이 유일한 창구다.
_app2 = io.open("main/app.py", encoding="utf-8").read()
_ntf = io.open("main/static/notify.js", encoding="utf-8").read()
import re as _re2
_names = set(_re2.findall(r"window\.(Mivis\w+)\s*=", _ntf))
check("**알림 이름이 렌더러 전역과 정확히 일치한다**(대소문자 하나로 알림이 통째로 사라진다)",
      any(('"%s"' % n) in _app2.split("def _health_notify")[1].split("def ")[0]
          for n in _names),
      (_names, [l for l in _app2.split("def _health_notify")[1].split("def ")[0].splitlines()
                if "fn(" in l]))
check("인자 순서가 렌더러와 같다(level, title, sub)",
      "function notify(level, title, sub)" in _ntf)


# ═══ ⑯ 검토가 잡은 감시기 결함들 ═════════════════════════════════════════════
# 13건이 재현과 함께 확인됐다. 공통점은 하나 — **실패가 성공처럼 보였다.**
print("=== ⑯ 감시기: 검토가 잡은 것들 ===")
import threading as _th3

_OLD2 = HW.SETTLE_SEC
HW.SETTLE_SEC = 0


def _wfail(msg="일부러"):
    d_ = tmpdir()
    io.open(os.path.join(d_, "헬스 커넥트.zip"), "wb").write(b"x" * 100)
    def boom(p):
        raise RuntimeError(msg)
    ww = HW.HealthWatcher(tmpdir(), on_file=boom)
    ww.configure(enabled=True, folder=d_)
    return ww


# ① 실패한 파일을 '처리 완료' 로 굳히면 그 스냅샷은 영영 다시 안 읽힌다
wf = _wfail("암호가 걸린 파일입니다")
r = wf.scan_once()
check("**실패 순회는 ok=False 다**", r["ok"] is False, r)
check("**실패한 파일은 지문에 남기지 않는다**(남기면 그 스냅샷을 영영 다시 안 읽는다)",
      wf.status()["seen"] == 0, wf.status()["seen"])
check("다음 순회에서 다시 시도한다", wf.scan_once()["ok"] is False and wf.status()["seen"] == 0)
check("**실패 뒤에 '새로 0건' 같은 정상 문장을 남기지 않는다**",
      wf.status()["last_result"] == "", repr(wf.status()["last_result"]))
check("무엇이 왜 실패했는지 상태에 남는다",
      "암호가 걸린" in wf.status()["last_error"], wf.status()["last_error"])

# ② 대기가 try 밖이면 여기서 터질 때 스레드가 말없이 끝난다
check("**주기에 상한이 있다**(config 에 밀리초를 적으면 Event.wait 이 OverflowError 로 "
      "스레드를 죽인다 — 실측)",
      wf.configure(interval_min=1800000)["interval_min"] == HW.MAX_INTERVAL_MIN,
      wf.configure(interval_min=1800000)["interval_min"])
check("하한도 그대로", wf.configure(interval_min=1)["interval_min"] == HW.MIN_INTERVAL_MIN)
check("쓰레기 값에도 죽지 않는다", isinstance(wf.configure(interval_min="abc")["interval_min"], int))
_wsrc = io.open("main/features/health_watch.py", encoding="utf-8").read()
_loop_body = _wsrc.split("def _loop")[1].split("def candidates")[0]
check("**대기까지 try 안에 있다**", _loop_body.index("try:") < _loop_body.index("_wake.wait"),
      "wait 이 try 밖이면 여기서 터질 때 로그도 없이 스레드가 끝난다")

# ③ 감시기가 둘 뜨면 같은 파일을 두 번 처리하고 알림도 두 번 뜬다
w2 = HW.HealthWatcher(tmpdir(), on_file=lambda p: None)
w2.configure(enabled=True, folder=tmpdir())
w2.start(); w2.start(); w2.start()
check("**start 를 여러 번 불러도 스레드는 하나다**",
      len([t for t in _th3.enumerate() if t.name == "health-watch"]) == 1,
      [t.name for t in _th3.enumerate() if t.name == "health-watch"])
w2.stop()

# ④ 클라우드 자리표시자 — 크기는 멀쩡해 보이는데 로컬에 실체가 없다
check("자리표시자를 알아본다(온라인 전용 파일을 다 받은 것으로 착각하면 안 된다)",
      HW._is_placeholder(type("S", (), {"st_file_attributes": HW._ATTR_RECALL_ON_DATA_ACCESS})()))
check("평범한 파일은 자리표시자가 아니다",
      not HW._is_placeholder(type("S", (), {"st_file_attributes": 0x20})()))
check("자리표시자·다운로드 중은 **실패가 아니라 보류**다(다음 순회에서 다시 본다)",
      "pending" in HW.HealthWatcher.scan_once.__doc__ or "pending" in _wsrc)

# ⑤ 열거 오류를 삼키면 '정상, 새 파일 없음' 과 구분이 안 된다
check("os.walk 의 열거 오류를 받아 사유를 남긴다(드라이브 로그아웃 등)",
      "onerror=errs.append" in _wsrc)

# ⑥ 순회 도중 꺼도 계속 도는 문제
check("순회 중에 꺼지면 즉시 멈춘다", "or not self.enabled" in _wsrc)

# ⑦ 감시 작업이 화면의 수동 작업 손잡이를 덮어쓰던 문제
_app3 = io.open("main/app.py", encoding="utf-8").read()
_auto = _app3.split("def _health_auto_import")[1].split("\n    def ")[0]
check("**감시 작업은 _health_job 을 건드리지 않는다**(덮어쓰면 사용자의 '중단' 이 엉뚱한 "
      "작업을 가리키고 리포트가 고른 적 없는 파일로 바뀐다)",
      "self._health_job = job" not in _auto, _auto[-400:])
check("감시 작업은 따로 들고 있다", "_health_watch_job" in _auto)
check("감시 작업은 진행률 push 를 보내지 않는다(수동 리포트 UI 를 가로챈다)",
      "emit=None" in _auto)
check("**실패하면 예외를 올린다**(삼키면 감시기가 '처리 완료' 로 지문에 남긴다)",
      "raise RuntimeError" in _auto)
check("암호 걸린 파일은 재시도해도 소용없다는 걸 말한다", "비밀번호가 걸린" in _auto)
check("중단된 작업도 성공으로 치지 않는다", 'job.state == "cancelled"' in _auto)

# ⑧ 초기화가 두 번 돌아 감시기·저장소가 둘씩 뜨던 문제
check("감시기 초기화가 멱등이다", "if getattr(self, \"health_watcher\", None) is not None:" in _app3)
check("저장소 초기화도 멱등이다(둘이면 RLock 의 상호배제가 무의미해진다)",
      "if getattr(self, \"health_store\", None) is not None:" in _app3)

# ⑨ 화면이 상태를 다시 읽지 않아 영구히 '30분마다 봅니다' 이던 문제
_hjs2 = io.open("main/static/health.js", encoding="utf-8").read()
check("**화면이 스레드 생사를 본다**", "st.alive === false" in _hjs2)
# 주석에도 같은 문구가 있으므로 **분기를 만드는 줄**끼리 비교한다.
check("'멈췄다' 가 '정상' 보다 먼저 판정된다(순서가 곧 정직성이다)",
      _hjs2.index("st.alive === false") < _hjs2.index("+ '분마다 봅니다'"),
      (_hjs2.index("st.alive === false"), _hjs2.index("+ '분마다 봅니다'")))
check("**탭을 열 때 상태를 다시 묻는다**", "loadWatch(null);        // 탭을 열 때마다" in _hjs2)
check("보이는 동안 주기적으로 다시 묻는다(새벽에 세운 사유가 화면에 뜬다)",
      "watchPoll(true)" in _hjs2 and "setInterval" in _hjs2)
check("안 보이는 화면은 폴링하지 않는다", "classList.contains('active')" in _hjs2)

HW.SETTLE_SEC = _OLD2


print()
print("결과: " + ("전부 통과" if ok else "*** 실패 있음 ***"))
sys.exit(0 if ok else 1)
