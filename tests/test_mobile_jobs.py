# -*- coding: utf-8 -*-
"""작업 결과 뷰 모델 저장소 — 자르는 쪽(PC)이 조용히 거짓말하기 쉬운 자리들.

이 층에서 조용히 잘못될 수 있는 것들:
  ① 필터 칩의 개수를 **거른 뒤** 세면 고른 칩만 숫자를 갖고 나머지는 전부 0 이 된다.
     화면은 멀쩡해 보이는데 "변경 8건"이 사라진다.
  ② 로그의 total 은 PC 가 가진 전체(184)고 스냅샷은 그중 18줄만 들고 있다.
     '더 불러오기'를 total 로 판단하면 다 보낸 뒤에도 버튼이 안 죽고, 눌러도 아무 일이 없다.
  ③ 축소본이 없는데 축소본이라고 답하면, 폰은 '원본은 설정에서'라고 적어 놓고 이미 원본을
     받고 있다 — 설정을 켜도 아무것도 안 달라지는 화면이 된다(§1.2 상태 정직성).
  ④ 이미지 이름은 **폰이 준 문자열**이다. 한 겹만 막으면 언젠가 job 폴더 밖이 열린다.
"""
import logging
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, ".")

_STATE = tempfile.mkdtemp(prefix="mivis-jobstest-")
os.environ["MIVIS_STATE_DIR"] = _STATE     # 실데이터(characters/·config.json)와 격리

from main.mobile.mobile_jobs import (JobStore, register, slice_view, KINDS, KIND_ALL,
                              DEFAULT_DIFF_PAGE, Image)

logging.disable(logging.CRITICAL)
ok = True

TOKEN = "j" * 40


def check(label, cond, extra=""):
    global ok
    print(("  OK   " if cond else "  FAIL ") + label + ((" | " + str(extra)) if extra else ""))
    if not cond:
        ok = False


def store_at(sub):
    """검사마다 다른 폴더 — 한 검사가 남긴 job 이 다음 검사의 목록에 끼지 않게."""
    d = Path(_STATE) / sub
    d.mkdir(parents=True, exist_ok=True)
    return JobStore(lambda: d)


def try_put(st, view):
    """거절되어야 하는 뷰 모델용 — 거절되면 None, 저장되면 그 id."""
    try:
        return st.put(view)
    except ValueError:
        return None


def diff_items():
    """v9 프로토타입의 실제 diff 12건 — 변경 8 · 추가 1 · 삭제 1 · 불일치 2."""
    mk = lambda kind, addr, nm, ty, o, n: {"kind": kind, "addr": addr, "nm": nm,
                                           "ty": ty, "o": o, "n": n}
    return [
        # ⚠ 앞의 두 건에는 v9 가 실어 두던 색(k)을 일부러 남겨 둔다 — 저장 단계에서
        #    버려지는지 보기 위해서다(색 매핑은 폰이 가진다).
        dict(mk("변경", "0x0142", "MotorRatedRPM", "u16", "1750", "1800"), k="#a99fd6"),
        dict(mk("변경", "0x0188", "CoolPumpWearLvlEn", "u16", "0", "1"), color="#a99fd6"),
        mk("불일치", "0x01A4", "DcLinkOvThresh", "f32→u16", "float32", "uint16"),
        mk("추가", "0x0210", "GscLclResFreq", "u16", "—", "1420"),
        mk("삭제", "0x0266", "LegacyFanCtrl", "u16", "1", "—"),
        mk("변경", "0x02F0", "MscFluxObsGain", "f32", "0.85", "0.92"),
        mk("변경", "0x0318", "GscPllBandwidth", "f32", "25.0", "31.5"),
        mk("불일치", "0x0338", "PumpRunHours", "u16→u32", "uint16", "uint32"),
        mk("변경", "0x0344", "PumpSwapHours", "u16", "500", "720"),
        mk("변경", "0x0380", "DcLinkUvThresh", "u16", "480", "495"),
        mk("변경", "0x03B2", "MscCarrierFreq", "u16", "4000", "5000"),
        mk("변경", "0x0428", "HdpHeartbeatMs", "u16", "1000", "500"),
    ]


def log_lines(n=18):
    return [["warn" if i == 2 else "info", "case%d  line %02d" % (i % 3 + 1, i)]
            for i in range(n)]


def view_model(**over):
    v = {
        "id": "job_0819_nvram_diff",
        "title": "NVRAM 파라미터 테이블 diff",
        "src": "vfd_param_gen · VBA 파이프라인",
        "createdAt": "2026-08-19T18:26:00+09:00",
        # ⚠ 프로토타입 v9 는 톤을 't' 라고 쓴다. 정본은 §7.1 의 'tone' 이다.
        "summary": [{"k": "대조", "v": 951}, {"k": "변경", "v": "12"},
                    {"k": "타입 불일치", "v": "2", "t": "warn"}],
        "blocks": [
            {"type": "diff", "title": "변경 목록", "page": 6, "items": diff_items()},
            {"type": "table", "title": "타입 불일치 상세",
             "cols": ["주소", "이름", "NVRAM", "구조체"],
             "rows": [["0x01A4", "DcLinkOvThresh", "u16", ["float32", "bad"]]]},
            {"type": "log", "title": "실행 로그", "page": 6, "total": 184,
             "lines": log_lines()},
        ],
    }
    v.update(over)
    return v


print("\n[1] 저장 — 정본 한 장이 남는가")

st = store_at("s1")
jid = st.put(view_model())
check("put 이 id 를 돌려준다", jid == "job_0819_nvram_diff", jid)
check("view.json 한 장으로 남는다", (st.job_dir(jid) / "view.json").is_file())

raw = st.get(jid)
check("정본은 잘리지 않는다(12건 그대로)", len(raw["blocks"][0]["items"]) == 12,
      len(raw["blocks"][0]["items"]))
check("★ 색을 저장하지 않는다(팔레트가 바뀌어도 스냅샷을 소급 수정할 일이 없게)",
      not any(k in raw["blocks"][0]["items"][0] for k in ("k", "color", "colour")),
      raw["blocks"][0]["items"][0])
check("summary 의 t 를 정본 이름 tone 으로 통일한다(§7.1)",
      [s.get("tone") for s in raw["summary"]] == ["", "", "warn"], raw["summary"])
check("summary 값은 문자열로 통일한다(모노 표기)", raw["summary"][0]["v"] == "951")

st.put(view_model(id="job_0819_psim", title="GSC 개루프 PSIM 시뮬",
                  createdAt="2026-08-18T22:10:00+09:00", blocks=[]))
lst = st.list()
check("목록은 최신 우선", [j["id"] for j in lst] == ["job_0819_nvram_diff", "job_0819_psim"],
      [j["id"] for j in lst])
check("목록은 네 칸만 싣는다(본문은 열 때 가져간다)",
      set(lst[0]) == {"id", "title", "src", "createdAt"}, lst[0])
check("없는 job 은 None(예외로 화면을 깨지 않는다)", st.get("job_없음") is None)

check("제목 없는 뷰 모델은 거절한다(목록에서 무엇인지 알 수 없다)",
      try_put(st, {"title": "  "}) is None)
check("모르는 블록 타입은 저장 단계에서 거절한다(폰에 렌더러가 없다)",
      try_put(st, {"title": "x", "blocks": [{"type": "chart"}]}) is None)
check("★ 모르는 diff 분류도 거절한다(색바 없이 그려져 무슨 변경인지 못 말한다)",
      try_put(st, {"title": "x", "blocks":
                   [{"type": "diff", "items": [{"kind": "수정"}]}]}) is None)


print("\n[2] 자르기 — PC 가 몇 개를 실어 보내는가")

st2 = store_at("s2")
jid2 = st2.put(view_model())
v = st2.view(jid2)
d = v["blocks"][0]
check("안 물어보면 PC 가 정한 page 만큼(6)", d["shown"] == 6 and len(d["items"]) == 6, d["shown"])
check("page 를 함께 알려준다(폰이 다음 요청 크기를 안다)", d["page"] == 6, d["page"])
check("total 과 more 를 함께 준다", d["total"] == 12 and d["more"] is True, d)
check("요청한 만큼 실어 보낸다", st2.view(jid2, diff=9)["blocks"][0]["shown"] == 9)
check("다 보내면 more 가 죽는다(더 없는데 버튼이 살아 있으면 안 된다)",
      st2.view(jid2, diff=12)["blocks"][0]["more"] is False)
check("더 달라고 해도 있는 만큼만", st2.view(jid2, diff=999)["blocks"][0]["shown"] == 12)
check("★ 잘라 보내도 정본은 안 잘린다",
      len(st2.get(jid2)["blocks"][0]["items"]) == 12)
check("표는 자르지 않는다(§F-5 는 가로 스크롤)", len(v["blocks"][1]["rows"]) == 1)
check("표의 문제 셀은 [값, 톤] 그대로 흘린다",
      v["blocks"][1]["rows"][0][3] == ["float32", "bad"], v["blocks"][1]["rows"][0])


print("\n[3] 필터 — 칩이 자기 개수를 말할 수 있는가")

f = st2.view(jid2, kind="불일치")["blocks"][0]
check("서버가 걸러서 보낸다(미결항목 #1 — 폰의 로컬 필터는 로드된 범위만 본다)",
      [i["kind"] for i in f["items"]] == ["불일치", "불일치"], f["items"])
check("total 은 거른 뒤 기준(카드 머리의 N/M 은 지금 목록을 말한다)", f["total"] == 2, f["total"])
check("어떤 필터가 걸렸는지 되돌려준다", f["filter"] == "불일치", f["filter"])
check("★ counts 는 **거르기 전** 전체 기준(걸러진 뒤 세면 자기 자신만 남는다)",
      f["counts"] == {KIND_ALL: 12, "변경": 8, "추가": 1, "삭제": 1, "불일치": 2}, f["counts"])
check("0건인 분류도 칩에 남는다(사라지면 '없다'는 걸 못 본다)",
      all(k in st2.view(jid2)["blocks"][0]["counts"] for k in KINDS))
check("전체 칩은 필터 없음과 같다", st2.view(jid2, kind=KIND_ALL)["blocks"][0]["total"] == 12)

try:
    st2.view(jid2, kind="수정")
    bad_kind = False
except ValueError:
    bad_kind = True
check("★ 모르는 분류를 빈 목록으로 답하지 않는다(그건 '그 분류가 없다'는 거짓말이다)",
      bad_kind)


print("\n[4] 로그 — PC 에 남은 줄과 스냅샷이 든 줄을 구분하는가")

lg = st2.view(jid2)["blocks"][2]
check("안 물어보면 블록의 page 만큼(6)", lg["shown"] == 6, lg["shown"])
check("total 은 PC 가 가진 전체(184)", lg["total"] == 184, lg["total"])
check("have 는 이 스냅샷이 든 줄(18)", lg["have"] == 18, lg["have"])
check("레벨은 info/warn/error 로만", set(l[0] for l in lg["lines"]) <= {"info", "warn", "error"})
full = st2.view(jid2, log=18)["blocks"][2]
check("★ 스냅샷을 다 보내면 more 가 죽는다(total 로 재면 영원히 True 라 "
      "'더 불러오기'가 눌러도 아무 일이 없는 버튼이 된다)", full["more"] is False, full["more"])
check("그래도 total 은 184 라고 말한다(이후 줄은 PC 에 있음)", full["total"] == 184)
check("중간까지만 보내면 more 가 산다", st2.view(jid2, log=10)["blocks"][2]["more"] is True)


print("\n[5] 이미지 — 축소본인지 원본인지 정직한가")

st3 = store_at("s3")
outside = Path(_STATE) / "src_imgs"
outside.mkdir(parents=True, exist_ok=True)
png = outside / "bode.png"
if Image is not None:
    Image.new("RGB", (1024, 420), (10, 8, 20)).save(str(png))
else:
    png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\0" * 64)   # PIL 없는 환경

jid3 = st3.put({"title": "GSC 개루프 PSIM 시뮬", "id": "job_psim",
                "blocks": [{"type": "image", "title": "LCL 필터 주파수 응답",
                            "src": str(png)}]})
im = st3.get(jid3)["blocks"][0]
check("원본 파일을 스냅샷 폴더로 들인다(다음 회차가 덮어써도 지난 그림이 안 바뀐다)",
      (st3.job_dir(jid3) / "bode.png").is_file())
check("src 는 이 게이트웨이가 서빙하는 상대 경로다",
      im["src"] == "/v1/jobs/job_psim/img/bode.png", im["src"])

hi = st3.view(jid3, hires=True)["blocks"][0]
check("hires 면 원본 경로", hi["src"].endswith("/bode.png") and hi["hires"] is True, hi)

lo = st3.view(jid3, hires=False)["blocks"][0]
if Image is not None:
    check("PC 가 원본 크기를 읽어 실어 준다(폰이 자리를 미리 잡게)",
          (im["w"], im["h"]) == (1024, 420), (im.get("w"), im.get("h")))
    check("기본은 축소본(§F-5)", lo["src"].endswith("/bode.thumb.png"), lo["src"])
    check("축소본이라고 정직하게 말한다", lo["hires"] is False, lo)
    thumb = st3.job_dir(jid3) / "bode.thumb.png"
    check("축소본 파일이 원본 옆에 있다", thumb.is_file())
    p, is_thumb = st3.thumbnail(jid3, "bode.png")
    check("thumbnail() 이 축소본을 준다", is_thumb and p.name == "bode.thumb.png", p)
    thumb.unlink()
    p2, is_thumb2 = st3.thumbnail(jid3, "bode.png")
    check("★ 축소본이 없으면 원본을 주되 **그 사실을 알린다**",
          p2.name == "bode.png" and is_thumb2 is False, (p2, is_thumb2))
    check("★ 그때 응답도 '이건 원본이다'라고 말한다(설정을 켜도 안 달라지는 화면 방지)",
          st3.view(jid3, hires=False)["blocks"][0]["hires"] is True)
else:
    check("Pillow 가 없어도 죽지 않는다 — 원본을 주고 원본이라고 말한다",
          lo["src"].endswith("/bode.png") and lo["hires"] is True, lo)

jid4 = st3.put({"title": "그림 없는 작업", "id": "job_noimg",
                "blocks": [{"type": "image", "title": "없는 그림",
                            "src": str(outside / "nope.png")}]})
miss = st3.get(jid4)["blocks"][0]
check("★ 못 찾은 이미지는 없다고 표시한다(조용히 넘기면 폰에 깨진 상자가 뜬다)",
      miss.get("missing") is True and miss["src"] == "", miss)


print("\n[6] 경로 탈출 — job 폴더 밖은 절대 안 열리는가")

for bad in ("../view.json", "..\\view.json", "a/b.png", "a\\b.png", "..",
            "C:/Windows/win.ini", ".hidden", "", "x" * 200):
    try:
        st3.image_path(jid3, bad)
        blocked = False
    except ValueError:
        blocked = True
    check("이미지 이름 거절: %r" % bad, blocked)

for bad in ("..", "../..", "a/b", "a\\b", ".ssh"):
    try:
        st3.get(bad)
        blocked = False
    except ValueError:
        blocked = True
    check("job id 거절: %r" % bad, blocked)

check("멀쩡한 이름은 통과한다", st3.image_path(jid3, "bode.png") is not None)
check("job 폴더에 없는 이름은 None(400 이 아니라 404 가 되게)",
      st3.image_path(jid3, "other.png") is None)
ghost = st3.get("job_유령")
check("없는 id 를 물어봐도 빈 폴더를 만들지 않는다(목록이 유령으로 차지 않게)",
      ghost is None and not (st3.root() / "job_유령").exists())


print("\n[7] 라우트 — 문이 잠겨 있고 쿼리가 통하는가")

from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

api = FastAPI()


def _auth(request):
    got = request.headers.get("authorization") or ""
    if got != "Bearer " + TOKEN:
        raise HTTPException(status_code=401, detail="unauthorized")


rdir = Path(_STATE) / "s7"
rdir.mkdir(parents=True, exist_ok=True)
registry = {}
deps = SimpleNamespace(auth=_auth, app=None, calls=None, state_dir=lambda: rdir,
                       character=lambda: "", registry=registry)
rstore = register(api, deps)
check("register 가 store 를 돌려준다", isinstance(rstore, JobStore))
check("registry 에 자기 store 를 넣는다(피드가 job:<id> 를 확인할 수 있게)",
      registry.get("jobs") is rstore)

rjid = rstore.put(view_model())
if Image is not None:
    Image.new("RGB", (900, 300), (0, 0, 0)).save(str(outside / "chart.png"))
else:
    (outside / "chart.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\0" * 64)
rstore.put({"title": "차트만 있는 작업", "id": "job_chart",
            "blocks": [{"type": "image", "title": "응답", "src": str(outside / "chart.png")}]})

client = TestClient(api)
H = {"Authorization": "Bearer " + TOKEN}

check("토큰 없이 목록을 못 본다", client.get("/v1/jobs").status_code == 401)
check("토큰 없이 뷰 모델을 못 본다", client.get("/v1/jobs/" + rjid).status_code == 401)
check("토큰 없이 이미지도 못 본다",
      client.get("/v1/jobs/job_chart/img/chart.png").status_code == 401)

r = client.get("/v1/jobs", headers=H)
check("목록이 나온다", r.status_code == 200 and r.json()["ok"], r.text[:200])
check("목록에 두 건", len(r.json()["jobs"]) == 2, r.json())

r = client.get("/v1/jobs/%s" % rjid, headers=H)
j = r.json()
check("뷰 모델이 나온다", r.status_code == 200 and j["ok"] and j["id"] == rjid, r.text[:200])
check("기본 절단이 걸려 있다", j["blocks"][0]["shown"] == DEFAULT_DIFF_PAGE,
      j["blocks"][0]["shown"])

j = client.get("/v1/jobs/%s?diff=3&log=2&kind=변경" % rjid, headers=H).json()
check("diff·log·kind 쿼리가 통한다",
      j["blocks"][0]["shown"] == 3 and j["blocks"][2]["shown"] == 2
      and j["blocks"][0]["total"] == 8, [j["blocks"][0]["shown"], j["blocks"][2]["shown"]])
check("걸러도 counts 는 전체 기준", j["blocks"][0]["counts"]["불일치"] == 2, j["blocks"][0]["counts"])

r = client.get("/v1/jobs/%s?kind=수정" % rjid, headers=H)
check("모르는 분류는 400 으로 말한다", r.status_code == 400, r.text[:120])
check("없는 job 은 404", client.get("/v1/jobs/job_없음", headers=H).status_code == 404)

img = client.get("/v1/jobs/job_chart", headers=H).json()["blocks"][0]
r = client.get(img["src"], headers=H)
check("응답이 알려준 src 로 이미지를 받아 간다", r.status_code == 200 and len(r.content) > 0,
      r.status_code)
check("없는 이미지는 404",
      client.get("/v1/jobs/job_chart/img/none.png", headers=H).status_code == 404)
check("★ 경로 탈출은 400 으로 잘라 낸다(백슬래시는 URL 에서 경로 구분자가 아니라 "
      "한 조각째로 핸들러까지 온다 — 여기서 막아야 한다)",
      client.get("/v1/jobs/job_chart/img/..%5Cview.json", headers=H).status_code == 400)
# %2F 는 디코드되면 경로 구분자가 되어 라우트 자체가 안 잡힌다(404). 어느 쪽 코드든
# **내용이 나가지 않는 것**이 핵심이라 둘 다 통과로 본다.
esc = client.get("/v1/jobs/job_chart/img/..%2Fview.json", headers=H)
check("슬래시로 도망가도 뷰 모델이 새지 않는다",
      esc.status_code in (400, 404) and "blocks" not in esc.text, esc.status_code)
check("점으로 시작하는 이름도 400",
      client.get("/v1/jobs/job_chart/img/.env", headers=H).status_code == 400)
check("hires=1 이면 원본 경로",
      client.get("/v1/jobs/job_chart?hires=1", headers=H).json()["blocks"][0]["hires"] is True)


print("\n[8] 망가진 것 — 하나가 전체를 죽이는가")

st8 = store_at("s8")
st8.put(view_model(id="job_good"))
broken = st8.root() / "job_broken"
broken.mkdir(parents=True, exist_ok=True)
(broken / "view.json").write_text("{ 이건 JSON 이 아니다", encoding="utf-8")
lst8 = st8.list()
check("★ 깨진 뷰 모델 하나가 목록 전체를 죽이지 않는다",
      [x["id"] for x in lst8] == ["job_good"], lst8)
check("깨진 것은 열어도 None(예외가 아니라 없다고 답한다)", st8.get("job_broken") is None)

(broken / "view.json").write_text("[]", encoding="utf-8")
check("JSON 이지만 뷰 모델이 아닌 것도 건너뛴다", [x["id"] for x in st8.list()] == ["job_good"])

sliced = slice_view({"title": "손으로 고친 것",
                     "blocks": [{"type": "chart"}, {"type": "diff", "items": []}]})
check("모르는 블록 타입은 응답에서 뺀다(폰에 렌더러가 없어 화면이 조용히 빈다)",
      [b["type"] for b in sliced["blocks"]] == ["diff"], sliced["blocks"])

print()
print("결과:", "전부 통과" if ok else "*** 실패 있음 ***")
sys.exit(0 if ok else 1)
