"""기출 모아풀기 카테고리 — 기출 PDF를 구조화 문제로 풀게 하는 **독립 영역**이다.
(과거 'PDF 기반 교재 학습'에서 전환: 업로드·OCR·RAG 파이프라인은 pdf_routes 를 그대로 재사용.)

설계 원칙:
- pdf_routes(=PDF 학습)는 수정하지 않는다. 무거운 RAG/저장/번역/OCR 파이프라인은
  pdf_routes 의 헬퍼를 **그대로 재사용**한다(재구현 금지).
- 저장 공간만 분리한다: pdf_routes 의 이메일 기반 경로 함수에 **네임스페이스 키**를 넘겨
  교재 파일을 `pdfs/tb_shared/`(공용)·`pdfs/tb_u_<계정 저장소 키>/`(개인) 아래에 둔다.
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

from starlette.concurrency import run_in_threadpool
from fastapi import APIRouter, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel

from ._layout_shared import inject_topbar
from . import accounts
from . import pdf_routes as P  # PDF 학습 파이프라인 재사용 (수정 금지)

logger = logging.getLogger(__name__)
router = APIRouter()

TB_SHARED = "tb_shared"                       # 공용 교재 네임스페이스
def _tb_personal(email: str) -> str:          # 개인 교재 네임스페이스
    # 계정의 저장소 키로(accounts) — 기존 계정은 옛 이름(tb_u_<이메일 치환>) 그대로다. 새 계정 키는 'tb_' 로
    # 시작할 수 없어서, 누군가의 PDF 학습 폴더가 다른 사람의 이 폴더와 겹치지 않는다(감사).
    return accounts.RESERVED_PREFIX + "u_" + accounts.storage_key(email)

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


# 정답표 비전 OCR 호출(페이지당) 타임아웃
ANSWER_KEY_TIMEOUT_S = 90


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
    request: Request,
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
    if scope == "shared":
        accounts.require_admin(request, email)   # 공용 교재는 모두에게 보인다 — 관리자만 올린다
    subcategory = subcategory if subcategory in SUBCATEGORIES else "교재"
    ns = TB_SHARED if scope == "shared" else _tb_personal(email)

    pdf_id = uuid.uuid4().hex
    paths = P._pdf_paths(ns, pdf_id)
    data = await file.read()
    if len(data) > P.MAX_PDF_BYTES:
        raise HTTPException(status_code=413, detail=f"20MB 이하 PDF만 허용됩니다. (현재 {len(data)//1024}KB)")
    # 파싱·레이아웃·임베딩은 스레드에서 — 이벤트 루프에서 돌리면 그동안 EDU 화면 전체가 멈췄다(감사).
    return await run_in_threadpool(_ingest_textbook, email, ns, pdf_id, paths, data,
                                   file.filename, title, scope, subcategory)


def _ingest_textbook(email: str, ns: str, pdf_id: str, paths: Dict[str, Any], data: bytes,
                     filename: str, title: str, scope: str, subcategory: str) -> Dict[str, Any]:
    """올린 교재를 저장하고 본문·좌표·검색 색인을 만든다(막는 일 — 스레드에서 부른다)."""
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
        "filename": filename,
        "title": title.strip() or filename.rsplit(".", 1)[0],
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
    logger.info(f"[교재][{email}] 업로드: {filename} scope={scope} sub={subcategory} ({page_count}p, chunks={meta['rag_chunks']})")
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


# --- 정답표 PDF 가져오기: 격자를 비전 모델로 직접 JSON 파싱 → 검수 후 저장 ---
ANSWER_KEY_VISION_PROMPT = (
    "이 이미지는 한국사 능력검정시험 '정답표(정답 일람표)'입니다. 표를 정확히 읽어 "
    "각 문항 번호의 정답과 배점을 JSON으로만 출력하세요.\n"
    "- 정답은 ①=1, ②=2, ③=3, ④=4, ⑤=5 로 숫자화하세요.\n"
    "- 배점이 표에 있으면 p에 정수로 넣고, 없으면 p는 생략하세요.\n"
    "- 표에 보이지 않는 문항은 넣지 마세요. 비어 있으면 추측하지 마세요.\n"
    "- 다른 설명·마크다운 없이 아래 형식의 JSON 객체 하나만 출력하세요.\n"
    '{"answers": {"1": {"a": 5, "p": 1}, "2": {"a": 2, "p": 3}}}'
)


def _slugify_code(name: str) -> str:
    s = re.sub(r"\s+", "-", (name or "").strip())
    s = re.sub(r"[^\w\-]", "", s)
    return s or "exam"


def _vision_parse_answer_key(pdf_path: Path, client, max_pages: int = 4) -> Tuple[Dict[str, Any], List[str]]:
    """정답표 PDF 각 페이지를 렌더링해 비전 모델로 격자를 JSON 파싱(여러 페이지 병합)."""
    import base64
    import fitz  # PyMuPDF

    answers: Dict[str, Any] = {}
    warnings: List[str] = []
    doc = fitz.open(str(pdf_path))
    try:
        n = min(doc.page_count, max_pages)
        for i in range(1, n + 1):
            pix = doc[i - 1].get_pixmap(matrix=fitz.Matrix(P.OCR_ZOOM, P.OCR_ZOOM))
            b64 = base64.b64encode(pix.tobytes("png")).decode("ascii")
            try:
                resp = client.chat.completions.create(
                    model=P.OCR_MODEL, temperature=0, timeout=ANSWER_KEY_TIMEOUT_S,
                    messages=[{"role": "user", "content": [
                        {"type": "text", "text": ANSWER_KEY_VISION_PROMPT},
                        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}", "detail": "high"}},
                    ]}],
                )
                txt = (resp.choices[0].message.content or "").strip()
                if txt.startswith("```"):
                    txt = re.sub(r"^```[a-zA-Z]*\n?|\n?```$", "", txt).strip()
                m = re.search(r"\{[\s\S]*\}", txt)
                page_ans = (json.loads(m.group(0)).get("answers") if m else None) or {}
            except Exception as e:  # noqa: BLE001 — 비전 호출/JSON 파싱 등 다양한 실패를 페이지 단위로 흡수
                warnings.append(f"{i}페이지 인식 실패: {e}")
                continue
            for k, v in page_ans.items():
                if not re.fullmatch(r"\d{1,3}", str(k)):
                    continue
                a = v.get("a") if isinstance(v, dict) else v
                try:
                    a = int(a)
                except (TypeError, ValueError):
                    continue
                if not (1 <= a <= 5):
                    continue
                entry: Dict[str, int] = {"a": a}
                p = v.get("p") if isinstance(v, dict) else None
                if p is not None:
                    try:
                        entry["p"] = int(p)
                    except (TypeError, ValueError):
                        pass
                answers[str(int(k))] = entry
    finally:
        doc.close()
    return answers, warnings


@router.post("/api/textbook/exam-keys/parse")
async def parse_exam_key(request: Request, file: UploadFile = File(...),
                         authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    """정답표 PDF 업로드 → 비전 파싱 → (저장 전) 검수용 결과 반환."""
    email = P._require_email(authorization)
    # 저장(관리자 전용)으로 이어지는 단계이고 비전 호출 비용이 든다 — 같이 관리자만.
    accounts.require_admin(request, email)
    if not file.filename or not file.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="정답표 PDF 파일을 올려주세요.")
    client = P._get_openai_client()
    if client is None:
        raise HTTPException(status_code=503, detail="정답표 파싱에는 OPENAI_API_KEY가 필요합니다.")
    data = await file.read()
    if len(data) > P.MAX_PDF_BYTES:
        raise HTTPException(status_code=413, detail=f"20MB 이하 PDF만 허용됩니다. (현재 {len(data)//1024}KB)")
    import tempfile
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
        tf.write(data)
        tmp = Path(tf.name)
    try:
        # 비전 호출(쪽마다 최대 90초·재시도)은 스레드에서 — 이벤트 루프를 막지 않게.
        answers, warnings = await run_in_threadpool(_vision_parse_answer_key, tmp, client)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
    if not answers:
        raise HTTPException(status_code=422, detail="정답표를 인식하지 못했습니다. 표가 선명한지 확인하세요.")
    points_sum = sum(int(v.get("p", 0) or 0) for v in answers.values())
    stem = file.filename.rsplit(".", 1)[0]
    return {"title": stem, "code_suggestion": _slugify_code(stem),
            "answers": answers, "count": len(answers), "points_sum": points_sum, "warnings": warnings}


class ExamKeySave(BaseModel):
    title: str = ""
    answers: Dict[str, Any]
    explanations: Optional[Dict[str, str]] = None


@router.post("/api/textbook/exam-keys/{code}")
def save_exam_key(code: str, body: ExamKeySave, request: Request,
                  authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    """검수된 정답표를 exam_keys/<code>.json 으로 저장(업서트)."""
    email = P._require_email(authorization)
    # 정답표는 모든 사용자의 채점 기준이다 — 가입한 누구나 덮어쓸 수 있었다(감사). 관리자만.
    accounts.require_admin(request, email)
    if code.startswith("_") or not re.fullmatch(r"[\w\-]+", code or ""):
        raise HTTPException(status_code=400, detail="코드는 영문/숫자/한글/하이픈만 가능하며 _로 시작할 수 없습니다.")
    clean: Dict[str, Any] = {}
    for k, v in (body.answers or {}).items():
        if not re.fullmatch(r"\d{1,3}", str(k)):
            continue
        a = v.get("a") if isinstance(v, dict) else v
        try:
            a = int(a)
        except (TypeError, ValueError):
            continue
        if not (1 <= a <= 5):
            continue
        entry: Dict[str, int] = {"a": a}
        p = v.get("p") if isinstance(v, dict) else None
        if p is not None and str(p) != "":
            try:
                entry["p"] = int(p)
            except (TypeError, ValueError):
                pass
        clean[str(int(k))] = entry
    if not clean:
        raise HTTPException(status_code=400, detail="저장할 정답이 없습니다.")
    out: Dict[str, Any] = {"exam_code": code, "title": body.title or code, "answers": clean}
    if body.explanations:
        out["explanations"] = {str(k): str(v) for k, v in body.explanations.items() if v}
    (EXAM_KEYS_DIR / f"{code}.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    points_sum = sum(v.get("p", 0) for v in clean.values())
    logger.info(f"정답표 저장: {code} ({len(clean)}문항, 배점합 {points_sum})")
    return {"ok": True, "code": code, "count": len(clean), "points_sum": points_sum}


# 세트 목록도 '/api/textbook/{pdf_id}'(1세그먼트) 보다 먼저 등록해야 가려지지 않음.
@router.get("/api/textbook/sets")
def list_sets(authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    """기출 세트 목록 = 업로드된 기출 PDF + 연결된 정답표(exam_code)."""
    email = P._require_email(authorization)
    raw = _list_dir(TB_SHARED, "shared", email) + _list_dir(_tb_personal(email), "personal", email)
    out: List[Dict[str, Any]] = [{
        "pdf_id": it["pdf_id"], "title": it.get("title", "(제목 없음)"),
        "pages": it.get("pages"), "scope": it["scope"],
        "can_delete": it.get("can_delete", False), "scanned": it.get("scanned", False),
        "exam_code": it.get("exam_code", "") or "",
    } for it in raw]
    return {"email": email, "items": out}


class ExamCodeLink(BaseModel):
    exam_code: str = ""


@router.post("/api/textbook/{pdf_id}/exam-code")
def link_exam_code(pdf_id: str, body: ExamCodeLink, request: Request,
                   authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    """세트(PDF)에 정답표(exam_code)를 연결/해제해 meta에 영속화."""
    email = P._require_email(authorization)
    ns, scope = _resolve_ns(email, pdf_id)
    if scope == "shared":
        # 공용 교재 meta 는 모두가 본다 — 아무나 바꿀 수 있었다(삭제엔 소유자 확인이 있는데 여기엔 없었다, 감사).
        accounts.require_admin(request, email)
    paths = P._pdf_paths(ns, pdf_id)
    meta = P._load_meta(paths["meta"])
    meta["exam_code"] = (body.exam_code or "").strip()
    P._save_meta(paths["meta"], meta)
    return {"pdf_id": pdf_id, "exam_code": meta["exam_code"]}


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
    user_ctx = P._user_context_snippet(email, "textbook_study")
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
def ocr_textbook(pdf_id: str, request: Request, authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    # OCR 은 읽기 전용 모드에서도 허용 (스캔 교재의 내용 기반 학습을 위해)
    email = P._require_email(authorization)
    ns, scope = _resolve_ns(email, pdf_id)
    if scope == "shared":
        accounts.require_admin(request, email)   # 공용 교재의 본문·색인·meta 를 다시 쓴다 — 관리자만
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
# 페이지 — 기출 풀이(자체 완결형). 좌:기출 세트 / 중앙:원본 PDF 뷰어 / 우:답안지·채점.
# 문제는 파싱하지 않는다. 원본 PDF를 그대로 보며 옆 답안지에 답을 표시하고 정답표로 채점.
# ---------------------------------------------------------------------------
_EXAM_PAGE_HTML = r"""<!DOCTYPE html>
<html lang="ko"><head>
<meta charset="utf-8"/>
<title>기출 풀이 · BDI Tutor</title>
<style>
/*__TOPBAR_CSS__*/
*{box-sizing:border-box;} body{margin:0;font-family:'Segoe UI','Malgun Gothic',sans-serif;background:#eef1f5;color:#1f2937;}
.ep-wrap{height:calc(100vh - 56px);display:flex;min-height:0;}
button{font-family:inherit;}
/* ── 좌: 기출 세트 ── */
.ep-left{width:288px;flex-shrink:0;border-right:1px solid #e3e8ef;background:#fff;display:flex;flex-direction:column;min-height:0;}
.ep-lhead{display:flex;align-items:center;gap:6px;padding:13px 14px;border-bottom:1px solid #eef1f5;flex-shrink:0;}
.ep-lhead b{font-size:15px;margin-right:auto;}
.ep-add{background:#eef1ff;border:1px solid #c7d2fe;color:#4f46e5;border-radius:9px;padding:6px 9px;cursor:pointer;font-size:12px;font-weight:700;white-space:nowrap;}
.ep-add:hover{background:#e0e7ff;}
.ep-setlist{flex:1;overflow-y:auto;padding:10px;min-height:0;}
.ep-empty{color:#94a3b8;font-size:12.5px;text-align:center;padding:24px 10px;line-height:1.6;}
.ep-set{border:1px solid #e3e8ef;border-radius:12px;padding:11px;margin-bottom:9px;background:#fff;cursor:pointer;}
.ep-set:hover{border-color:#c7d2fe;background:#fafbff;}
.ep-set.act{border-color:#4f46e5;box-shadow:0 0 0 2px #e0e7ff;background:#fafbff;}
.ep-set-title{font-weight:700;font-size:13px;line-height:1.35;display:flex;align-items:center;gap:6px;}
.ep-set-title .nm{flex:1;}
.ep-del{border:none;background:transparent;color:#cbd5e1;font-size:14px;cursor:pointer;padding:0 2px;}
.ep-del:hover{color:#ef4444;}
.ep-set-meta{color:#94a3b8;font-size:11.5px;margin-top:5px;}
.ep-set-key{font-size:11.5px;margin-top:4px;}
.ep-set-key.on{color:#15803d;} .ep-set-key.off{color:#b45309;}
/* ── 중앙: 원본 PDF ── */
.ep-center{flex:1;display:flex;flex-direction:column;min-width:0;background:#525659;border-right:1px solid #e3e8ef;}
.ep-chead{display:flex;align-items:center;gap:10px;padding:11px 18px;background:#fff;border-bottom:1px solid #eef1f5;flex-shrink:0;}
.ep-chead .ttl{font-weight:800;font-size:14px;}
.ep-pdfwrap{flex:1;min-height:0;position:relative;}
.ep-pdfwrap iframe{width:100%;height:100%;border:0;display:none;background:#525659;}
.ep-hero{position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;justify-content:center;color:#cbd5e1;text-align:center;gap:10px;}
.ep-hero .ic{font-size:46px;} .ep-hero .t{font-size:14px;line-height:1.7;}
/* ── 우: 답안지·채점 ── */
.ep-right{width:340px;flex-shrink:0;background:#fff;display:flex;flex-direction:column;min-height:0;}
.ep-rhead{padding:13px 16px;border-bottom:1px solid #eef1f5;font-weight:800;font-size:14px;flex-shrink:0;}
.ep-keysel-row{padding:11px 14px;border-bottom:1px solid #eef1f5;flex-shrink:0;}
.ep-keysel-row label{display:block;font-size:11.5px;color:#64748b;margin-bottom:5px;}
.ep-keysel-row select{width:100%;border:1px solid #cbd5e1;border-radius:8px;padding:7px 8px;font-size:13px;background:#fff;color:#334155;}
.ep-rbody{flex:1;overflow-y:auto;padding:8px 12px;min-height:0;}
.ep-omr-note{color:#94a3b8;font-size:12px;text-align:center;padding:22px 8px;line-height:1.6;}
.ep-omr-row{display:flex;align-items:center;gap:4px;padding:4px 4px;border-radius:8px;}
.ep-omr-row.ok{background:#e9f4ed;} .ep-omr-row.no{background:#fbeaea;}
.ep-omr-q{width:26px;text-align:right;font-size:12.5px;font-weight:700;color:#64748b;}
.ep-bub{width:30px;height:30px;border-radius:50%;border:1.5px solid #cbd5e1;background:#fff;cursor:pointer;font-size:13px;color:#94a3b8;padding:0;transition:all .12s;}
.ep-bub:hover{border-color:#a5b4fc;color:#4f46e5;}
.ep-bub.sel{background:#4f46e5;color:#fff;border-color:#4f46e5;font-weight:800;transform:scale(1.08);}
.ep-bub.key{outline:2px solid #16a34a;outline-offset:1px;}
.ep-omr-mark{width:16px;font-weight:800;text-align:center;font-size:13px;}
.ep-rfoot{padding:11px 14px;border-top:1px solid #eef1f5;flex-shrink:0;display:flex;align-items:center;gap:10px;}
.ep-grade{flex:1;background:#16a34a;color:#fff;border:none;border-radius:10px;padding:10px;cursor:pointer;font-weight:700;font-size:13.5px;}
.ep-grade:disabled{background:#bfe3c9;cursor:not-allowed;}
.ep-score{font-weight:800;color:#334155;font-size:13px;white-space:nowrap;}
/* ── 정답표 가져오기 모달 ── */
.ep-modal{position:fixed;inset:0;background:rgba(15,23,42,.45);z-index:150;display:none;align-items:center;justify-content:center;}
.ep-modal.show{display:flex;}
.ep-modal-box{background:#fff;border-radius:14px;width:560px;max-width:94vw;max-height:88vh;display:flex;flex-direction:column;overflow:hidden;box-shadow:0 12px 40px rgba(0,0,0,.25);}
.ep-modal-head{display:flex;align-items:center;justify-content:space-between;padding:14px 18px;border-bottom:1px solid #eef1f5;font-weight:800;font-size:15px;}
.ep-modal-head button{border:none;background:transparent;font-size:18px;cursor:pointer;color:#94a3b8;}
.ep-modal-body{padding:16px 18px;overflow-y:auto;}
.ep-modal-body p{color:#64748b;font-size:13px;line-height:1.6;margin:0 0 12px;}
.ep-modal-body input[type=file]{display:block;margin-bottom:12px;font-size:13px;}
.ep-modal-foot{padding:12px 18px;border-top:1px solid #eef1f5;display:flex;justify-content:flex-end;gap:8px;}
.ep-key-meta{display:flex;gap:10px;margin-bottom:10px;}
.ep-key-meta label{flex:1;font-size:12px;color:#64748b;display:flex;flex-direction:column;gap:4px;}
.ep-key-meta input{border:1px solid #cbd5e1;border-radius:8px;padding:7px 9px;font-size:13px;}
.ep-key-sum{font-size:12.5px;font-weight:700;margin-bottom:10px;padding:8px 11px;border-radius:9px;background:#f1f5f9;color:#334155;}
.ep-key-sum.warn{background:#fef3e2;color:#b45309;}
.ep-key-table{display:flex;flex-direction:column;gap:5px;max-height:38vh;overflow-y:auto;}
.ep-krow{display:flex;align-items:center;gap:8px;}
.ep-krow .qn{width:34px;text-align:right;font-weight:700;color:#64748b;font-size:13px;}
.ep-krow select,.ep-krow input{border:1px solid #cbd5e1;border-radius:7px;padding:5px 7px;font-size:13px;}
.ep-krow select{flex:1;} .ep-krow input{width:64px;}
.ep-krow .del{border:none;background:transparent;color:#cbd5e1;cursor:pointer;font-size:15px;}
.ep-krow .del:hover{color:#ef4444;}
.ep-key-addrow{margin-top:8px;border:1px dashed #cbd5e1;background:#f8fafc;border-radius:8px;padding:7px;width:100%;cursor:pointer;font-size:12.5px;color:#475569;}
/* 토스트 */
#ep-toast{position:fixed;bottom:24px;left:50%;transform:translateX(-50%);background:#1f2937;color:#fff;padding:10px 18px;border-radius:10px;font-size:13px;z-index:200;opacity:0;transition:opacity .2s;pointer-events:none;}
#ep-toast.show{opacity:.95;}
</style></head>
<body>
<!--__TOPBAR_HTML__-->
<div class="ep-wrap">
  <!-- 좌 -->
  <aside class="ep-left">
    <div class="ep-lhead"><b>기출 세트</b>
      <button class="ep-add" id="ep-keybtn" title="정답표 PDF 가져오기">🔑 정답표</button>
      <button class="ep-add" id="ep-addbtn">＋ 세트</button></div>
    <input type="file" id="ep-file" accept="application/pdf" style="display:none"/>
    <div class="ep-setlist" id="ep-setlist"><div class="ep-empty">불러오는 중…</div></div>
  </aside>
  <!-- 중앙 -->
  <main class="ep-center">
    <div class="ep-chead"><span class="ttl" id="ep-stitle">기출 풀이</span></div>
    <div class="ep-pdfwrap">
      <iframe id="ep-pdf" title="원본 기출 PDF"></iframe>
      <div class="ep-hero" id="ep-hero"><div class="ic">📄</div><div class="t">왼쪽에서 기출 세트를 선택하면<br/>원본 PDF가 여기에 표시됩니다.</div></div>
    </div>
  </main>
  <!-- 우 -->
  <aside class="ep-right">
    <div class="ep-rhead">답안지 · 채점</div>
    <div class="ep-keysel-row">
      <label>정답표 연결</label>
      <select id="ep-keysel" disabled><option value="">— 세트를 먼저 선택하세요 —</option></select>
    </div>
    <div class="ep-rbody"><div class="ep-omr-note" id="ep-omr-note">세트를 선택하고 정답표를 연결하면<br/>답안지가 생성됩니다.</div><div id="ep-omr"></div></div>
    <div class="ep-rfoot"><button class="ep-grade" id="ep-gradebtn" disabled>채점하기</button><span class="ep-score" id="ep-score"></span></div>
  </aside>
</div>
<div class="ep-modal" id="ep-keymodal">
  <div class="ep-modal-box">
    <div class="ep-modal-head"><span>🔑 정답표 가져오기</span><button id="ep-key-x">✕</button></div>
    <div class="ep-modal-body">
      <div id="ep-key-s1">
        <p>정답표 PDF(격자)를 올리면 AI가 표를 읽어 정답·배점을 채웁니다. 결과를 검수한 뒤 저장하세요.<br/>※ 격자 인식은 칸 밀림이 날 수 있으니 <b>배점 합계</b>를 꼭 확인하세요.</p>
        <input type="file" id="ep-keyfile" accept="application/pdf"/>
        <button class="ep-grade" style="background:#4f46e5" id="ep-key-read">PDF에서 정답표 읽기</button>
      </div>
      <div id="ep-key-s2" style="display:none">
        <div class="ep-key-meta">
          <label>코드(파일명)<input id="ep-key-code" placeholder="예: 78-simhwa"/></label>
          <label>제목<input id="ep-key-title" placeholder="예: 제78회 심화"/></label>
        </div>
        <div class="ep-key-sum" id="ep-key-sum"></div>
        <div class="ep-key-table" id="ep-key-table"></div>
        <button class="ep-key-addrow" id="ep-key-addrow">＋ 문항 추가</button>
      </div>
    </div>
    <div class="ep-modal-foot" id="ep-key-foot" style="display:none">
      <button class="ep-grade" style="width:auto;background:#16a34a" id="ep-key-save">정답표 저장</button>
    </div>
  </div>
</div>
<div id="ep-toast"></div>
/*__TOPBAR_SCRIPT__*/
<script>
(function(){
  var TOKEN = localStorage.getItem('bdi_access_token') || '';
  if(!TOKEN){ location.href='/chat'; return; }
  var CIRC=['','①','②','③','④','⑤'];
  var SETS=[], EKEYS=[], curSet=null, curKey=null, graded=false;

  function esc(s){ return (s==null?'':String(s)).replace(/[&<>"]/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c];}); }
  function api(url, opts){ opts=opts||{}; opts.headers=Object.assign({'Authorization':'Bearer '+TOKEN}, opts.headers||{});
    return fetch(url,opts).then(function(r){
      if(r.status===401){ location.href='/chat'; throw new Error('인증 필요'); }
      if(!r.ok) return r.json().then(function(e){ throw new Error(e.detail||('오류 '+r.status)); }, function(){ throw new Error('오류 '+r.status); });
      return r.json();
    }); }
  var _tt; function toast(m){ var t=document.getElementById('ep-toast'); t.textContent=m; t.classList.add('show'); clearTimeout(_tt); _tt=setTimeout(function(){t.classList.remove('show');},2800); }

  function omrKey(pid){ return 'ek_omr_'+pid; }
  function loadOMR(pid){ try{ return JSON.parse(localStorage.getItem(omrKey(pid))||'{}'); }catch(e){ return {}; } }
  function saveOMR(pid,o){ try{ localStorage.setItem(omrKey(pid), JSON.stringify(o)); }catch(e){} }

  // ── 세트 목록 ──
  async function loadSets(){
    var host=document.getElementById('ep-setlist');
    try{ SETS=(await api('/api/textbook/sets')).items||[]; }
    catch(e){ host.innerHTML='<div class="ep-empty">목록 로드 실패: '+esc(e.message)+'</div>'; return; }
    try{ EKEYS=(await api('/api/textbook/exam-keys')).items||[]; }catch(e){ EKEYS=[]; }
    renderSets(); fillKeySelect();
  }
  function renderSets(){
    var host=document.getElementById('ep-setlist');
    if(!SETS.length){ host.innerHTML='<div class="ep-empty">아직 기출 세트가 없습니다.<br/>＋ 세트로 기출 PDF를 올리세요.</div>'; return; }
    host.innerHTML = SETS.map(function(s){
      var act = (curSet===s.pdf_id) ? ' act' : '';
      var del = s.can_delete ? '<button class="ep-del" data-act="del" data-pid="'+esc(s.pdf_id)+'" title="삭제">🗑</button>' : '';
      var k = s.exam_code ? '<div class="ep-set-key on">정답표: '+esc(s.exam_code)+'</div>' : '<div class="ep-set-key off">정답표 미연결</div>';
      return '<div class="ep-set'+act+'" data-act="open" data-pid="'+esc(s.pdf_id)+'">'+
        '<div class="ep-set-title"><span class="nm">'+esc(s.title)+'</span>'+del+'</div>'+
        '<div class="ep-set-meta">'+(s.pages||'?')+'페이지'+(s.scanned?' · 스캔':'')+'</div>'+k+'</div>';
    }).join('');
  }
  document.getElementById('ep-setlist').addEventListener('click', function(e){
    var btn=e.target.closest('[data-act]'); if(!btn) return;
    var pid=btn.getAttribute('data-pid');
    if(btn.getAttribute('data-act')==='del'){ e.stopPropagation(); delSet(pid); }
    else selectSet(pid);
  });

  function fillKeySelect(){
    var sel=document.getElementById('ep-keysel');
    var chosen = curSet ? (SETS.filter(function(s){return s.pdf_id===curSet;})[0]||{}).exam_code||'' : '';
    sel.innerHTML='<option value="">— 정답표 미연결 —</option>'+EKEYS.map(function(k){
      return '<option value="'+esc(k.code)+'"'+(k.code===chosen?' selected':'')+'>'+esc(k.title)+' ('+k.count+'문항)</option>'; }).join('');
    sel.disabled = !curSet;
  }

  // ── 세트 선택 → PDF + 답안지 ──
  function selectSet(pid){
    curSet=pid; graded=false;
    var s=SETS.filter(function(x){return x.pdf_id===pid;})[0]||{};
    document.getElementById('ep-stitle').textContent=s.title||'기출 풀이';
    var f=document.getElementById('ep-pdf');
    f.src='/api/textbook/'+encodeURIComponent(pid)+'/file?token='+encodeURIComponent(TOKEN);
    f.style.display='block'; document.getElementById('ep-hero').style.display='none';
    document.getElementById('ep-score').textContent='';
    renderSets(); fillKeySelect(); applyKey();
  }
  async function delSet(pid){
    if(!confirm('이 기출 세트를 삭제할까요?')) return;
    try{ await api('/api/textbook/'+pid,{method:'DELETE'}); toast('삭제되었습니다.');
      if(curSet===pid){ curSet=null; curKey=null;
        document.getElementById('ep-pdf').style.display='none'; document.getElementById('ep-pdf').src='';
        document.getElementById('ep-hero').style.display='flex'; document.getElementById('ep-stitle').textContent='기출 풀이';
        document.getElementById('ep-omr').innerHTML=''; document.getElementById('ep-omr-note').style.display='block';
        document.getElementById('ep-gradebtn').disabled=true; document.getElementById('ep-score').textContent='';
      }
      await loadSets(); }
    catch(e){ toast('삭제 실패: '+e.message); }
  }

  // ── 정답표 연결 ──
  document.getElementById('ep-keysel').addEventListener('change', async function(){
    if(!curSet) return;
    var code=this.value;
    try{ await api('/api/textbook/'+curSet+'/exam-code',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({exam_code:code})}); }
    catch(e){ toast('연결 저장 실패: '+e.message); }
    var s=SETS.filter(function(x){return x.pdf_id===curSet;})[0]; if(s) s.exam_code=code;
    renderSets(); applyKey();
  });
  async function applyKey(){
    graded=false; document.getElementById('ep-score').textContent='';
    var sel=document.getElementById('ep-keysel'); var code=sel?sel.value:'';
    var note=document.getElementById('ep-omr-note'), omr=document.getElementById('ep-omr');
    if(!code){ curKey=null; omr.innerHTML=''; note.style.display='block'; note.innerHTML='이 세트에 정답표를 연결하면<br/>답안지가 생성됩니다.'; document.getElementById('ep-gradebtn').disabled=true; return; }
    try{ curKey=await api('/api/textbook/exam-keys/'+encodeURIComponent(code)); }
    catch(e){ curKey=null; toast('정답표 로드 실패: '+e.message); return; }
    note.style.display='none'; buildGrid(); document.getElementById('ep-gradebtn').disabled=false;
  }
  function buildGrid(){
    var omr=document.getElementById('ep-omr');
    var qs=Object.keys((curKey&&curKey.answers)||{}).map(function(x){return parseInt(x,10);}).filter(function(x){return !isNaN(x);}).sort(function(a,b){return a-b;});
    if(!qs.length){ omr.innerHTML='<div class="ep-omr-note">정답표에 문항이 없습니다.</div>'; return; }
    var saved=loadOMR(curSet);
    omr.innerHTML=qs.map(function(q){
      var bubs=''; for(var c=1;c<=5;c++){ var sel=(String(saved[q])===String(c))?' sel':''; bubs+='<button class="ep-bub'+sel+'" data-q="'+q+'" data-c="'+c+'">'+CIRC[c]+'</button>'; }
      return '<div class="ep-omr-row" data-q="'+q+'"><span class="ep-omr-q">'+q+'</span>'+bubs+'<span class="ep-omr-mark"></span></div>';
    }).join('');
  }
  document.getElementById('ep-omr').addEventListener('click', function(e){
    var b=e.target.closest('.ep-bub'); if(!b||!curSet) return;
    var q=b.getAttribute('data-q'), c=b.getAttribute('data-c');
    var st=loadOMR(curSet); st[q]=parseInt(c,10); saveOMR(curSet,st);
    Array.prototype.forEach.call(b.parentNode.querySelectorAll('.ep-bub'), function(x){ x.classList.remove('sel'); });
    b.classList.add('sel');
  });

  // ── 채점 ──
  document.getElementById('ep-gradebtn').onclick=function(){
    if(!curKey||!curKey.answers){ toast('정답표를 먼저 연결하세요.'); return; }
    var st=loadOMR(curSet); var ans=curKey.answers;
    var correct=0,total=0,earned=0,possible=0;
    Object.keys(ans).forEach(function(qs){
      var q=parseInt(qs,10); if(isNaN(q)) return;
      var k=ans[qs]; var a=(k&&typeof k==='object')?k.a:k; var p=(k&&typeof k==='object'&&k.p)?Number(k.p):0;
      total++; possible+=p;
      var row=document.querySelector('.ep-omr-row[data-q="'+q+'"]');
      if(row){ row.classList.remove('ok','no');
        Array.prototype.forEach.call(row.querySelectorAll('.ep-bub'), function(x){ x.classList.remove('key'); });
        var kb=row.querySelector('.ep-bub[data-c="'+a+'"]'); if(kb) kb.classList.add('key');
        var mk=row.querySelector('.ep-omr-mark'); if(mk) mk.textContent='';
      }
      var u=st[q];
      if(u && String(u)===String(a)){ correct++; earned+=p; if(row){ row.classList.add('ok'); var m=row.querySelector('.ep-omr-mark'); if(m) m.textContent='○'; } }
      else if(row){ row.classList.add('no'); var m2=row.querySelector('.ep-omr-mark'); if(m2) m2.textContent='✕'; }
    });
    graded=true;
    var txt='정답 '+correct+'/'+total; if(possible>0) txt+=' · '+earned+'점';
    document.getElementById('ep-score').textContent=txt;
    toast('채점 완료: '+correct+'/'+total);
  };

  // ── 업로드(기출 PDF) ──
  document.getElementById('ep-addbtn').onclick=function(){ document.getElementById('ep-file').click(); };
  document.getElementById('ep-file').addEventListener('change', async function(){
    var f=this.files[0]; if(!f) return;
    if(!/\.pdf$/i.test(f.name)){ toast('PDF 파일만 업로드할 수 있어요.'); this.value=''; return; }
    var fd=new FormData(); fd.append('file',f); fd.append('title',''); fd.append('scope','personal'); fd.append('subcategory','기출문제');
    toast('업로드 중…');
    try{ var r=await fetch('/api/textbook/upload',{method:'POST',headers:{'Authorization':'Bearer '+TOKEN},body:fd});
      if(!r.ok){ var e=await r.json().catch(function(){return {};}); throw new Error(e.detail||('오류 '+r.status)); }
      toast('업로드 완료 — 세트를 선택해 정답표를 연결하세요.'); await loadSets(); }
    catch(e){ toast('업로드 실패: '+e.message); }
    this.value='';
  });

  // ── 정답표 가져오기(PDF) ──
  var KCODE=['','①','②','③','④','⑤'];
  function kmodal(show){ document.getElementById('ep-keymodal').classList.toggle('show', show); }
  document.getElementById('ep-keybtn').onclick=function(){
    document.getElementById('ep-key-s1').style.display='block';
    document.getElementById('ep-key-s2').style.display='none';
    document.getElementById('ep-key-foot').style.display='none';
    document.getElementById('ep-keyfile').value=''; document.getElementById('ep-key-table').innerHTML='';
    kmodal(true);
  };
  document.getElementById('ep-key-x').onclick=function(){ kmodal(false); };
  document.getElementById('ep-keymodal').addEventListener('click', function(e){ if(e.target===this) kmodal(false); });
  document.getElementById('ep-key-read').onclick=async function(){
    var f=document.getElementById('ep-keyfile').files[0];
    if(!f){ toast('정답표 PDF를 선택하세요.'); return; }
    var fd=new FormData(); fd.append('file',f);
    toast('정답표 읽는 중… 잠시만요');
    try{
      var r=await fetch('/api/textbook/exam-keys/parse',{method:'POST',headers:{'Authorization':'Bearer '+TOKEN},body:fd});
      if(!r.ok){ var e=await r.json().catch(function(){return {};}); throw new Error(e.detail||('오류 '+r.status)); }
      var d=await r.json();
      document.getElementById('ep-key-code').value=d.code_suggestion||'';
      document.getElementById('ep-key-title').value=d.title||'';
      renderKeyTable(d.answers||{});
      document.getElementById('ep-key-s1').style.display='none';
      document.getElementById('ep-key-s2').style.display='block';
      document.getElementById('ep-key-foot').style.display='flex';
      if((d.warnings||[]).length) toast('일부 페이지 인식 경고 — 표를 확인하세요.');
    }catch(e){ toast('정답표 읽기 실패: '+e.message); }
  };
  function keyRow(q,a,p){
    var opts=''; for(var i=1;i<=5;i++){ opts+='<option value="'+i+'"'+(String(a)===String(i)?' selected':'')+'>'+KCODE[i]+'</option>'; }
    return '<div class="ep-krow" data-q="'+q+'"><span class="qn">'+q+'</span>'+
           '<select class="kq-a">'+opts+'</select>'+
           '<input class="kq-p" type="number" min="0" placeholder="배점" value="'+(p==null?'':p)+'"/>'+
           '<button class="del" title="삭제">🗑</button></div>';
  }
  function renderKeyTable(answers){
    var qs=Object.keys(answers).map(function(x){return parseInt(x,10);}).filter(function(x){return !isNaN(x);}).sort(function(a,b){return a-b;});
    document.getElementById('ep-key-table').innerHTML=qs.map(function(q){ var v=answers[String(q)]||{}; return keyRow(q, v.a, v.p); }).join('');
    recalcKeySum();
  }
  function recalcKeySum(){
    var rows=document.querySelectorAll('#ep-key-table .ep-krow'); var sum=0, n=0;
    Array.prototype.forEach.call(rows, function(r){ n++; var p=parseInt(r.querySelector('.kq-p').value,10); if(!isNaN(p)) sum+=p; });
    var el=document.getElementById('ep-key-sum');
    el.textContent='문항 '+n+'개 · 배점 합 '+sum+'점'+(sum===100?' ✓':(sum>0?' (100점 아님 — 확인)':''));
    el.classList.toggle('warn', sum>0 && sum!==100);
  }
  document.getElementById('ep-key-table').addEventListener('input', recalcKeySum);
  document.getElementById('ep-key-table').addEventListener('click', function(e){ var d=e.target.closest('.del'); if(d){ d.closest('.ep-krow').remove(); recalcKeySum(); } });
  document.getElementById('ep-key-addrow').onclick=function(){
    var max=0; Array.prototype.forEach.call(document.querySelectorAll('#ep-key-table .ep-krow'), function(r){ var q=parseInt(r.getAttribute('data-q'),10); if(q>max) max=q; });
    document.getElementById('ep-key-table').insertAdjacentHTML('beforeend', keyRow(max+1,1,''));
    recalcKeySum();
  };
  document.getElementById('ep-key-save').onclick=async function(){
    var code=document.getElementById('ep-key-code').value.trim();
    if(!code){ toast('코드(파일명)를 입력하세요.'); return; }
    var answers={};
    Array.prototype.forEach.call(document.querySelectorAll('#ep-key-table .ep-krow'), function(r){
      var q=r.getAttribute('data-q'); var o={a:parseInt(r.querySelector('.kq-a').value,10)};
      var p=r.querySelector('.kq-p').value; if(p!=='') o.p=parseInt(p,10); answers[q]=o;
    });
    try{
      var d=await api('/api/textbook/exam-keys/'+encodeURIComponent(code),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({title:document.getElementById('ep-key-title').value.trim(),answers:answers})});
      toast('정답표 저장 완료: '+d.code+' ('+d.count+'문항, '+d.points_sum+'점)');
      kmodal(false); await loadSets();
    }catch(e){ toast('저장 실패: '+e.message); }
  };

  loadSets();
})();
</script>
</body></html>"""


@router.get("/textbook-study", response_class=HTMLResponse)
def textbook_study_page() -> str:
    return inject_topbar(_EXAM_PAGE_HTML)
