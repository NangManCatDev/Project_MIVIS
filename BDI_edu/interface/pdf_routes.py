"""
PDF 업로드 기반 학습 라우트.

업로드된 PDF를 추출·저장하고, 해당 문서를 중심으로 Q&A·퀴즈를 생성한다.
사용자 개인 데이터(conversations/bdi_state)와 NEO KB 컨텍스트도 함께 참조한다.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel

from config.settings import settings

logger = logging.getLogger(__name__)
router = APIRouter()

PDF_ROOT = settings.root_dir / "pdfs"
PDF_ROOT.mkdir(parents=True, exist_ok=True)
MAX_PDF_BYTES = 20 * 1024 * 1024  # 20 MB
MAX_PDF_CHARS = 60_000  # LLM 컨텍스트에 넣을 최대 문자 수

# --- RAG 파라미터 ---
CHUNK_SIZE = 800          # 문자 단위 청크 크기
CHUNK_OVERLAP = 150
EMBED_MODEL = "text-embedding-3-small"
RAG_TOP_K = 5
RAG_CONTEXT_CHAR_LIMIT = 6000
QUIZ_PROMPT_FILE = "pdf_quiz_prompt.txt"
QA_PROMPT_FILE = "pdf_qa_prompt.txt"


def _require_email(authorization: Optional[str]) -> str:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="로그인이 필요합니다.")
    token = authorization.split(" ", 1)[1]
    from interface.chat_ui import get_email_from_token  # type: ignore

    email = get_email_from_token(token)
    if not email:
        raise HTTPException(status_code=401, detail="유효하지 않은 토큰입니다.")
    return email


def _user_dir(email: str) -> Path:
    safe = email.replace("@", "_").replace(".", "_")
    d = PDF_ROOT / safe
    d.mkdir(parents=True, exist_ok=True)
    return d


def _pdf_paths(email: str, pdf_id: str) -> Dict[str, Path]:
    if not re.fullmatch(r"[a-f0-9\-]{8,}", pdf_id):
        raise HTTPException(status_code=400, detail="잘못된 PDF ID입니다.")
    base = _user_dir(email)
    return {
        "pdf": base / f"{pdf_id}.pdf",
        "txt": base / f"{pdf_id}.txt",
        "meta": base / f"{pdf_id}.meta.json",
    }


def _load_meta(path: Path) -> Dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_meta(path: Path, meta: Dict[str, Any]) -> None:
    path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")


def _extract_pdf_text(pdf_path: Path) -> tuple[str, int]:
    """pypdf로 텍스트 추출. (text, page_count) 반환."""
    try:
        from pypdf import PdfReader
    except ImportError as e:
        raise HTTPException(status_code=500, detail=f"pypdf 미설치: {e}") from e
    try:
        reader = PdfReader(str(pdf_path))
        pages = []
        for i, page in enumerate(reader.pages, start=1):
            try:
                pages.append(f"[페이지 {i}]\n{page.extract_text() or ''}")
            except Exception as e:
                logger.warning(f"페이지 {i} 추출 실패: {e}")
                pages.append(f"[페이지 {i}]\n(추출 실패)")
        return "\n\n".join(pages), len(reader.pages)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"PDF 파싱 실패: {e}") from e


def _truncate_for_context(text: str, limit: int = MAX_PDF_CHARS) -> str:
    if len(text) <= limit:
        return text
    head = text[: limit // 2]
    tail = text[-limit // 2 :]
    return head + "\n\n... (중략) ...\n\n" + tail


# ---------------------------------------------------------------------------
# RAG: 청크 분할, 임베딩, 벡터 저장/검색
# ---------------------------------------------------------------------------
def _split_pages(text: str) -> List[Tuple[int, str]]:
    """_extract_pdf_text 결과를 (page_no, content) 리스트로 분리."""
    out: List[Tuple[int, str]] = []
    parts = re.split(r"\n?\[페이지 (\d+)\]\n?", text)
    # parts = ['', '1', '...body1...', '2', '...body2...', ...]
    i = 1
    while i < len(parts):
        try:
            page_no = int(parts[i])
        except ValueError:
            page_no = 0
        body = parts[i + 1] if i + 1 < len(parts) else ""
        out.append((page_no, body.strip()))
        i += 2
    if not out:
        out.append((0, text))
    return out


def _chunk_text(text: str, size: int = CHUNK_SIZE, overlap: int = CHUNK_OVERLAP) -> List[str]:
    text = text.strip()
    if not text:
        return []
    if len(text) <= size:
        return [text]
    chunks: List[str] = []
    start = 0
    while start < len(text):
        end = min(start + size, len(text))
        chunks.append(text[start:end])
        if end >= len(text):
            break
        start = end - overlap
    return chunks


def _build_chunks(text: str) -> List[Dict[str, Any]]:
    """페이지 단위로 잘라서 청크화. [{id, page, text}] 반환."""
    chunks: List[Dict[str, Any]] = []
    cid = 0
    for page_no, body in _split_pages(text):
        for piece in _chunk_text(body):
            if not piece.strip():
                continue
            chunks.append({"id": cid, "page": page_no, "text": piece})
            cid += 1
    logger.debug(f"[RAG] _build_chunks: pages={len(_split_pages(text))}, chunks={len(chunks)}")
    return chunks


def _get_openai_client():
    try:
        from openai import OpenAI
        key = os.getenv("OPENAI_API_KEY")
        if not key:
            return None
        return OpenAI(api_key=key)
    except Exception as e:
        logger.warning(f"[RAG] OpenAI 클라이언트 생성 실패: {e}")
        return None


def _embed_texts(texts: List[str]) -> Optional[List[List[float]]]:
    """OpenAI 임베딩. 실패 시 None."""
    if not texts:
        return []
    client = _get_openai_client()
    if client is None:
        logger.warning("[RAG] OPENAI_API_KEY 없음 — 임베딩 생략, 키워드 폴백 사용")
        return None
    try:
        # 배치 한 번에 — 수백 청크까지는 안전
        resp = client.embeddings.create(model=EMBED_MODEL, input=texts)
        vecs = [d.embedding for d in resp.data]
        logger.debug(f"[RAG] _embed_texts: {len(texts)}개 → dim={len(vecs[0]) if vecs else 0}")
        return vecs
    except Exception as e:
        logger.error(f"[RAG] 임베딩 실패: {e}")
        return None


def _vec_path(email: str, pdf_id: str) -> Path:
    return _user_dir(email) / f"{pdf_id}.vec.json"


def _build_vector_store(email: str, pdf_id: str, text: str) -> Dict[str, Any]:
    chunks = _build_chunks(text)
    vectors = _embed_texts([c["text"] for c in chunks]) if chunks else []
    has_embeddings = vectors is not None
    store = {
        "pdf_id": pdf_id,
        "model": EMBED_MODEL if has_embeddings else "keyword",
        "has_embeddings": has_embeddings,
        "chunks": chunks,
        "vectors": vectors if has_embeddings else [],
        "built_at": datetime.now(timezone.utc).isoformat(),
    }
    _vec_path(email, pdf_id).write_text(
        json.dumps(store, ensure_ascii=False), encoding="utf-8"
    )
    logger.info(
        f"[RAG] 벡터스토어 빌드 완료: pdf_id={pdf_id}, chunks={len(chunks)}, "
        f"embeddings={'on' if has_embeddings else 'off(keyword fallback)'}"
    )
    return store


def _load_vector_store(email: str, pdf_id: str) -> Optional[Dict[str, Any]]:
    p = _vec_path(email, pdf_id)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:
        logger.warning(f"[RAG] 벡터스토어 로드 실패: {e}")
        return None


def _cosine(a: List[float], b: List[float]) -> float:
    s = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0 or nb == 0:
        return 0.0
    return s / (na * nb)


def _keyword_score(query: str, text: str) -> float:
    q_tokens = [t for t in re.split(r"\s+", query.strip()) if len(t) >= 2]
    if not q_tokens:
        return 0.0
    txt = text.lower()
    hits = sum(txt.count(t.lower()) for t in q_tokens)
    return hits / max(1, len(text) / 500)


def _rag_search(
    email: str, pdf_id: str, query: str, top_k: int = RAG_TOP_K
) -> List[Dict[str, Any]]:
    store = _load_vector_store(email, pdf_id)
    if not store or not store.get("chunks"):
        logger.warning(f"[RAG] 벡터스토어 없음: pdf_id={pdf_id}")
        return []
    chunks: List[Dict[str, Any]] = store["chunks"]
    scored: List[Tuple[float, Dict[str, Any]]] = []
    if store.get("has_embeddings"):
        qv = _embed_texts([query])
        if qv:
            qvec = qv[0]
            for ch, v in zip(chunks, store["vectors"]):
                scored.append((_cosine(qvec, v), ch))
        else:
            logger.warning("[RAG] 질의 임베딩 실패 → 키워드 폴백")
    if not scored:
        for ch in chunks:
            scored.append((_keyword_score(query, ch["text"]), ch))
    scored.sort(key=lambda x: x[0], reverse=True)
    top = [
        {"score": round(s, 4), **ch}
        for s, ch in scored[:top_k]
        if s > 0 or not store.get("has_embeddings")
    ]
    logger.debug(
        f"[RAG] search query={query[:60]!r} → top={len(top)} "
        f"pages={[t['page'] for t in top]} scores={[t['score'] for t in top]}"
    )
    return top


def _format_rag_context(hits: List[Dict[str, Any]], char_limit: int = RAG_CONTEXT_CHAR_LIMIT) -> str:
    if not hits:
        return ""
    buf: List[str] = []
    total = 0
    for h in hits:
        block = f"[p.{h['page']} · score={h['score']}]\n{h['text'].strip()}"
        if total + len(block) > char_limit:
            break
        buf.append(block)
        total += len(block)
    return "\n\n---\n\n".join(buf)


def _load_quiz_prompt_template() -> str:
    p = settings.system_prompt_dir / QUIZ_PROMPT_FILE
    if p.exists():
        try:
            return p.read_text(encoding="utf-8")
        except Exception as e:
            logger.warning(f"[RAG] 퀴즈 프롬프트 로드 실패, 기본 사용: {e}")
    return (
        "PDF 청크를 근거로 한국어 퀴즈 <<N>>개를 만들어주세요. 난이도: <<DIFFICULTY>>.\n"
        "제목: <<TITLE>>\n\n청크:\n<<CONTEXT>>\n\n"
        '반드시 JSON {"questions":[{"question":..., "choices":[...], '
        '"answer_index":0, "explanation":...}]} 로 응답하세요.'
    )


# ---------------------------------------------------------------------------
# 사용자 컨텍스트 수집 (개인 DB 기반)
# ---------------------------------------------------------------------------
def _student_db(email: str) -> Path:
    safe = email.replace("@", "_").replace(".", "_")
    return settings.students_db_dir / f"{safe}.db"


def _user_context_snippet(email: str) -> str:
    db = _student_db(email)
    if not db.exists():
        return ""
    try:
        conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            recent = conn.execute(
                "SELECT question, answer FROM conversations ORDER BY id DESC LIMIT 5"
            ).fetchall()
            units = conn.execute(
                "SELECT unit_name, mastery_level FROM unit_progress "
                "ORDER BY last_updated DESC LIMIT 5"
            ).fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return ""
    parts = []
    if units:
        parts.append(
            "[최근 단원 숙련도] "
            + ", ".join(f"{r['unit_name']}({r['mastery_level']})" for r in units)
        )
    if recent:
        parts.append("[최근 대화 5건]")
        for r in reversed(recent):
            q = (r["question"] or "").replace("\n", " ")[:120]
            a = (r["answer"] or "").replace("\n", " ")[:160]
            parts.append(f"- Q: {q}\n  A: {a}")
    return "\n".join(parts)


def _kb_context_snippet(query: str) -> str:
    """NEO RAG에서 관련 스니펫 일부 가져오기 (실패 시 빈 문자열)."""
    try:
        from interface.chat_ui import neo_rag  # type: ignore
        if neo_rag is None:
            return ""
        # best-effort: neo_rag.search가 있으면 사용
        if hasattr(neo_rag, "search"):
            hits = neo_rag.search(query, top_k=3)  # type: ignore
            if isinstance(hits, list) and hits:
                return "[KB 스니펫]\n" + "\n".join(str(h)[:400] for h in hits)
    except Exception as e:
        logger.debug(f"KB 스니펫 조회 생략: {e}")
    return ""


# ---------------------------------------------------------------------------
# 업로드 / 목록 / 삭제 / 파일 서빙
# ---------------------------------------------------------------------------
@router.post("/api/pdf/upload")
async def upload_pdf(
    file: UploadFile = File(...),
    title: str = Form(""),
    authorization: Optional[str] = Header(None),
) -> Dict[str, Any]:
    email = _require_email(authorization)
    if not file.filename or not file.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="PDF 파일만 업로드 가능합니다.")

    pdf_id = uuid.uuid4().hex
    paths = _pdf_paths(email, pdf_id)

    data = await file.read()
    if len(data) > MAX_PDF_BYTES:
        raise HTTPException(status_code=413, detail=f"20MB 이하 PDF만 허용됩니다. (현재 {len(data)//1024}KB)")
    paths["pdf"].write_bytes(data)

    # 텍스트 추출
    text, page_count = _extract_pdf_text(paths["pdf"])
    paths["txt"].write_text(text, encoding="utf-8")

    # RAG 벡터스토어 빌드 (임베딩 실패 시 키워드 폴백)
    store = _build_vector_store(email, pdf_id, text)

    meta = {
        "pdf_id": pdf_id,
        "filename": file.filename,
        "title": title.strip() or file.filename.rsplit(".", 1)[0],
        "pages": page_count,
        "size": len(data),
        "uploaded_at": datetime.now(timezone.utc).isoformat(),
        "char_count": len(text),
        "rag_chunks": len(store.get("chunks", [])),
        "rag_has_embeddings": store.get("has_embeddings", False),
    }
    _save_meta(paths["meta"], meta)
    logger.info(
        f"[{email}] PDF 업로드: {file.filename} ({len(data)//1024}KB, {page_count}p, "
        f"chunks={meta['rag_chunks']}, emb={meta['rag_has_embeddings']})"
    )
    return meta


@router.get("/api/pdf/list")
def list_pdfs(authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    email = _require_email(authorization)
    base = _user_dir(email)
    items: List[Dict[str, Any]] = []
    for meta_path in sorted(base.glob("*.meta.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        meta = _load_meta(meta_path)
        if meta:
            items.append(meta)
    return {"email": email, "items": items}


@router.delete("/api/pdf/{pdf_id}")
def delete_pdf(pdf_id: str, authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    email = _require_email(authorization)
    if settings.readonly_protect:
        raise HTTPException(status_code=403, detail="읽기 전용 모드입니다.")
    paths = _pdf_paths(email, pdf_id)
    for p in paths.values():
        if p.exists():
            p.unlink()
    return {"success": True, "pdf_id": pdf_id}


@router.get("/api/pdf/{pdf_id}/file")
def get_pdf_file(pdf_id: str, token: str = "", authorization: Optional[str] = Header(None)):
    # 뷰어용 — 쿼리 파라미터 토큰도 허용 (iframe용)
    auth_header = authorization or (f"Bearer {token}" if token else None)
    email = _require_email(auth_header)
    paths = _pdf_paths(email, pdf_id)
    if not paths["pdf"].exists():
        raise HTTPException(status_code=404, detail="PDF를 찾을 수 없습니다.")
    return FileResponse(paths["pdf"], media_type="application/pdf")


@router.get("/api/pdf/{pdf_id}")
def get_pdf_meta(pdf_id: str, authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    email = _require_email(authorization)
    paths = _pdf_paths(email, pdf_id)
    if not paths["meta"].exists():
        raise HTTPException(status_code=404, detail="메타데이터가 없습니다.")
    return _load_meta(paths["meta"])


# ---------------------------------------------------------------------------
# PDF 기반 Q&A / 퀴즈
# ---------------------------------------------------------------------------
class AskRequest(BaseModel):
    question: str


class QuizRequest(BaseModel):
    num_questions: int = 3
    difficulty: str = "medium"  # easy | medium | hard


def _get_llm():
    try:
        from interface.llm_connector import LLMConnector
        return LLMConnector(model="gpt-4o-mini")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"LLM 초기화 실패: {e}") from e


def _save_conversation(email: str, question: str, answer: str, topic: str) -> None:
    db = _student_db(email)
    if not db.exists():
        return
    try:
        conn = sqlite3.connect(db)
        try:
            conn.execute(
                "INSERT INTO conversations (question, answer, intention, topic, timestamp) "
                "VALUES (?, ?, ?, ?, ?)",
                (question, answer, "pdf_study", topic, datetime.now(timezone.utc).isoformat()),
            )
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error as e:
        logger.warning(f"PDF 대화 저장 실패: {e}")


PDF_QA_SYSTEM_DEFAULT = (
    "당신은 BDI(Belief-Desire-Intention) 기반 한국어 학습 튜터입니다. "
    "반드시 아래 [검색된 PDF 청크]를 최우선 근거로 답변해야 합니다. "
    "청크에 없는 내용이면 먼저 '해당 내용은 업로드하신 PDF에서 찾지 못했습니다'라고 알린 뒤 "
    "KB/일반 지식으로 보충 답변하세요. 한국어로 답변하세요."
)


def _load_qa_system_prompt() -> str:
    p = settings.system_prompt_dir / QA_PROMPT_FILE
    if p.exists():
        try:
            return p.read_text(encoding="utf-8")
        except Exception as e:
            logger.warning(f"[RAG] QA 프롬프트 로드 실패, 기본 사용: {e}")
    return PDF_QA_SYSTEM_DEFAULT


@router.post("/api/pdf/{pdf_id}/ask")
def ask_pdf(pdf_id: str, body: AskRequest, authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    email = _require_email(authorization)
    paths = _pdf_paths(email, pdf_id)
    if not paths["txt"].exists():
        raise HTTPException(status_code=404, detail="PDF 텍스트가 없습니다.")
    question = (body.question or "").strip()
    if not question:
        raise HTTPException(status_code=400, detail="질문이 비어 있습니다.")

    meta = _load_meta(paths["meta"])

    # RAG 파이프라인: 저장된 벡터스토어 없으면 즉석 빌드
    if not _load_vector_store(email, pdf_id):
        logger.info(f"[RAG] 벡터스토어 부재 — ask 시점에 빌드: pdf_id={pdf_id}")
        _build_vector_store(email, pdf_id, paths["txt"].read_text(encoding="utf-8"))

    logger.debug(f"[RAG] ask query={question!r}")
    hits = _rag_search(email, pdf_id, question, top_k=RAG_TOP_K)
    rag_context = _format_rag_context(hits)
    used_pages = [h["page"] for h in hits]
    logger.info(f"[RAG] ask retrieval: hits={len(hits)}, pages={used_pages}")

    user_ctx = _user_context_snippet(email)
    kb_ctx = _kb_context_snippet(question)

    if rag_context:
        pdf_block = f"[검색된 PDF 청크 (top {len(hits)})]\n{rag_context}"
    else:
        # 폴백: 벡터/키워드로 아무것도 못 찾으면 본문 요약을 넘겨 최소한 답은 하도록
        logger.warning("[RAG] 검색 결과 0 — 본문 트렁케이트 폴백")
        pdf_block = f"[PDF 본문 일부]\n{_truncate_for_context(paths['txt'].read_text(encoding='utf-8'), limit=RAG_CONTEXT_CHAR_LIMIT)}"

    prompt = (
        f"[PDF 제목]\n{meta.get('title','(제목 없음)')}\n"
        f"[PDF 페이지 수]\n{meta.get('pages','?')}\n\n"
        f"{pdf_block}\n\n"
        f"{('[학습자 맥락]\n' + user_ctx + chr(10) + chr(10)) if user_ctx else ''}"
        f"{(kb_ctx + chr(10) + chr(10)) if kb_ctx else ''}"
        f"[사용자 질문]\n{question}\n\n"
        "위 규칙에 따라 검색된 청크를 우선 근거로 한국어로 답변하세요."
    )
    logger.debug(f"[RAG] ask prompt chars={len(prompt)}")

    llm = _get_llm()
    answer = llm.ask_with_fallback(prompt, system=_load_qa_system_prompt())
    _save_conversation(email, question, answer, topic=meta.get("title", "PDF 학습"))
    return {
        "question": question,
        "answer": answer,
        "pdf_title": meta.get("title"),
        "sources": [{"page": h["page"], "score": h["score"]} for h in hits],
    }


QUIZ_SYSTEM = (
    "당신은 PDF 내용을 바탕으로 퀴즈를 출제하는 튜터입니다. "
    "반드시 JSON만 출력하세요. 다른 설명·마크다운 블록을 쓰지 마세요."
)


def _build_quiz_context(email: str, pdf_id: str, n: int) -> Tuple[str, List[int]]:
    """퀴즈용 청크 샘플링. 문서 전반을 커버하도록 대표 질의 여러 개로 검색."""
    seeds = ["핵심 개념", "중요 사건", "인물과 배경", "원인과 결과", "정의와 특징"]
    store = _load_vector_store(email, pdf_id)
    seen: Dict[int, Dict[str, Any]] = {}
    if store and store.get("has_embeddings"):
        for q in seeds:
            for h in _rag_search(email, pdf_id, q, top_k=3):
                seen.setdefault(h["id"], h)
    # 충분치 않으면 청크 앞쪽부터 채움
    if store:
        for ch in store.get("chunks", []):
            if len(seen) >= max(8, n * 3):
                break
            seen.setdefault(ch["id"], {"score": 0.0, **ch})
    hits = list(seen.values())[: max(8, n * 3)]
    pages = sorted({h["page"] for h in hits})
    logger.info(f"[RAG] quiz context: chunks={len(hits)}, pages={pages}")
    return _format_rag_context(hits, char_limit=RAG_CONTEXT_CHAR_LIMIT * 2), pages


@router.post("/api/pdf/{pdf_id}/quiz")
def make_quiz(pdf_id: str, body: QuizRequest, authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    email = _require_email(authorization)
    paths = _pdf_paths(email, pdf_id)
    if not paths["txt"].exists():
        raise HTTPException(status_code=404, detail="PDF 텍스트가 없습니다.")

    n = max(1, min(body.num_questions, 10))
    difficulty = body.difficulty if body.difficulty in {"easy", "medium", "hard"} else "medium"
    meta = _load_meta(paths["meta"])

    if not _load_vector_store(email, pdf_id):
        logger.info(f"[RAG] 벡터스토어 부재 — quiz 시점에 빌드: pdf_id={pdf_id}")
        _build_vector_store(email, pdf_id, paths["txt"].read_text(encoding="utf-8"))

    context, pages = _build_quiz_context(email, pdf_id, n)
    if not context:
        logger.warning("[RAG] quiz 컨텍스트 0 — 본문 트렁케이트 폴백")
        context = _truncate_for_context(paths["txt"].read_text(encoding="utf-8"), limit=40_000)

    template = _load_quiz_prompt_template()
    prompt = (
        template.replace("<<N>>", str(n))
                .replace("<<DIFFICULTY>>", difficulty)
                .replace("<<TITLE>>", meta.get("title", ""))
                .replace("<<CONTEXT>>", context)
    )
    logger.debug(f"[RAG] quiz prompt chars={len(prompt)} pages={pages}")

    llm = _get_llm()
    raw = llm.ask_with_fallback(prompt, system=QUIZ_SYSTEM, fallback_response='{"questions":[]}')

    # JSON 추출
    try:
        match = re.search(r"\{[\s\S]*\}", raw)
        if not match:
            raise ValueError("JSON 블록 탐지 실패")
        data = json.loads(match.group(0))
        questions = data.get("questions", [])
        if not isinstance(questions, list):
            questions = []
    except Exception as e:
        logger.warning(f"퀴즈 파싱 실패: {e}; raw={raw[:200]}")
        questions = []

    return {
        "pdf_title": meta.get("title"),
        "difficulty": difficulty,
        "questions": questions,
        "source_pages": pages,
        "prompt_file": QUIZ_PROMPT_FILE,
    }


# ===========================================================================
# HTML 페이지
# ===========================================================================
_PDF_STUDY_HTML = r"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="UTF-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1.0"/>
<title>PDF 학습 · BDI Tutor</title>
<script src="https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/pdf.min.js"></script>
<style>
* { box-sizing: border-box; }
body { margin:0; font-family:'Segoe UI','Malgun Gothic',sans-serif; background:#f5f7fb; color:#1f2937; height:100vh; display:flex; flex-direction:column; }
.topbar { display:flex; align-items:center; gap:1.25rem; padding:0.85rem 1.5rem;
          background:linear-gradient(135deg,#667eea 0%,#764ba2 100%); color:#fff; box-shadow:0 2px 8px rgba(0,0,0,0.12); flex-shrink:0; }
.topbar .brand { font-weight:700; font-size:1.05rem; }
.topbar nav { display:flex; gap:0.4rem; flex:1; }
.topbar nav a { color:#fff; text-decoration:none; padding:0.4rem 0.9rem; border-radius:18px;
                font-size:0.85rem; background:rgba(255,255,255,0.1); border:1px solid rgba(255,255,255,0.25); }
.topbar nav a:hover { background:rgba(255,255,255,0.25); }
.topbar nav a.active { background:rgba(255,255,255,0.3); font-weight:600; }
.topbar .user { font-size:0.85rem; display:flex; gap:0.5rem; align-items:center; }
.topbar .user button { background:rgba(255,255,255,0.2); border:1px solid rgba(255,255,255,0.4);
                       color:#fff; padding:0.3rem 0.8rem; border-radius:16px; cursor:pointer; font-size:0.78rem; }

/* 메인 3단 레이아웃 */
.main { flex:1; display:flex; min-height:0; }
.sidebar { width:260px; background:#fff; border-right:1px solid #e5e7eb; overflow-y:auto; flex-shrink:0; }
.sidebar .head { padding:0.9rem 1rem; border-bottom:1px solid #e5e7eb; background:#fafbff; }
.sidebar .head h3 { margin:0 0 0.55rem; font-size:0.92rem; color:#475569; }
.sidebar .pdf-list { padding:0.5rem; }
.sidebar .pdf-item { padding:0.65rem 0.75rem; border-radius:8px; cursor:pointer; margin-bottom:0.25rem;
                    font-size:0.85rem; transition:all 0.15s; border:1px solid transparent; }
.sidebar .pdf-item:hover { background:#eef2ff; }
.sidebar .pdf-item.active { background:#667eea; color:#fff; }
.sidebar .pdf-item .name { font-weight:600; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
.sidebar .pdf-item .meta { font-size:0.72rem; opacity:0.75; margin-top:0.2rem; }
.sidebar .upload-btn { display:block; width:100%; padding:0.6rem; background:#667eea; color:#fff;
                      border:none; border-radius:8px; cursor:pointer; font-weight:600; font-size:0.85rem; }
.sidebar .upload-btn:hover { background:#5568d3; }
.sidebar .upload-btn:disabled { background:#cbd5e1; cursor:not-allowed; }

/* 뷰어 */
.viewer { flex:1; display:flex; flex-direction:column; min-width:0; background:#e5e7eb; }
.viewer-toolbar { display:flex; align-items:center; gap:0.5rem; padding:0.5rem 1rem;
                  background:#fff; border-bottom:1px solid #e5e7eb; flex-wrap:wrap; }
.viewer-toolbar button { background:#f1f5f9; border:1px solid #cbd5e1; border-radius:6px;
                        padding:0.3rem 0.65rem; cursor:pointer; font-size:0.8rem; }
.viewer-toolbar button:hover { background:#e2e8f0; }
.viewer-toolbar button:disabled { opacity:0.4; cursor:not-allowed; }
.viewer-toolbar .pages { font-size:0.82rem; color:#64748b; }
.viewer-toolbar .title { font-weight:600; font-size:0.9rem; flex:1; min-width:0; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
.canvas-wrap { flex:1; overflow:auto; padding:1rem; text-align:center; }
.canvas-wrap canvas { box-shadow:0 4px 14px rgba(0,0,0,0.18); background:#fff; max-width:100%; }
.empty-state { display:flex; align-items:center; justify-content:center; flex:1; color:#94a3b8; font-size:0.95rem; }

/* 채팅 패널 */
.chat { width:420px; display:flex; flex-direction:column; background:#fff; border-left:1px solid #e5e7eb; flex-shrink:0; }
.chat .head { padding:0.85rem 1rem; border-bottom:1px solid #e5e7eb; font-weight:600; font-size:0.92rem;
              display:flex; justify-content:space-between; align-items:center; background:#fafbff; }
.chat .head button { background:#fbbf24; border:none; color:#78350f; padding:0.35rem 0.8rem;
                     border-radius:14px; font-size:0.78rem; cursor:pointer; font-weight:600; }
.chat .messages { flex:1; overflow-y:auto; padding:1rem; display:flex; flex-direction:column; gap:0.75rem; }
.msg { padding:0.7rem 0.95rem; border-radius:12px; font-size:0.88rem; line-height:1.5; max-width:90%; white-space:pre-wrap; word-break:break-word; }
.msg.user { background:#667eea; color:#fff; align-self:flex-end; border-bottom-right-radius:4px; }
.msg.bot { background:#f1f5f9; color:#1f2937; align-self:flex-start; border-bottom-left-radius:4px; }
.msg.system { background:#fef3c7; color:#78350f; font-size:0.8rem; text-align:center; align-self:center; }
.chat .input { padding:0.75rem; border-top:1px solid #e5e7eb; display:flex; gap:0.5rem; }
.chat .input input { flex:1; padding:0.65rem 0.85rem; border:1px solid #cbd5e1; border-radius:10px; font-size:0.88rem; }
.chat .input button { background:#667eea; color:#fff; border:none; padding:0.65rem 1.1rem;
                      border-radius:10px; cursor:pointer; font-weight:600; font-size:0.85rem; }
.chat .input button:disabled { background:#cbd5e1; cursor:not-allowed; }

/* 퀴즈 모달 */
.modal-back { position:fixed; inset:0; background:rgba(0,0,0,0.5); display:none; align-items:center; justify-content:center; z-index:999; }
.modal-back.show { display:flex; }
.modal { background:#fff; border-radius:14px; padding:1.75rem; max-width:640px; width:90%; max-height:85vh; overflow-y:auto; }
.modal h2 { margin-top:0; }
.quiz-q { border:1px solid #e5e7eb; border-radius:10px; padding:1rem; margin-bottom:1rem; }
.quiz-q .qtext { font-weight:600; margin-bottom:0.75rem; }
.quiz-q .choice { display:block; padding:0.55rem 0.8rem; border:1px solid #cbd5e1; border-radius:8px;
                  margin-bottom:0.4rem; cursor:pointer; font-size:0.9rem; }
.quiz-q .choice:hover { background:#eef2ff; }
.quiz-q .choice.correct { background:#d1fae5; border-color:#10b981; }
.quiz-q .choice.wrong { background:#fee2e2; border-color:#ef4444; }
.quiz-q .expl { margin-top:0.6rem; font-size:0.82rem; color:#64748b; padding:0.55rem; background:#f8fafc; border-radius:6px; display:none; }
.quiz-q .expl.show { display:block; }
.modal .close { float:right; background:transparent; border:none; font-size:1.4rem; cursor:pointer; color:#94a3b8; }
</style>
</head>
<body>
<div class="topbar">
  <div class="brand">🎓 BDI Tutor</div>
  <nav>
    <a href="/home">홈</a>
    <a href="/chat">튜터 채팅</a>
    <a href="/pdf-study" class="active">PDF 학습</a>
    <a href="/history-view">학습 기록</a>
    <a href="/admin/prompts">프롬프트 관리</a>
    <a href="/admin/db">DB 상태</a>
  </nav>
  <div class="user" id="userBar"></div>
</div>

<div class="main">
  <!-- 좌측: PDF 목록 -->
  <aside class="sidebar">
    <div class="head">
      <h3>내 PDF</h3>
      <button class="upload-btn" onclick="document.getElementById('fileInput').click()">+ PDF 업로드</button>
      <input type="file" id="fileInput" accept="application/pdf" style="display:none" onchange="uploadFile()"/>
    </div>
    <div class="pdf-list" id="pdfList"></div>
  </aside>

  <!-- 중앙: PDF 뷰어 -->
  <section class="viewer">
    <div class="viewer-toolbar" id="viewerToolbar" style="display:none">
      <div class="title" id="pdfTitle"></div>
      <button onclick="prevPage()">◀</button>
      <span class="pages"><span id="pageNum">-</span> / <span id="pageCount">-</span></span>
      <button onclick="nextPage()">▶</button>
      <button onclick="zoomOut()">−</button>
      <button onclick="zoomIn()">+</button>
      <button onclick="deleteCurrent()" style="background:#fee2e2; border-color:#fca5a5; color:#991b1b;">삭제</button>
    </div>
    <div class="canvas-wrap" id="canvasWrap">
      <div class="empty-state" id="emptyState">
        ← 좌측에서 PDF를 선택하거나 업로드하세요.
      </div>
      <canvas id="pdfCanvas" style="display:none"></canvas>
    </div>
  </section>

  <!-- 우측: 채팅 -->
  <aside class="chat">
    <div class="head">
      <span>PDF 학습 대화</span>
      <div style="display:flex; gap:0.35rem;">
        <button onclick="startQuiz()" id="quizBtn" disabled>📝 퀴즈 생성</button>
        <a href="/admin/prompts?file=pdf_quiz_prompt.txt"
           style="background:#e0e7ff; color:#3730a3; padding:0.35rem 0.7rem; border-radius:14px;
                  font-size:0.75rem; text-decoration:none; font-weight:600; align-self:center;"
           title="퀴즈 생성 프롬프트 편집/버전 관리">⚙ 프롬프트</a>
      </div>
    </div>
    <div class="messages" id="messages">
      <div class="msg system">PDF를 선택한 뒤 질문을 입력하세요.</div>
    </div>
    <div class="input">
      <input type="text" id="chatInput" placeholder="PDF 내용에 대해 질문하세요..." onkeydown="if(event.key==='Enter')sendChat()"/>
      <button id="sendBtn" onclick="sendChat()" disabled>전송</button>
    </div>
  </aside>
</div>

<!-- 퀴즈 모달 -->
<div class="modal-back" id="quizModal">
  <div class="modal">
    <button class="close" onclick="closeQuiz()">×</button>
    <h2>📝 PDF 기반 퀴즈</h2>
    <div id="quizBody"><p style="text-align:center; color:#94a3b8">생성 중...</p></div>
  </div>
</div>

<script>
const TOKEN = localStorage.getItem('bdi_access_token') || '';
const EMAIL = localStorage.getItem('bdi_user_email') || '';
if (!TOKEN) { location.href = '/chat'; }

document.getElementById('userBar').innerHTML =
  (EMAIL ? '<span>' + EMAIL + '</span>' : '') +
  '<button onclick="logout()">로그아웃</button>';
function logout() {
  fetch('/auth/logout', { method:'POST', headers:{'Authorization':'Bearer '+TOKEN} }).catch(()=>{});
  localStorage.clear(); location.href = '/chat';
}
function authHeaders(extra) {
  return Object.assign({'Authorization':'Bearer '+TOKEN,'Content-Type':'application/json'}, extra||{});
}
async function api(url, opts) {
  opts = opts || {};
  const r = await fetch(url, Object.assign({}, opts, {headers: opts.headers || authHeaders()}));
  if (!r.ok) {
    const e = await r.json().catch(()=>({detail:r.statusText}));
    throw new Error(e.detail || r.statusText);
  }
  return r.json();
}
function escapeHtml(s) {
  return (s==null?'':String(s)).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
}

// === PDF.js 뷰어 상태 ===
pdfjsLib.GlobalWorkerOptions.workerSrc = 'https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/pdf.worker.min.js';
let currentPdfId = null;
let pdfDoc = null;
let pageNum = 1;
let scale = 1.3;
let rendering = false;
let queuedPage = null;

async function loadPdfList() {
  try {
    const d = await api('/api/pdf/list');
    const list = document.getElementById('pdfList');
    if (!d.items.length) {
      list.innerHTML = '<div style="padding:1rem; color:#94a3b8; font-size:0.82rem; text-align:center;">업로드된 PDF가 없습니다.</div>';
      return;
    }
    list.innerHTML = d.items.map(it =>
      '<div class="pdf-item" data-id="' + it.pdf_id + '" onclick="selectPdf(\'' + it.pdf_id + '\')">' +
        '<div class="name">' + escapeHtml(it.title) + '</div>' +
        '<div class="meta">' + it.pages + '페이지 · ' + Math.round(it.size/1024) + 'KB</div>' +
      '</div>').join('');
  } catch (e) { alert('목록 로드 실패: ' + e.message); }
}

async function uploadFile() {
  const input = document.getElementById('fileInput');
  const file = input.files[0];
  if (!file) return;
  const fd = new FormData();
  fd.append('file', file);
  fd.append('title', file.name.replace(/\.pdf$/i,''));
  try {
    const r = await fetch('/api/pdf/upload', {
      method:'POST', headers:{'Authorization':'Bearer '+TOKEN}, body: fd
    });
    if (!r.ok) {
      const e = await r.json().catch(()=>({detail:r.statusText}));
      throw new Error(e.detail || r.statusText);
    }
    const meta = await r.json();
    await loadPdfList();
    selectPdf(meta.pdf_id);
  } catch (e) {
    alert('업로드 실패: ' + e.message);
  }
  input.value = '';
}

async function selectPdf(pdfId) {
  currentPdfId = pdfId;
  document.querySelectorAll('.pdf-item').forEach(el =>
    el.classList.toggle('active', el.dataset.id === pdfId));
  document.getElementById('sendBtn').disabled = false;
  document.getElementById('quizBtn').disabled = false;
  document.getElementById('messages').innerHTML =
    '<div class="msg system">PDF가 로드됐습니다. 내용에 대해 질문하세요.</div>';

  // 메타 로드
  try {
    const meta = await api('/api/pdf/' + pdfId);
    document.getElementById('pdfTitle').textContent = meta.title;
    document.getElementById('viewerToolbar').style.display = 'flex';
  } catch (e) {}

  // PDF.js 로드
  document.getElementById('emptyState').style.display = 'none';
  document.getElementById('pdfCanvas').style.display = 'block';
  try {
    const url = '/api/pdf/' + pdfId + '/file?token=' + encodeURIComponent(TOKEN);
    pdfDoc = await pdfjsLib.getDocument(url).promise;
    document.getElementById('pageCount').textContent = pdfDoc.numPages;
    pageNum = 1;
    renderPage(pageNum);
  } catch (e) {
    alert('PDF 로드 실패: ' + e.message);
  }
}

async function renderPage(num) {
  if (!pdfDoc) return;
  rendering = true;
  const page = await pdfDoc.getPage(num);
  const canvas = document.getElementById('pdfCanvas');
  const ctx = canvas.getContext('2d');
  const viewport = page.getViewport({ scale });
  canvas.width = viewport.width;
  canvas.height = viewport.height;
  await page.render({ canvasContext: ctx, viewport }).promise;
  rendering = false;
  document.getElementById('pageNum').textContent = num;
  if (queuedPage !== null) {
    const q = queuedPage; queuedPage = null; renderPage(q);
  }
}
function queuePage(n) { if (rendering) queuedPage = n; else renderPage(n); }
function prevPage() { if (!pdfDoc || pageNum <= 1) return; pageNum--; queuePage(pageNum); }
function nextPage() { if (!pdfDoc || pageNum >= pdfDoc.numPages) return; pageNum++; queuePage(pageNum); }
function zoomIn() { scale = Math.min(scale + 0.2, 3.0); queuePage(pageNum); }
function zoomOut() { scale = Math.max(scale - 0.2, 0.5); queuePage(pageNum); }

async function deleteCurrent() {
  if (!currentPdfId) return;
  if (!confirm('이 PDF를 삭제할까요?')) return;
  try {
    await api('/api/pdf/' + currentPdfId, { method:'DELETE' });
    currentPdfId = null; pdfDoc = null;
    document.getElementById('pdfCanvas').style.display = 'none';
    document.getElementById('emptyState').style.display = 'flex';
    document.getElementById('viewerToolbar').style.display = 'none';
    document.getElementById('sendBtn').disabled = true;
    document.getElementById('quizBtn').disabled = true;
    loadPdfList();
  } catch (e) { alert('삭제 실패: ' + e.message); }
}

// === 채팅 ===
function addMsg(text, role) {
  const el = document.createElement('div');
  el.className = 'msg ' + role;
  el.textContent = text;
  const box = document.getElementById('messages');
  box.appendChild(el);
  box.scrollTop = box.scrollHeight;
}

async function sendChat() {
  if (!currentPdfId) return;
  const input = document.getElementById('chatInput');
  const q = input.value.trim();
  if (!q) return;
  input.value = '';
  addMsg(q, 'user');
  const btn = document.getElementById('sendBtn');
  btn.disabled = true; btn.textContent = '...';
  try {
    const d = await api('/api/pdf/' + currentPdfId + '/ask', {
      method:'POST', body: JSON.stringify({question:q})
    });
    addMsg(d.answer, 'bot');
  } catch (e) {
    addMsg('오류: ' + e.message, 'system');
  } finally {
    btn.disabled = false; btn.textContent = '전송';
  }
}

// === 퀴즈 ===
async function startQuiz() {
  if (!currentPdfId) return;
  document.getElementById('quizModal').classList.add('show');
  document.getElementById('quizBody').innerHTML = '<p style="text-align:center; color:#94a3b8">생성 중... (10~20초)</p>';
  try {
    const d = await api('/api/pdf/' + currentPdfId + '/quiz', {
      method:'POST', body: JSON.stringify({num_questions:3, difficulty:'medium'})
    });
    renderQuiz(d.questions);
  } catch (e) {
    document.getElementById('quizBody').innerHTML = '<p style="color:#dc2626">생성 실패: ' + escapeHtml(e.message) + '</p>';
  }
}
function renderQuiz(questions) {
  if (!questions.length) {
    document.getElementById('quizBody').innerHTML = '<p style="color:#94a3b8">퀴즈를 생성하지 못했습니다. 다시 시도해 주세요.</p>';
    return;
  }
  const html = questions.map((q, i) => {
    const choices = (q.choices || []).map((c, j) =>
      '<div class="choice" data-q="' + i + '" data-c="' + j + '" onclick="pickChoice(' + i + ',' + j + ',' + q.answer_index + ')">' + (j+1) + '. ' + escapeHtml(c) + '</div>'
    ).join('');
    return '<div class="quiz-q">' +
      '<div class="qtext">Q' + (i+1) + '. ' + escapeHtml(q.question) + '</div>' +
      choices +
      '<div class="expl" id="expl-' + i + '">💡 ' + escapeHtml(q.explanation || '') + '</div>' +
    '</div>';
  }).join('');
  document.getElementById('quizBody').innerHTML = html;
}
function pickChoice(qi, ci, correct) {
  document.querySelectorAll('[data-q="'+qi+'"]').forEach(el => {
    const c = parseInt(el.dataset.c);
    if (c === correct) el.classList.add('correct');
    if (c === ci && ci !== correct) el.classList.add('wrong');
    el.style.pointerEvents = 'none';
  });
  document.getElementById('expl-' + qi).classList.add('show');
}
function closeQuiz() { document.getElementById('quizModal').classList.remove('show'); }

loadPdfList();
</script>
</body>
</html>"""


@router.get("/pdf-study", response_class=HTMLResponse)
def pdf_study_page() -> str:
    return _PDF_STUDY_HTML
