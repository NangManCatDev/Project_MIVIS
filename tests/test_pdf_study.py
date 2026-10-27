# -*- coding: utf-8 -*-
"""PDF 학습 도구 — 뷰어 옆(캐릭터가 서 있던 칼럼)에 붙는 Q&A·퀴즈·번역·OCR.

이 기능이 조용히 틀리는 방식은 셋이다.

  ① **근거가 거짓말을 한다.** 단어만 겹친 청크를 근거로 달면 "p.7 을 보세요" 가 엉뚱한
     곳을 가리킨다. 그래서 유사도 게이트 + LLM 의 [[USED]] 표기 **둘 다** 통과한 것만
     근거로 남는지 본다.
  ② **번역이 원문과 어긋난다.** 문장 인덱스가 1:1 이 아니면 동기 강조가 딴 문장을 켠다.
     길이가 안 맞으면 정렬을 포기하고 통짜 번역으로 물러나는지 본다.
  ③ **브리지 이름이 한 곳에서 빠진다.** 네 곳(app.register / JsApi / _WS_RETURN /
     preload)에 같은 이름이 없으면 Electron 경로에서 'not allowed' 로 조용히 죽는다.

원본 PDF 를 건드리지 않는 것도 함께 본다 — 사용자가 방금 클릭한 자기 파일이다.
"""
import io
import json
import logging
import math
import os
import shutil
import sys
import tempfile
import types
import zlib
from pathlib import Path

sys.path.insert(0, ".")
from _appsrc import app_source  # main/app.py + main/app_parts/*.py

_STATE = tempfile.mkdtemp(prefix="pdfstudy-test-")
os.environ["MIVIS_STATE_DIR"] = _STATE

from main.features import pdf_study as M  # noqa: E402  (MIVIS_STATE_DIR 를 먼저 세운다)

logging.disable(logging.CRITICAL)
ok = True

# 이 저장소에 딸린 텍스트 PDF. 없으면 엔진 검사는 건너뛰고 배선 검사만 한다.
PDF = "BDI_edu/textbook_book/unit_1.pdf"


def check(label, cond, extra=""):
    global ok
    print(("  OK   " if cond else "  FAIL ") + label + ((" | " + str(extra)) if extra else ""))
    if not cond:
        ok = False


# ═══════════════════════════════════════════════════════════════════════════
# 가짜 OpenAI — 네트워크·요금 없이 파이프라인 전체를 돌린다
# ═══════════════════════════════════════════════════════════════════════════
def _vec(text, dims=64):
    """문자 3-gram 해시 벡터. 비슷한 글이 실제로 비슷한 점수를 받는다.

    ⚠ 버킷은 crc32 로 잡는다. 내장 hash() 는 프로세스마다 시드가 달라서
      (PYTHONHASHSEED) 같은 문장이 실행마다 다른 벡터가 되고, 유사도 게이트
      검사가 어쩌다 한 번씩 떨어진다 — 실제로 그렇게 됐다.

    ⚠ 진짜 임베딩과 다른 점 하나: 3-gram 이라 두세 글자짜리 질의는 영벡터가 된다.
      그래서 아래 검사의 질의는 본문 청크에서 떠 온다.
    """
    v = [0.0] * dims
    t = "".join((text or "").split()).lower()
    for i in range(max(0, len(t) - 2)):
        v[zlib.crc32(t[i:i + 3].encode("utf-8")) % dims] += 1.0
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


class FakeOpenAI:
    def __init__(self):
        self.chat_calls = []
        self.embed_batches = []
        self.reply = "기본 답변"
        self.embeddings = types.SimpleNamespace(create=self._embed)
        self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=self._chat))

    def _embed(self, model=None, input=None):
        self.embed_batches.append(len(input))
        return types.SimpleNamespace(
            data=[types.SimpleNamespace(embedding=_vec(t)) for t in input])

    def _chat(self, model=None, messages=None, temperature=None, max_tokens=None):
        self.chat_calls.append(messages)
        r = self.reply(messages) if callable(self.reply) else self.reply
        return types.SimpleNamespace(
            choices=[types.SimpleNamespace(message=types.SimpleNamespace(content=r))])


if not os.path.isfile(PDF):
    print("=== 엔진 (건너뜀 — %s 없음) ===" % PDF)
else:
    fake = FakeOpenAI()
    eng = M.PdfStudy(lambda: {"llm": {"provider": "openai", "api_key": "sk-test", "model": "gpt-4o"}})
    eng._openai = lambda: fake          # noqa: E731

    print("=== ① 문서 열기 — 원본은 읽기만 ===")
    before = os.stat(PDF)
    r = eng.open_doc(PDF)
    check("연다", r.get("ok"), r)
    doc = r["doc_id"]
    cache = Path(_STATE) / "pdf_study" / doc
    check("페이지 수를 센다", r["pages"] == 16, r["pages"])
    check("텍스트 PDF 를 스캔본으로 오인하지 않는다", r["scanned"] is False)
    after = os.stat(PDF)
    check("**원본을 건드리지 않는다**(mtime·크기 그대로)",
          (before.st_mtime_ns, before.st_size) == (after.st_mtime_ns, after.st_size))
    check("**원본을 복사해 오지 않는다**(캐시에 pdf 없음)", not list(cache.glob("*.pdf")))
    check("doc_id 는 경로+mtime+크기로 정해진다(같은 파일 → 같은 id)",
          eng.open_doc(PDF)["doc_id"] == doc)

    print("=== ② 페이지 렌더 — 이미지와 좌표가 같은 자를 쓴다 ===")
    pg = eng.page(doc, 2, 1.5, 1.0)
    check("PNG 를 굽는다", pg.get("ok") and Path(pg["image"]).stat().st_size > 1000, pg.get("error"))
    check("문장 좌표를 함께 준다", len(pg["sentences"]) > 0)
    check("좌표는 0~1 정규화(줌이 변해도 그대로 쓸 수 있다)",
          all(0 <= q["x"] <= 1 and 0 <= q["y"] <= 1 for s in pg["sentences"] for q in s))
    hi = eng.page(doc, 2, 1.5, 2.0)
    check("**dpr 은 표시 크기를 바꾸지 않는다**(고DPI 에서 오버레이가 밀리면 안 된다)",
          hi["width"] == pg["width"] and hi["height"] == pg["height"], (hi["width"], pg["width"]))
    check("dpr 이 다르면 다른 파일에 굽는다", hi["image"] != pg["image"])
    check("고dpr 파일이 실제로 더 크다",
          Path(hi["image"]).stat().st_size > Path(pg["image"]).stat().st_size)
    check("범위 밖 페이지는 클램프한다(예외로 죽지 않는다)", eng.page(doc, 9999)["page"] == 16)

    print("=== ③ 임베딩 — 큰 문서에서 요청이 터지지 않는다 ===")
    fake.reply = "답변." + chr(10) + "[[USED: none]]"
    eng.ask(doc, "역사란 무엇인가")
    check("**배치를 잘라 보낸다**(한 번에 다 보내면 토큰 상한에 걸려 통째로 실패)",
          fake.embed_batches and all(n <= M.EMBED_BATCH for n in fake.embed_batches),
          fake.embed_batches)
    store = json.loads(eng._vec_path(doc).read_text(encoding="utf-8"))
    check("청크를 만든다", len(store["chunks"]) > 0, len(store["chunks"]))
    check("청크마다 페이지를 붙인다(근거를 페이지로 되짚기 위해)",
          all("page" in c for c in store["chunks"]))

    # ── 임베딩을 JSON 이 아니라 float32 이진으로 둔다 ──
    # 1536차원 하나가 JSON 으로는 26KB(실측). 상한 4000청크면 vec.json 만 105MB 가 되고
    # 질문할 때마다 그걸 통째로 파싱한다. 같은 값이 float32 로는 6KB 다.
    check("**벡터를 JSON 에 적지 않는다**", "vectors" not in store, list(store.keys()))
    check("float32 파일로 따로 둔다", eng._vec_bin(doc).exists())
    check("차원을 메타에 적어 둔다(파일 길이만으로 형태를 되찾지 않게)",
          store.get("dim", 0) > 0, store.get("dim"))
    _j, _b = eng._vec_path(doc).stat().st_size, eng._vec_bin(doc).stat().st_size
    _n = len(store["chunks"])
    check("옛 JSON 형식보다 작다", (_j + _b) < _n * 26 * 1024, "%dKB vs %dKB" % ((_j + _b) // 1024, _n * 26))

    # ── 옛 캐시 이전 — **다시 임베딩하지 않는다**(돈이 든다) ──
    _emb_before = len(fake.embed_batches)
    _old = dict(store)
    _old["vectors"] = [[0.5] * store["dim"] for _ in range(_n)]
    _old.pop("dim", None)
    eng._vec_path(doc).write_text(json.dumps(_old), encoding="utf-8")
    eng._vec_bin(doc).unlink()
    _st2 = eng._store(doc)
    check("옛 형식(JSON 안 vectors)을 float32 로 옮긴다", eng._vec_bin(doc).exists())
    check("옮긴 뒤 JSON 에서 vectors 를 뺀다", "vectors" not in _st2)
    check("**이전에 재임베딩하지 않는다**(값은 이미 있고 재임베딩은 요금이다)",
          len(fake.embed_batches) == _emb_before, len(fake.embed_batches) - _emb_before)

    # ── 이진 파일이 깨졌을 때 ──
    eng._vec_bin(doc).write_bytes(bytes(7))          # 청크 수의 배수가 아닌 길이
    _hits, _emb = eng._search(doc, "아무 질의")
    check("**깨진 임베딩 파일은 키워드 검색으로 물러난다**(예외로 죽지 않는다)",
          _emb is False and isinstance(_hits, list))
    eng._vec_path(doc).unlink(missing_ok=True)
    eng._vec_bin(doc).unlink(missing_ok=True)
    eng._store(doc)                                      # 다음 검사를 위해 되살린다

    print("=== ④ 근거 — 두 관문을 다 통과한 것만 남는다 ===")
    r = eng.ask(doc, "역사란 무엇인가")
    check("[[USED: none]] 이면 근거를 달지 않는다",
          r["sources"] == [] and r["grounded"] is False, r["sources"])
    check("[[USED]] 표기는 사용자에게 보이지 않는다", "USED" not in r["answer"], r["answer"])

    probe = store["chunks"][3]["text"][:120]        # 본문에서 뜬 질의(가짜 임베더 특성)
    hits, embedded = eng._search(doc, probe)
    check("관련 본문은 유사도 게이트를 넘는다",
          hits[0]["score"] >= M.RAG_MIN_SCORE, [h["score"] for h in hits])
    target = hits[0]["page"]
    fake.reply = "근거에 따르면 (p.%d)" % target + chr(10) + "[[USED: p.%d]]" % target
    r = eng.ask(doc, probe)
    check("**LLM 이 실제로 쓴 페이지만 근거로 남는다**",
          bool(r["sources"]) and all(s["page"] == target for s in r["sources"]), r["sources"])
    check("근거에 문장 인덱스가 붙는다(클릭 시 그 문단으로 이동)",
          all(isinstance(s["sents"], list) for s in r["sources"]))
    fake.reply = "일반 지식 답변" + chr(10) + "[[USED: p.999]]"
    check("**없는 페이지를 표기해도 근거를 만들어 내지 않는다**",
          eng.ask(doc, probe)["sources"] == [])

    print("=== ⑤ 퀴즈 — 인용구를 실제 위치로 되짚는다 ===")
    sents = eng._sent_texts(doc, [target])[target]
    quote = max(sents, key=len)
    fake.reply = lambda m: json.dumps({"questions": [{
        "question": "문제?", "choices": ["a", "b", "c", "d"], "answer_index": 2,
        "explanation": "해설 (p.%d)" % target, "source_quote": quote, "hint": "힌트",
    }]}, ensure_ascii=False)
    r = eng.quiz(doc, 3, "hard")
    q0 = r["questions"][0]
    check("인용구가 실제 페이지로 매핑된다",
          q0["source"] and q0["source"]["page"] == target, q0.get("source"))
    check("출처에 문장 인덱스가 있다", q0["source"] and len(q0["source"]["sents"]) >= 1)
    fake.reply = "이건 JSON 이 아닙니다"
    r = eng.quiz(doc, 3, "easy")
    check("**JSON 이 아니면 빈 목록으로 물러난다**(예외로 탭을 죽이지 않는다)",
          r["ok"] and r["questions"] == [], r)

    print("=== ⑥ 번역 — 인덱스가 1:1 이 아니면 정렬을 포기한다 ===")
    n_src = len(eng._page_sents(doc, [target])[target])
    fake.reply = lambda m: json.dumps(["번역%d" % i for i in range(n_src)], ensure_ascii=False)
    r = eng.translate(doc, target)
    check("문장 수가 원문과 정확히 같다", len(r["sentences"]) == n_src, (len(r["sentences"]), n_src))
    n_before = len(fake.chat_calls)
    check("두 번째 호출은 캐시", eng.translate(doc, target)["cached"] is True)
    check("캐시 적중이면 LLM 을 부르지 않는다", len(fake.chat_calls) == n_before)
    check("force 면 다시 번역한다", eng.translate(doc, target, force=True)["cached"] is False)
    fake.reply = lambda m: json.dumps(["길이가", "안맞음"], ensure_ascii=False)
    r = eng.translate(doc, target, force=True)
    check("**길이가 어긋나면 정렬을 포기한다**(딴 문장을 강조하느니 통짜 번역)",
          r["sentences"] is None, r["sentences"])
    check("정렬을 포기해도 본문은 준다", bool(r["text"]))

    print("=== ⑦ OCR — 본문을 갈아엎으면 파생물도 같이 간다 ===")
    prog = []
    fake.reply = "OCR 로 읽은 본문입니다. 두 번째 문장도 있습니다."
    vec_before = eng._vec_path(doc).read_text(encoding="utf-8")
    r = eng.ocr(doc, on_progress=lambda d, t: prog.append((d, t)))
    check("전사한다", r.get("ok"), r)
    check("페이지마다 진행을 알린다(몇 분짜리라 화면이 멈춘 걸로 보이면 안 된다)",
          len(prog) == 16 and prog[-1] == (16, 16), prog[-1:])
    check("페이지 상한을 지킨다(비용 안전장치)", r["pages"] <= M.MAX_OCR_PAGES)
    check("본문이 교체된다", "OCR 로 읽은 본문" in (cache / "text.txt").read_text(encoding="utf-8"))
    check("**옛 번역 캐시를 버린다**(원문이 바뀌었는데 옛 번역이 남으면 딴 글이 붙는다)",
          not list(cache.glob("tr_*.json")))
    check("**벡터스토어를 다시 만든다**", eng._vec_path(doc).read_text(encoding="utf-8") != vec_before)
    check("meta 가 스캔본 딱지를 뗀다",
          eng._docs[doc]["meta"]["ocr"] is True and eng._docs[doc]["meta"]["scanned"] is False)
    fake.reply = "죄송하지만 이미지에서 텍스트를 추출할 수 없습니다."
    check("**모델의 거부 문구를 본문으로 오인하지 않는다**", eng.ocr(doc).get("ok") is False)

    print("=== ⑧ 키가 없을 때 — 되는 것과 안 되는 것을 갈라 말한다 ===")
    os.environ.pop("OPENAI_API_KEY", None)
    eng2 = M.PdfStudy(lambda: {"llm": {"provider": "openai", "api_key": ""}})
    r2 = eng2.open_doc(PDF)
    check("키 없이도 문서는 열린다", r2["ok"])
    check("키 없이도 페이지는 그려진다(뷰어는 LLM 과 무관하다)", eng2.page(r2["doc_id"], 1)["ok"])
    a = eng2.ask(r2["doc_id"], "질문")
    check("**Q&A 는 왜 안 되는지 말한다**(빈 답으로 뭉개지 않는다)",
          a["ok"] is False and "API 키" in a["error"], a)

    print("=== ⑨ 잘못된 입력 ===")
    check("없는 파일", eng.open_doc("C:/no/such/file.pdf")["ok"] is False)
    check("열지 않은 문서", eng.ask("0123456789abcdef", "q")["ok"] is False)
    check("빈 질문", eng.ask(doc, "   ")["ok"] is False)

# ═══════════════════════════════════════════════════════════════════════════
# 배선 — 이름이 한 곳이라도 빠지면 Electron 경로에서 조용히 죽는다
# ═══════════════════════════════════════════════════════════════════════════
print("=== ⑩ 브리지 배선 (네 곳) ===")
app_src = app_source()
wv = io.open("main/gui/webview_gui.py", encoding="utf-8").read()
ws = io.open("main/gui/ws_gui.py", encoding="utf-8").read()
pl = io.open("electron_poc/preload.js", encoding="utf-8").read()

for name in ("pdf_study_open", "pdf_study_page", "pdf_study_ask",
             "pdf_study_quiz", "pdf_study_translate", "pdf_study_ocr"):
    check("%s — 네 곳 전부" % name,
          ('register_callback("%s"' % name) in app_src
          and ("def %s" % name) in wv
          and ('"%s"' % name) in ws
          and ("'%s'" % name) in pl)

check("**오래 걸리는 호출에 타임아웃 예외를 준다**(15초로 끊으면 답 다 쓰고 버려진다)",
      all(("pdf_study_%s:" % k) in pl for k in ("ask", "quiz", "translate")))
check("**OCR 은 타임아웃 예외가 아니라 푸시로 푼다**(몇 분짜리라 요청-응답에 못 담는다)",
      "'pdf_study_ocr'" in pl and "pdf_study_ocr:" not in pl
      and 'push_js("pdfStudyOcr"' in app_src)
check("OCR 은 즉시 반환한다(스레드로 넘긴다)",
      'name="pdf-study-ocr"' in app_src and 'threading.Thread' in app_src)

print("=== ⑪ 화면 — 도구는 캐릭터가 서 있던 자리에 선다 ===")
js = io.open("main/static/js/tabs/pdf_study.js", encoding="utf-8").read()
css = io.open("main/static/css/style.css", encoding="utf-8").read()
html = io.open("main/static/index.html", encoding="utf-8").read()
fs = io.open("main/static/js/tabs/fs_browser.js", encoding="utf-8").read()

check("**도구 칼럼 폭 = --char-w**(Live2D·캐릭터 이미지와 같은 사각형)",
      ".pdfs-tool {" in css and "width: var(--char-w)" in css.split(".pdfs-tool {")[1][:200])
check("캐릭터 규칙도 같은 토큰을 쓴다(둘이 같이 움직인다)",
      "width: var(--char-w)" in css.split("#vn-live2d-box {")[1][:250])
check("PDF 를 열면 학습 탭으로 간다", "window.MivisPdfStudy.open(path, name)" in fs)
check("**모듈이 없으면 옛 뷰어로 물러난다**(탭이 안 열리는 것보다 낫다)",
      "else openPdfTab(path, name)" in fs)
check("스크립트를 fs_browser 뒤에 싣는다(탭 인프라가 먼저 있어야 한다)",
      html.index('src="js/tabs/fs_browser.js"') < html.index('src="js/tabs/pdf_study.js"'))
check("**한글 IME 조합 중 Enter 를 가로채지 않는다**(조합 중간 글자가 질문으로 나간다)",
      "ev.isComposing || ev.keyCode === 229" in js)
check("**api 객체가 아니라 그 메서드가 함수인지 기다린다**(풀스크린에서 빈손 로드)",
      "typeof a[method] === 'function'" in js)
check("근거 강조는 렌더가 끝난 뒤에 한다(오버레이가 있어야 강조할 것이 있다)",
      "renderPage(st, page).then(" in js)
check("응답이 늦게 와도 지금 보는 페이지를 덮지 않는다",
      "if (r.page === st.page && st.trOn)" in js)
check("**번역 탭을 떠나면 번역이 꺼진다**(안 보이는 번역이 페이지마다 요금을 문다)",
      "st.trOn = (name === 'tr')" in js)
check("도구 3탭(대화·퀴즈·번역)이 한 칼럼에 있다",
      "'chat', '💬 대화'" in js and "'quiz', '📝 퀴즈'" in js and "'tr', '🌐 번역'" in js)
check("**EDU 모드의 교재 PDF 학습과 라벨이 갈려 있다**(둘은 다른 도구다)",
      "handleEduPdf()" in html and "교재 PDF 학습" in html
      and html.count('aria-label="PDF 학습"') == 0)
check("정오답을 색만으로 말하지 않는다(기호를 함께 붙인다)",
      ".choice.correct::after" in css and ".choice.wrong::after" in css)

shutil.rmtree(_STATE, ignore_errors=True)

print()
print("결과: " + ("전부 통과" if ok else "*** 실패 있음 ***"))
sys.exit(0 if ok else 1)
