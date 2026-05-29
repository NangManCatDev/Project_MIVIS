"""교재 학습 카테고리 — PDF 기반. 'PDF 학습'(pdf_routes)을 본떠 만든 **독립 영역**이다.

설계 원칙:
- pdf_routes(=PDF 학습)는 수정하지 않는다. 무거운 RAG/저장/번역/OCR 파이프라인은
  pdf_routes 의 헬퍼를 **그대로 재사용**한다(재구현 금지).
- 저장 공간만 분리한다: pdf_routes 의 이메일 기반 경로 함수에 **네임스페이스 키**를 넘겨
  교재 파일을 `pdfs/tb_shared/`(공용)·`pdfs/tb_u_<email>/`(개인) 아래에 둔다.
  → PDF 학습의 `pdfs/<email>/` 목록을 전혀 건드리지 않는다.
- 대화는 `intention='textbook_study'` 로 태깅해 PDF 학습·튜터와 분리한다.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse

from ._layout_shared import inject_topbar
from . import pdf_routes as P  # PDF 학습 파이프라인 재사용 (수정 금지)

logger = logging.getLogger(__name__)
router = APIRouter()

TB_SHARED = "tb_shared"                       # 공용 교재 네임스페이스
def _tb_personal(email: str) -> str:          # 개인 교재 네임스페이스
    return "tb_u_" + email

# 정답표 DB(사용자가 시험별로 채워 넣는 곳). 파일명 <exam_code>.json, '_' 로 시작하면 숨김.
EXAM_KEYS_DIR = Path(__file__).resolve().parent.parent / "exam_keys"
EXAM_KEYS_DIR.mkdir(parents=True, exist_ok=True)


def _load_exam_key(code: str) -> Optional[Dict[str, Any]]:
    if not re.fullmatch(r"[\w\-]+", code or ""):
        return None
    fp = EXAM_KEYS_DIR / f"{code}.json"
    if not fp.exists():
        return None
    try:
        return json.loads(fp.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def _resolve_ns(email: str, pdf_id: str) -> Tuple[str, str]:
    """pdf_id 가 개인/공용 중 어디에 있는지 판정. (네임스페이스 키, scope) 반환."""
    personal = _tb_personal(email)
    if P._pdf_paths(personal, pdf_id)["pdf"].exists():
        return personal, "personal"
    if P._pdf_paths(TB_SHARED, pdf_id)["pdf"].exists():
        return TB_SHARED, "shared"
    raise HTTPException(status_code=404, detail="교재를 찾을 수 없습니다.")


def _save_tb_conversation(email: str, question: str, answer: str, topic: str) -> None:
    db = P._student_db(email)
    if not db.exists():
        return
    try:
        conn = sqlite3.connect(db)
        try:
            conn.execute(
                "INSERT INTO conversations (question, answer, intention, topic, timestamp) "
                "VALUES (?, ?, ?, ?, ?)",
                (question, answer, "textbook_study", topic, datetime.now(timezone.utc).isoformat()),
            )
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error as e:
        logger.warning(f"교재 대화 저장 실패: {e}")


# ---------------------------------------------------------------------------
# 업로드 / 목록 / 삭제 / 파일 / 레이아웃 / 메타
# ---------------------------------------------------------------------------
SUBCATEGORIES = ("교재", "기출문제")


@router.post("/api/textbook/upload")
async def upload_textbook(
    file: UploadFile = File(...),
    title: str = Form(""),
    scope: str = Form("personal"),       # personal | shared(공용)
    subcategory: str = Form("교재"),      # 교재 | 기출문제
    authorization: Optional[str] = Header(None),
) -> Dict[str, Any]:
    email = P._require_email(authorization)
    if not file.filename or not file.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="PDF 파일만 업로드 가능합니다.")
    scope = "shared" if scope == "shared" else "personal"
    subcategory = subcategory if subcategory in SUBCATEGORIES else "교재"
    ns = TB_SHARED if scope == "shared" else _tb_personal(email)

    pdf_id = uuid.uuid4().hex
    paths = P._pdf_paths(ns, pdf_id)
    data = await file.read()
    if len(data) > P.MAX_PDF_BYTES:
        raise HTTPException(status_code=413, detail=f"20MB 이하 PDF만 허용됩니다. (현재 {len(data)//1024}KB)")
    paths["pdf"].write_bytes(data)

    text, page_count = P._extract_pdf_text(paths["pdf"])
    paths["txt"].write_text(text, encoding="utf-8")
    content_chars = P._content_chars(text)
    is_scanned = content_chars < max(50, page_count * 20)

    try:
        layout = P._build_layout(paths["pdf"])
        paths["layout"].write_text(json.dumps(layout, ensure_ascii=False), encoding="utf-8")
    except Exception as e:
        logger.warning(f"[교재][{email}] 레이아웃 전처리 실패(무시): {e}")

    store = P._build_vector_store(ns, pdf_id, text)
    meta = {
        "pdf_id": pdf_id,
        "filename": file.filename,
        "title": title.strip() or file.filename.rsplit(".", 1)[0],
        "pages": page_count,
        "size": len(data),
        "uploaded_at": datetime.now(timezone.utc).isoformat(),
        "char_count": len(text),
        "content_chars": content_chars,
        "scanned": is_scanned,
        "rag_chunks": len(store.get("chunks", [])),
        "rag_has_embeddings": store.get("has_embeddings", False),
        "scope": scope,
        "subcategory": subcategory,
        "owner": email,
    }
    P._save_meta(paths["meta"], meta)
    logger.info(f"[교재][{email}] 업로드: {file.filename} scope={scope} sub={subcategory} ({page_count}p, chunks={meta['rag_chunks']})")
    return meta


def _list_dir(ns: str, scope: str, email: str) -> List[Dict[str, Any]]:
    base = P._user_dir(ns)
    out: List[Dict[str, Any]] = []
    for meta_path in sorted(base.glob("*.meta.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        meta = P._load_meta(meta_path)
        if not meta:
            continue
        meta["scope"] = scope
        meta.setdefault("subcategory", "교재")
        meta["can_delete"] = (scope == "personal") or (meta.get("owner") == email)
        if scope == "shared":
            meta["title"] = "📢 " + meta.get("title", "(제목 없음)")
        out.append(meta)
    return out


@router.get("/api/textbook/list")
def list_textbooks(authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    email = P._require_email(authorization)
    items = _list_dir(TB_SHARED, "shared", email) + _list_dir(_tb_personal(email), "personal", email)
    return {"email": email, "items": items}


@router.delete("/api/textbook/{pdf_id}")
def delete_textbook(pdf_id: str, authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    # 교재 삭제는 읽기 전용 모드에서도 허용 (공용은 등록자만)
    email = P._require_email(authorization)
    ns, scope = _resolve_ns(email, pdf_id)
    paths = P._pdf_paths(ns, pdf_id)
    if scope == "shared" and P._load_meta(paths["meta"]).get("owner") != email:
        raise HTTPException(status_code=403, detail="공용 교재는 등록자만 삭제할 수 있습니다.")
    for p in paths.values():
        if p.exists():
            p.unlink()
    base = P._user_dir(ns)
    for extra in [P._vec_path(ns, pdf_id), *base.glob(f"{pdf_id}.tr_*.json")]:
        if extra.exists():
            extra.unlink()
    return {"success": True, "pdf_id": pdf_id}


@router.get("/api/textbook/{pdf_id}/file")
def get_textbook_file(pdf_id: str, token: str = "", authorization: Optional[str] = Header(None)):
    auth_header = authorization or (f"Bearer {token}" if token else None)
    email = P._require_email(auth_header)
    ns, _ = _resolve_ns(email, pdf_id)
    paths = P._pdf_paths(ns, pdf_id)
    return FileResponse(paths["pdf"], media_type="application/pdf")


@router.get("/api/textbook/{pdf_id}/layout")
def get_textbook_layout(pdf_id: str, authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    email = P._require_email(authorization)
    ns, _ = _resolve_ns(email, pdf_id)
    paths = P._pdf_paths(ns, pdf_id)
    try:
        return P._ensure_layout(paths)
    except Exception as e:
        logger.warning(f"[교재][{email}] 레이아웃 생성 실패: {e}")
        return {"version": 1, "pages": []}


# 정답표 DB 라우트는 '/api/textbook/{pdf_id}'(1세그먼트) 보다 먼저 등록해야 가려지지 않음.
@router.get("/api/textbook/exam-keys")
def list_exam_keys(authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    """정답표 DB 목록 — exam_keys/*.json (사용자가 시험별로 추가)."""
    P._require_email(authorization)
    items = []
    for fp in sorted(EXAM_KEYS_DIR.glob("*.json")):
        if fp.name.startswith("_"):
            continue
        data = _load_exam_key(fp.stem) or {}
        ans = data.get("answers") or {}
        items.append({"code": fp.stem, "title": data.get("title") or fp.stem, "count": len(ans)})
    return {"items": items}


@router.get("/api/textbook/exam-keys/{code}")
def get_exam_key(code: str, authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    """정답표 1개 — {exam_code, title, answers:{q:{a,p}}, explanations?}."""
    P._require_email(authorization)
    data = _load_exam_key(code)
    if data is None:
        raise HTTPException(status_code=404, detail="정답표를 찾을 수 없습니다.")
    return data


@router.get("/api/textbook/{pdf_id}")
def get_textbook_meta(pdf_id: str, authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    email = P._require_email(authorization)
    ns, _ = _resolve_ns(email, pdf_id)
    paths = P._pdf_paths(ns, pdf_id)
    if not paths["meta"].exists():
        raise HTTPException(status_code=404, detail="메타데이터가 없습니다.")
    return P._load_meta(paths["meta"])


@router.get("/api/textbook/{pdf_id}/text")
def get_textbook_text(pdf_id: str, authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    """추출(또는 OCR)된 본문 텍스트 — '텍스트 보기/다운로드'용."""
    email = P._require_email(authorization)
    ns, _ = _resolve_ns(email, pdf_id)
    paths = P._pdf_paths(ns, pdf_id)
    if not paths["txt"].exists():
        raise HTTPException(status_code=404, detail="텍스트가 없습니다. 먼저 OCR을 실행하세요.")
    meta = P._load_meta(paths["meta"])
    return {"pdf_id": pdf_id, "title": meta.get("title", ""),
            "text": paths["txt"].read_text(encoding="utf-8")}


# ---------------------------------------------------------------------------
# Q&A / 퀴즈 / 번역 / OCR — pdf_routes 파이프라인 재사용, 저장은 네임스페이스, 태그는 textbook_study
# ---------------------------------------------------------------------------
@router.post("/api/textbook/{pdf_id}/ask")
def ask_textbook(pdf_id: str, body: P.AskRequest, authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    email = P._require_email(authorization)
    ns, _ = _resolve_ns(email, pdf_id)
    paths = P._pdf_paths(ns, pdf_id)
    if not paths["txt"].exists():
        raise HTTPException(status_code=404, detail="교재 텍스트가 없습니다.")
    question = (body.question or "").strip()
    if not question:
        raise HTTPException(status_code=400, detail="질문이 비어 있습니다.")
    meta = P._load_meta(paths["meta"])

    store = P._load_vector_store(ns, pdf_id) or P._build_vector_store(ns, pdf_id, paths["txt"].read_text(encoding="utf-8"))
    if not store.get("chunks"):
        msg = ("이 교재에서는 본문 텍스트를 찾지 못했습니다. 스캔(이미지) PDF로 보입니다. "
               "내용 기반 답변을 위해 OCR이 필요합니다.")
        return {"question": question, "answer": msg, "pdf_title": meta.get("title"), "sources": [], "grounded": False}

    hits = P._rag_search(ns, pdf_id, question, top_k=P.RAG_TOP_K)
    emb = bool(store.get("has_embeddings"))
    relevant = [h for h in hits if h["score"] >= P.RAG_MIN_SCORE] if emb else [h for h in hits if h["score"] > 0]
    rag_context = P._format_rag_context(relevant)
    user_ctx = P._user_context_snippet(email)
    kb_ctx = P._kb_context_snippet(question)

    if rag_context:
        pdf_block = f"[검색된 교재 청크 (top {len(relevant)})]\n{rag_context}"
    else:
        pdf_block = "[검색된 교재 청크]\n(질문과 직접 관련된 내용을 교재에서 찾지 못했습니다.)"
    prompt = (
        f"[교재 제목]\n{meta.get('title','(제목 없음)')}\n"
        f"[교재 페이지 수]\n{meta.get('pages','?')}\n\n"
        f"{pdf_block}\n\n"
        f"{('[학습자 맥락]' + chr(10) + user_ctx + chr(10) + chr(10)) if user_ctx else ''}"
        f"{(kb_ctx + chr(10) + chr(10)) if kb_ctx else ''}"
        f"[사용자 질문]\n{question}\n\n"
        "위 규칙에 따라 답하고, 마지막 줄에 [[USED: ...]] 표기를 반드시 넣으세요."
    )
    answer = P._get_llm().ask_with_fallback(prompt, system=P._load_qa_system_prompt())

    used_pages_llm = None
    m = re.search(r"\[\[?\s*USED\s*:\s*([^\]]*)\]\]?", answer, re.IGNORECASE)
    if m:
        inside = m.group(1)
        answer = re.sub(r"\s*\[\[?\s*USED\s*:[^\]]*\]\]?\s*$", "", answer, flags=re.IGNORECASE).strip()
        if re.search(r"none|없음", inside, re.IGNORECASE) or not re.search(r"\d", inside):
            used_pages_llm = set()
        else:
            used_pages_llm = {int(x) for x in re.findall(r"\d+", inside)}
    _save_tb_conversation(email, question, answer, topic=meta.get("title", "교재 학습"))

    sent_map = P._sentences_for_pages(paths["pdf"], {h["page"] for h in relevant if h.get("page")})
    sources = []
    for h in relevant:
        page = h.get("page")
        page_sents = sent_map.get(page, [])
        sents = P._locate_chunk_sentences(h.get("text", ""), page_sents)
        snippet = page_sents[sents[0]].strip() if sents else re.sub(r"\s+", " ", h.get("text", "").strip())
        sources.append({"page": page, "score": h["score"], "snippet": snippet[:90], "sents": sents})
    if used_pages_llm is not None:
        sources = [s for s in sources if s["page"] in used_pages_llm]
    return {"question": question, "answer": answer, "pdf_title": meta.get("title"),
            "sources": sources, "grounded": bool(sources)}


@router.post("/api/textbook/{pdf_id}/quiz")
def make_textbook_quiz(pdf_id: str, body: P.QuizRequest, authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    email = P._require_email(authorization)
    ns, _ = _resolve_ns(email, pdf_id)
    paths = P._pdf_paths(ns, pdf_id)
    if not paths["txt"].exists():
        raise HTTPException(status_code=404, detail="교재 텍스트가 없습니다.")
    n = max(1, min(body.num_questions, 15))
    difficulty = body.difficulty if body.difficulty in {"easy", "medium", "hard"} else "medium"
    meta = P._load_meta(paths["meta"])

    if not P._load_vector_store(ns, pdf_id):
        P._build_vector_store(ns, pdf_id, paths["txt"].read_text(encoding="utf-8"))
    context, pages = P._build_quiz_context(ns, pdf_id, n)
    if not context:
        context = P._truncate_for_context(paths["txt"].read_text(encoding="utf-8"), limit=40_000)

    template = P._load_quiz_prompt_template()
    prompt = (template.replace("<<N>>", str(n)).replace("<<DIFFICULTY>>", difficulty)
                      .replace("<<TITLE>>", meta.get("title", "")).replace("<<CONTEXT>>", context))
    raw = P._get_llm().ask_with_fallback(prompt, system=P.QUIZ_SYSTEM, fallback_response='{"questions":[]}')
    try:
        match = re.search(r"\{[\s\S]*\}", raw)
        data = json.loads(match.group(0)) if match else {}
        questions = data.get("questions", [])
        if not isinstance(questions, list):
            questions = []
    except Exception as e:
        logger.warning(f"교재 퀴즈 파싱 실패: {e}")
        questions = []
    for q in questions:
        if isinstance(q, dict):
            q["source"] = P._locate_quote(paths["pdf"], pages, str(q.get("source_quote") or ""))
    return {"pdf_title": meta.get("title"), "difficulty": difficulty,
            "questions": questions, "source_pages": pages, "prompt_file": P.QUIZ_PROMPT_FILE}


@router.post("/api/textbook/{pdf_id}/translate")
def translate_textbook(pdf_id: str, body: P.TranslateRequest, authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    email = P._require_email(authorization)
    ns, _ = _resolve_ns(email, pdf_id)
    paths = P._pdf_paths(ns, pdf_id)
    if not paths["txt"].exists():
        raise HTTPException(status_code=404, detail="교재 텍스트가 없습니다.")
    page = max(1, int(body.page))
    lang = body.lang or "ko"
    cache_path = P._tr_path(ns, pdf_id, lang)
    cache: Dict[str, Any] = {}
    if cache_path.exists():
        try:
            cache = json.loads(cache_path.read_text(encoding="utf-8"))
        except Exception:
            cache = {}
    key = str(page)
    entry = cache.get(key)
    if not body.force and isinstance(entry, dict) and "text" in entry:
        return {"page": page, "lang": lang, **entry, "cached": True}

    sentences_src = P._page_sentences_text(paths["pdf"], page) if paths["pdf"].exists() else []
    aligned = P._translate_sentences(sentences_src, lang) if sentences_src else None
    if aligned is not None:
        result = {"sentences": aligned, "text": " ".join(aligned)}
    else:
        src = P._page_source_text(paths, page)
        if not src:
            return {"page": page, "lang": lang, "sentences": [], "text": "(이 페이지에는 번역할 텍스트가 없습니다.)", "cached": False}
        if len(src) > P.MAX_TRANSLATE_CHARS:
            src = src[:P.MAX_TRANSLATE_CHARS] + "\n\n…(이하 생략)"
        prompt = (f"[원문 — {page}페이지]\n{src}\n\n"
                  "위 페이지 내용을 한국어로 번역하세요. 단락은 빈 줄로 구분하고, 번역문만 출력하세요.")
        translated = P._get_llm().ask_with_fallback(
            prompt, system=P._load_translate_system_prompt(),
            fallback_response="(번역에 실패했습니다. 잠시 후 다시 시도해 주세요.)").strip()
        result = {"sentences": None, "text": translated}
    cache[key] = result
    try:
        cache_path.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    except Exception as e:
        logger.warning(f"교재 번역 캐시 저장 실패: {e}")
    return {"page": page, "lang": lang, **result, "cached": False}


@router.post("/api/textbook/{pdf_id}/ocr")
def ocr_textbook(pdf_id: str, authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    # OCR 은 읽기 전용 모드에서도 허용 (스캔 교재의 내용 기반 학습을 위해)
    email = P._require_email(authorization)
    ns, _ = _resolve_ns(email, pdf_id)
    paths = P._pdf_paths(ns, pdf_id)
    client = P._get_openai_client()
    if client is None:
        raise HTTPException(status_code=503, detail="OCR에는 OPENAI_API_KEY가 필요합니다.")
    text, n = P._ocr_pdf_vision(paths["pdf"], client)
    content = P._content_chars(text)
    if content == 0:
        return {"ok": False, "message": "OCR로도 텍스트를 추출하지 못했습니다.", "pages": n}
    paths["txt"].write_text(text, encoding="utf-8")
    try:
        paths["layout"].write_text(json.dumps(P._build_layout(paths["pdf"]), ensure_ascii=False), encoding="utf-8")
    except Exception as e:
        logger.warning(f"교재 OCR 후 레이아웃 재생성 실패: {e}")
    for trf in P._user_dir(ns).glob(f"{pdf_id}.tr_*.json"):
        try:
            trf.unlink()
        except Exception:
            pass
    store = P._build_vector_store(ns, pdf_id, text)
    meta = P._load_meta(paths["meta"])
    meta.update({"char_count": len(text), "content_chars": content, "scanned": False, "ocr": True,
                 "rag_chunks": len(store.get("chunks", [])), "rag_has_embeddings": store.get("has_embeddings", False)})
    P._save_meta(paths["meta"], meta)
    return {"ok": True, "pages": n, "content_chars": content, "chunks": meta["rag_chunks"]}


# ---------------------------------------------------------------------------
# 페이지 — PDF 학습 화면을 그대로 파생(엔드포인트만 /api/textbook/* 로 치환)
# ---------------------------------------------------------------------------
_INJECT = """
<style>
  /* '내 PDF' 패널 안 하위 분류 박스(아코디언) */
  .tb-scope-line { padding:4px 10px 2px; font-size:11.5px; color:#64748b; }
  .tb-scope-line label { display:flex; align-items:center; gap:5px; cursor:pointer; }
  .tb-grp { border:1px solid #e5e7eb; border-radius:10px; margin:8px; overflow:hidden; background:#fff; }
  .tb-grp-head { display:flex; align-items:center; gap:6px; padding:9px 11px; cursor:pointer;
      font-weight:700; font-size:13px; color:#334155; background:#f1f5f9; user-select:none; }
  .tb-grp-head:hover { background:#e9eef5; }
  .tb-grp-cnt { color:#94a3b8; font-weight:600; font-size:11.5px; }
  .tb-grp-caret { font-size:11px; color:#94a3b8; transition:transform .15s; display:inline-block; }
  .tb-grp.open .tb-grp-caret { transform:rotate(90deg); }
  .tb-grp-add { margin-left:auto; border:1px solid #c7d2fe; background:#eef1f8; color:#4f46e5;
      border-radius:7px; padding:0 8px; cursor:pointer; font-size:14px; line-height:1.5; }
  .tb-grp-add:hover { background:#e0e7ff; }
  .tb-grp-body { display:none; padding:4px; }
  .tb-grp.open .tb-grp-body { display:block; }
  .tb-grp-empty { color:#94a3b8; font-size:12px; padding:8px 10px; text-align:center; }
</style>
<script>
(function () {
  // 업로드 분류 + 박스 펼침 상태 (교재/기출문제)
  window.__tbSub = "교재";
  window.__tbOpen = { "교재": false, "기출문제": false };
  var SUBS = ["교재", "기출문제"];
  var ICON = { "교재": "📘", "기출문제": "📝" };

  // 업로드 시 scope(공용 체크) + subcategory(활성 분류) 부착
  var _f = window.fetch;
  window.fetch = function (url, opts) {
    try {
      if (typeof url === "string" && url.indexOf("/api/textbook/upload") !== -1 &&
          opts && opts.body instanceof FormData) {
        var cb = document.getElementById("tb-shared-scope");
        opts.body.append("scope", (cb && cb.checked) ? "shared" : "personal");
        opts.body.append("subcategory", (window.__tbSub === "기출문제") ? "기출문제" : "교재");
      }
    } catch (e) {}
    return _f.apply(this, arguments);
  };

  window.__tbToggle = function (head, sub) {
    var grp = head.parentNode;
    var open = !grp.classList.contains("open");
    grp.classList.toggle("open", open);
    window.__tbOpen[sub] = open;
    if (open) window.__tbSub = sub;   // 펼친 박스가 업로드 대상
  };
  window.__tbAdd = function (sub) {
    window.__tbSub = sub;
    window.__tbOpen[sub] = true;      // 업로드 후 해당 박스 펼쳐 보이도록
    var fi = document.getElementById("fileInput");
    if (fi) fi.click();
  };

  // '내 PDF' 목록 로더를 분류 박스(아코디언)로 교체
  window.loadPdfList = async function () {
    var host = document.getElementById("pdfList");
    if (!host) return;
    var items = [];
    try { var d = await api("/api/textbook/list"); items = (d && d.items) || []; }
    catch (e) { host.innerHTML = '<div class="tb-grp-empty">목록 로드 실패</div>'; return; }
    var esc = (typeof escapeHtml === "function") ? escapeHtml : function (s) { return s; };
    var html = "";
    SUBS.forEach(function (sub) {
      var group = items.filter(function (it) { return (it.subcategory || "교재") === sub; });
      var open = window.__tbOpen[sub] ? " open" : "";
      var body = group.length
        ? group.map(function (it) {
            return '<div class="pdf-item" data-id="' + it.pdf_id + '" onclick="selectPdf(\\'' + it.pdf_id + '\\')">' +
                     '<div class="name">' + esc(it.title) + '</div>' +
                     '<div class="meta">' + it.pages + '페이지 · ' + Math.round(it.size / 1024) + 'KB</div>' +
                   '</div>';
          }).join("")
        : '<div class="tb-grp-empty">아직 없습니다. ＋ 로 추가하세요.</div>';
      html +=
        '<div class="tb-grp' + open + '" data-sub="' + sub + '">' +
          '<div class="tb-grp-head" onclick="__tbToggle(this,\\'' + sub + '\\')">' +
            '<span class="tb-grp-caret">▸</span> ' + ICON[sub] + ' ' + sub +
            ' <span class="tb-grp-cnt">(' + group.length + ')</span>' +
            '<button class="tb-grp-add" title="' + sub + ' 추가" ' +
              'onclick="event.stopPropagation(); __tbAdd(\\'' + sub + '\\')">＋</button>' +
          '</div>' +
          '<div class="tb-grp-body">' + body + '</div>' +
        '</div>';
    });
    host.innerHTML = html;
  };

  document.addEventListener("DOMContentLoaded", function () {
    // 공용 업로드 토글을 목록 위에 한 줄 삽입
    var host = document.getElementById("pdfList");
    if (host && !document.getElementById("tb-shared-scope")) {
      var line = document.createElement("div");
      line.className = "tb-scope-line";
      line.innerHTML = '<label><input type="checkbox" id="tb-shared-scope"/> 📢 공용 교재로 업로드</label>';
      host.parentNode.insertBefore(line, host);
    }
    if (typeof loadPdfList === "function") loadPdfList();
  });
})();
</script>

<style>
  /* 텍스트 보기 + 답안지 도구 (버튼은 #viewerToolbar 에 마운트) */
  .tb-modal { position:fixed; inset:0; background:rgba(0,0,0,.4); z-index:100; display:none;
      align-items:center; justify-content:center; }
  .tb-modal-box { background:#fff; border-radius:12px; width:680px; max-width:92vw; max-height:82vh;
      display:flex; flex-direction:column; overflow:hidden; }
  .tb-modal-head { display:flex; justify-content:space-between; align-items:center; padding:10px 14px;
      border-bottom:1px solid #e5e7eb; font-weight:700; color:#334155; }
  .tb-modal-head button { border:1px solid #cbd5e1; background:#f8fafc; border-radius:7px; padding:3px 10px;
      cursor:pointer; font-size:12px; margin-left:6px; }
  .tb-modal-body { padding:12px 14px; overflow:auto; white-space:pre-wrap; font-size:13px; color:#1f2937; line-height:1.55; }
  #tb-sheet { position:fixed; top:88px; right:432px; width:300px; bottom:14px; z-index:60;
      background:rgba(255,255,255,.96); border:1px solid #e5e7eb; border-radius:12px;
      box-shadow:0 4px 18px rgba(0,0,0,.14); display:none; flex-direction:column; }
  #tb-sheet .hd { padding:9px 12px; border-bottom:1px solid #e5e7eb; font-weight:700; color:#334155;
      display:flex; justify-content:space-between; align-items:center; }
  #tb-sheet .hd button { border:none; background:transparent; cursor:pointer; color:#94a3b8; font-size:16px; }
  #tb-sheet .keyrow { padding:8px 12px; border-bottom:1px solid #f0f2f5; }
  #tb-sheet .keyrow label { font-size:11.5px; color:#64748b; }
  #tb-sheet textarea { width:100%; height:44px; border:1px solid #cbd5e1; border-radius:8px;
      font-size:12px; padding:5px; resize:vertical; margin-top:3px; }
  #tb-sheet .grid { flex:1; overflow:auto; padding:6px 8px; }
  #tb-sheet .ft { padding:8px 12px; border-top:1px solid #e5e7eb; display:flex; gap:10px; align-items:center; }
  .tb-grade-btn { background:#667eea; color:#fff; border:none; border-radius:8px; padding:6px 14px; cursor:pointer; }
  #tb-score { font-weight:700; color:#334155; font-size:13px; }
  .tb-omr-row { display:flex; align-items:center; gap:4px; padding:4px 5px; border-radius:8px; }
  .tb-omr-row.ok { background:#e7f0ea; } .tb-omr-row.no { background:#f7e7e7; }
  .tb-omr-q { width:26px; text-align:right; font-size:12.5px; font-weight:600; color:#64748b; }
  .tb-bub { width:30px; height:30px; border-radius:50%; border:1.5px solid #cbd5e1; background:#fff;
      cursor:pointer; font-size:13px; color:#94a3b8; padding:0; transition:all .12s; }
  .tb-bub:hover { border-color:#a5b4fc; color:#4f46e5; }
  .tb-bub.sel { background:#4f46e5; color:#fff; border-color:#4f46e5; font-weight:800;
      transform:scale(1.1); box-shadow:0 2px 7px rgba(79,70,229,.45); }
  .tb-bub.key { outline:2px solid #16a34a; outline-offset:1px; }
  .tb-omr-mark { width:18px; font-weight:800; text-align:center; }
</style>
<script>
(function () {
  var CIRC = { 1: "①", 2: "②", 3: "③", 4: "④", 5: "⑤" };
  // 페이지는 currentPdfId 를 let 으로 선언 → window 에 안 붙음. 공유 전역 렉시컬 바인딩을 직접 읽는다.
  function curPdf() {
    try { if (typeof currentPdfId !== "undefined" && currentPdfId) return currentPdfId; } catch (e) {}
    return window.currentPdfId || null;
  }
  function loadOMR(id) { try { return JSON.parse(localStorage.getItem("tb_omr_" + id)) || {}; } catch (e) { return {}; } }
  function saveOMR(id, o) { try { localStorage.setItem("tb_omr_" + id, JSON.stringify(o)); } catch (e) {} }
  function detectCount(text) {
    var m = (text || "").match(/(?:^|\\n)\\s*(\\d{1,2})\\.\\s/g) || [];
    var mx = 0;
    m.forEach(function (s) { var num = parseInt((s.match(/(\\d{1,2})/) || [])[1], 10); if (num > mx) mx = num; });
    return Math.max(1, Math.min(mx || 50, 60));
  }

  // ── 텍스트 보기/다운로드 ──
  function ensureTextModal() {
    var m = document.getElementById("tb-text-modal");
    if (m) return m;
    m = document.createElement("div"); m.id = "tb-text-modal"; m.className = "tb-modal";
    m.innerHTML =
      '<div class="tb-modal-box">' +
        '<div class="tb-modal-head"><span id="tb-text-title">추출 텍스트</span>' +
          '<span><button id="tb-text-dl">⬇ 다운로드</button><button id="tb-text-close">닫기</button></span></div>' +
        '<div class="tb-modal-body" id="tb-text-body"></div></div>';
    document.body.appendChild(m);
    m.addEventListener("click", function (e) { if (e.target === m) m.style.display = "none"; });
    m.querySelector("#tb-text-close").onclick = function () { m.style.display = "none"; };
    m.querySelector("#tb-text-dl").onclick = function () {
      var blob = new Blob([m.__text || ""], { type: "text/plain;charset=utf-8" });
      var a = document.createElement("a");
      a.href = URL.createObjectURL(blob); a.download = (m.__title || "textbook") + ".txt";
      a.click(); URL.revokeObjectURL(a.href);
    };
    return m;
  }
  async function tbShowText() {
    var id = curPdf(); if (!id) { alert("먼저 교재를 선택하세요."); return; }
    var d; try { d = await api("/api/textbook/" + id + "/text"); } catch (e) { alert(e.message); return; }
    var m = ensureTextModal();
    m.__text = d.text || ""; m.__title = d.title || "textbook";
    m.querySelector("#tb-text-title").textContent = (d.title || "") + " — 추출 텍스트";
    m.querySelector("#tb-text-body").textContent = d.text || "(텍스트 없음)";
    m.style.display = "flex";
  }

  // ── 답안지(OMR) 오버레이 ──
  function ensureSheet() {
    var p = document.getElementById("tb-sheet");
    if (p) return p;
    p = document.createElement("div"); p.id = "tb-sheet";
    p.innerHTML =
      '<div class="hd"><span>📝 답안지</span><button id="tb-sheet-close">✕</button></div>' +
      '<div class="keyrow"><label>정답표 (DB에서 선택)</label>' +
        '<select id="tb-keysel"><option value="">— 정답표를 선택하세요 —</option></select></div>' +
      '<div class="grid" id="tb-grid"></div>' +
      '<div class="ft"><button class="tb-grade-btn" id="tb-grade">채점</button><span id="tb-score"></span></div>';
    document.body.appendChild(p);
    p.querySelector("#tb-sheet-close").onclick = function () { p.style.display = "none"; };
    p.querySelector("#tb-grid").addEventListener("click", function (e) {
      var b = e.target.closest(".tb-bub"); if (!b) return;
      var q = b.getAttribute("data-q"), c = b.getAttribute("data-c");
      var id = curPdf(); if (!id) return;
      var st = loadOMR(id); st.answers = st.answers || {}; st.answers[q] = c; saveOMR(id, st);
      b.parentNode.querySelectorAll(".tb-bub").forEach(function (x) { x.classList.remove("sel"); });
      b.classList.add("sel");
    });
    p.querySelector("#tb-keysel").addEventListener("change", function () {
      var id = curPdf(); if (!id) return;
      var st = loadOMR(id); st.keyCode = this.value; saveOMR(id, st);
      applyKey(id);
    });
    p.querySelector("#tb-grade").onclick = tbGrade;
    return p;
  }
  var curKey = null;   // 선택된 정답표 {exam_code,title,answers:{q:{a,p}},explanations?}
  function rebuildGrid(id, n) {
    var p = ensureSheet();
    var st = loadOMR(id); var ans = st.answers || {};
    var html = "";
    for (var q = 1; q <= n; q++) {
      var bubs = "";
      for (var c = 1; c <= 5; c++) {
        var sel = (String(ans[q]) === String(c)) ? " sel" : "";
        bubs += '<button class="tb-bub' + sel + '" data-q="' + q + '" data-c="' + c + '">' + CIRC[c] + '</button>';
      }
      html += '<div class="tb-omr-row" data-q="' + q + '"><span class="tb-omr-q">' + q + '</span>' + bubs +
              '<span class="tb-omr-mark"></span></div>';
    }
    p.querySelector("#tb-grid").innerHTML = html;
    p.__n = n;
  }
  async function loadExamKeys(id) {
    var sel = document.getElementById("tb-keysel"); if (!sel) return;
    var list = [];
    try { list = (await api("/api/textbook/exam-keys")).items || []; } catch (e) {}
    var st = loadOMR(id); var chosen = st.keyCode || "";
    sel.innerHTML = '<option value="">— 정답표를 선택하세요 —</option>' +
      list.map(function (k) { return '<option value="' + k.code + '">' + k.title + " (" + k.count + "문항)</option>"; }).join("");
    sel.value = chosen;
    if (chosen) { await applyKey(id); } else { curKey = null; }
  }
  async function applyKey(id) {
    var sel = document.getElementById("tb-keysel"); var code = sel ? sel.value : "";
    if (!code) { curKey = null; return; }
    try { curKey = await api("/api/textbook/exam-keys/" + encodeURIComponent(code)); }
    catch (e) { curKey = null; alert("정답표 로드 실패: " + e.message); return; }
    var qs = Object.keys(curKey.answers || {}).map(function (x) { return parseInt(x, 10); })
                   .filter(function (x) { return !isNaN(x); });
    if (qs.length) rebuildGrid(id, Math.max.apply(null, qs));
  }
  function buildSheet(id, n) {
    var p = ensureSheet();
    p.querySelector("#tb-score").textContent = "";
    rebuildGrid(id, n);
    p.style.display = "flex";
    loadExamKeys(id);
  }
  async function tbToggleSheet() {
    var id = curPdf(); if (!id) { alert("먼저 교재를 선택하세요."); return; }
    var p = document.getElementById("tb-sheet");
    if (p && p.style.display !== "none" && p.dataset.pdf === id) { p.style.display = "none"; return; }
    var n = 50;
    try { var d = await api("/api/textbook/" + id + "/text"); n = detectCount(d.text); } catch (e) {}
    buildSheet(id, n);
    document.getElementById("tb-sheet").dataset.pdf = id;
  }
  function tbGrade() {
    var id = curPdf(); if (!id) return;
    var p = document.getElementById("tb-sheet");
    if (!curKey || !curKey.answers) { alert("정답표(DB)를 먼저 선택하세요."); return; }
    var st = loadOMR(id); var ans = st.answers || {};
    var keyAns = curKey.answers;
    var correctN = 0, totalN = 0, earned = 0, possible = 0;
    Object.keys(keyAns).forEach(function (qs) {
      var q = parseInt(qs, 10); if (isNaN(q)) return;
      var k = keyAns[qs];
      var a = (k && typeof k === "object") ? k.a : k;          // 정답 번호
      var pt = (k && typeof k === "object" && k.p) ? Number(k.p) : 0;  // 배점
      totalN++; possible += pt;
      var row = p.querySelector('.tb-omr-row[data-q="' + q + '"]');
      if (row) {
        row.classList.remove("ok", "no");
        row.querySelectorAll(".tb-bub").forEach(function (x) { x.classList.remove("key"); });
        var kb = row.querySelector('.tb-bub[data-c="' + a + '"]'); if (kb) kb.classList.add("key");
        var mark = row.querySelector(".tb-omr-mark"); if (mark) mark.textContent = "";
      }
      var u = ans[q];
      if (u && String(u) === String(a)) {
        correctN++; earned += pt;
        if (row) { row.classList.add("ok"); var m = row.querySelector(".tb-omr-mark"); if (m) m.textContent = "○"; }
      } else if (row) {
        row.classList.add("no"); var m2 = row.querySelector(".tb-omr-mark"); if (m2) m2.textContent = "✕";
      }
    });
    var txt = "정답 " + correctN + "/" + totalN;
    if (possible > 0) txt += " · " + earned + "점 / " + possible;
    p.querySelector("#tb-score").textContent = txt;
  }

  // 버튼은 PDF 뷰어 툴바(#viewerToolbar)에 붙인다 — 교재 선택 시에만 노출되고 위치 충돌 없음.
  function mountTools() {
    var tb = document.getElementById("viewerToolbar");
    if (!tb || document.getElementById("tb-text-btn")) return;
    var t = document.createElement("button"); t.id = "tb-text-btn"; t.textContent = "📄 텍스트";
    t.style.marginLeft = "8px"; t.onclick = tbShowText;
    var s = document.createElement("button"); s.id = "tb-sheet-btn"; s.textContent = "📝 답안지";
    s.onclick = tbToggleSheet;
    tb.appendChild(t); tb.appendChild(s);
  }
  document.addEventListener("DOMContentLoaded", mountTools);
})();
</script>
"""


@router.get("/textbook-study", response_class=HTMLResponse)
def textbook_study_page() -> str:
    html = P._PDF_STUDY_HTML.replace("/api/pdf/", "/api/textbook/")
    html = html.replace("PDF 학습", "교재 학습")
    # 원본의 최상위 초기 목록 호출 제거 → 교재 학습은 inject 의 분류 박스 로더로만 초기화(플랫 렌더 경합 방지)
    html = html.replace("\nloadPdfList();\n</script>", "\n</script>")
    html = html.replace("</body>", _INJECT + "</body>")
    return inject_topbar(html)
