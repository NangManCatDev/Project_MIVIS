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
from ._layout_shared import inject_topbar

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
TRANSLATE_PROMPT_FILE = "pdf_translate_prompt.txt"
MAX_TRANSLATE_CHARS = 12_000  # 페이지 1회 번역에 넣을 최대 원문 문자 수

# --- OCR(스캔 PDF → 텍스트) 파라미터 ---
OCR_MODEL = "gpt-4o-mini"   # 비전 지원 모델
MAX_OCR_PAGES = 30          # 1회 OCR 처리 최대 페이지(비용 안전장치)
OCR_ZOOM = 2.0              # 페이지 렌더링 배율(≈144dpi) — OCR 정확도용
OCR_INSTRUCTION = (
    "이 페이지 이미지에 있는 모든 텍스트를 빠짐없이 그대로 추출해 출력하세요. "
    "번역·요약·설명 없이 원문 텍스트만 출력하고, 단락과 줄바꿈을 최대한 유지하세요. "
    "표는 줄 단위로 풀어 쓰고, 글자가 없으면 빈 줄로 두세요."
)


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
        "layout": base / f"{pdf_id}.layout.json",
    }


def _load_meta(path: Path) -> Dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_meta(path: Path, meta: Dict[str, Any]) -> None:
    path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")


def _content_chars(text: str) -> int:
    """페이지 마커·공백을 제외한 실제 본문 글자 수 (스캔본 감지용)."""
    return len(re.sub(r"\s", "", re.sub(r"\[페이지 \d+\]", "", text or "")))


def _extract_pdf_text(pdf_path: Path) -> tuple[str, int]:
    """PyMuPDF로 페이지별 텍스트 추출(실패 시 pypdf 폴백). (text, page_count) 반환.

    하이라이트/번역과 동일한 PyMuPDF 텍스트 소스를 써서 Q&A 근거를 일치시킨다.
    두 추출 결과 중 본문 글자 수가 더 많은 쪽을 채택한다.
    """
    candidates: List[tuple[str, int]] = []

    # 1) PyMuPDF
    try:
        import fitz  # PyMuPDF
        doc = fitz.open(str(pdf_path))
        try:
            pages = [f"[페이지 {i}]\n{doc[i - 1].get_text() or ''}" for i in range(1, doc.page_count + 1)]
            candidates.append(("\n\n".join(pages), doc.page_count))
        finally:
            doc.close()
    except Exception as e:
        logger.warning(f"PyMuPDF 텍스트 추출 실패: {e}")

    # 2) pypdf 폴백
    try:
        from pypdf import PdfReader
        reader = PdfReader(str(pdf_path))
        pages = []
        for i, page in enumerate(reader.pages, start=1):
            try:
                pages.append(f"[페이지 {i}]\n{page.extract_text() or ''}")
            except Exception as e:
                logger.warning(f"페이지 {i} 추출 실패: {e}")
                pages.append(f"[페이지 {i}]\n")
        candidates.append(("\n\n".join(pages), len(reader.pages)))
    except Exception as e:
        logger.warning(f"pypdf 텍스트 추출 실패: {e}")

    if not candidates:
        raise HTTPException(status_code=400, detail="PDF 파싱 실패: 텍스트 추출기를 사용할 수 없습니다.")

    # 본문 글자 수가 가장 많은 추출 결과 채택
    return max(candidates, key=lambda c: _content_chars(c[0]))


def _ocr_pdf_vision(pdf_path: Path, client, max_pages: int = MAX_OCR_PAGES) -> tuple[str, int]:
    """스캔(이미지) PDF의 각 페이지를 렌더링해 비전 모델로 텍스트를 추출.

    (text, processed_page_count) 반환. 텍스트는 [페이지 N] 형식으로 결합한다.
    """
    import base64
    import fitz  # PyMuPDF

    doc = fitz.open(str(pdf_path))
    pages_out: List[str] = []
    try:
        n = min(doc.page_count, max_pages)
        for i in range(1, n + 1):
            pix = doc[i - 1].get_pixmap(matrix=fitz.Matrix(OCR_ZOOM, OCR_ZOOM))
            b64 = base64.b64encode(pix.tobytes("png")).decode("ascii")
            try:
                resp = client.chat.completions.create(
                    model=OCR_MODEL,
                    temperature=0,
                    messages=[{
                        "role": "user",
                        "content": [
                            {"type": "text", "text": OCR_INSTRUCTION},
                            {"type": "image_url",
                             "image_url": {"url": f"data:image/png;base64,{b64}", "detail": "high"}},
                        ],
                    }],
                )
                txt = (resp.choices[0].message.content or "").strip()
            except Exception as e:
                logger.warning(f"OCR 페이지 {i} 실패: {e}")
                txt = ""
            pages_out.append(f"[페이지 {i}]\n{txt}")
        return "\n\n".join(pages_out), n
    finally:
        doc.close()


# 문장 끝 감지: 마침표/물음표/느낌표/말줄임 (+ 닫는 따옴표·괄호 허용). 한국어 "~다."도 포함.
_SENT_END = re.compile(r"""[.!?。！？…]["'’”)\]]?$""")
# 약어/소수점 등으로 인한 과분할 방지(끝이 이런 토큰이면 문장 끝으로 보지 않음)
_NOT_SENT_END = re.compile(r"(?:^[A-Za-z]\.$)|(?:\d\.$)|(?:^(?:e\.g|i\.e|cf|vs|Fig|Eq|No|pp|et al)\.$)", re.IGNORECASE)


def _segment_page_sentences(page) -> List[Dict[str, Any]]:
    """한 PyMuPDF 페이지를 '문장 단위'로 분할.

    각 문장 = {"text": 원문 문자열, "rects": [줄 단위 정규화 사각형 {x,y,w,h}]}.
    레이아웃(사각형)과 번역(원문 텍스트)이 동일한 인덱스를 갖도록 단일 함수로 통일한다.
    """
    pw = float(page.rect.width) or 1.0
    ph = float(page.rect.height) or 1.0
    # (x0, y0, x1, y1, word, block_no, line_no, word_no) — 좌상단 원점, 포인트 단위
    words = page.get_text("words")
    words.sort(key=lambda w: (w[5], w[6], w[7]))  # 읽기 순서(블록→줄→단어)

    # 단어를 누적하며 문장 끝 토큰에서 분할
    sentences: List[List[Any]] = []
    cur: List[Any] = []
    for w in words:
        cur.append(w)
        token = str(w[4])
        if _SENT_END.search(token) and not _NOT_SENT_END.search(token):
            sentences.append(cur)
            cur = []
    if cur:
        sentences.append(cur)

    out: List[Dict[str, Any]] = []
    for sw in sentences:
        # (블록,줄) 단위 사각형 병합 후 정규화
        lines: Dict[tuple, List[float]] = {}
        for x0, y0, x1, y1, _word, b, l, _n in sw:
            key = (b, l)
            if key not in lines:
                lines[key] = [x0, y0, x1, y1]
            else:
                r = lines[key]
                r[0] = min(r[0], x0)
                r[1] = min(r[1], y0)
                r[2] = max(r[2], x1)
                r[3] = max(r[3], y1)
        rects = [
            {
                "x": round(r[0] / pw, 5),
                "y": round(r[1] / ph, 5),
                "w": round((r[2] - r[0]) / pw, 5),
                "h": round((r[3] - r[1]) / ph, 5),
            }
            for r in lines.values()
        ]
        if rects:
            out.append({"text": " ".join(str(w[4]) for w in sw), "rects": rects})
    return out


def _build_layout(pdf_path: Path) -> Dict[str, Any]:
    """PyMuPDF로 페이지별 '문장 단위' 사각형(정규화 좌표 0~1, 좌상단 원점)을 추출.

    반환 형식:
      {"version": 1, "pages": [ {"sentences": [ [ {"x","y","w","h"}, ... ], ... ]}, ... ]}
    """
    import fitz  # PyMuPDF (lazy import)

    doc = fitz.open(str(pdf_path))
    pages: List[Dict[str, Any]] = []
    try:
        for page in doc:
            segs = _segment_page_sentences(page)
            pages.append({"sentences": [s["rects"] for s in segs]})
    finally:
        doc.close()
    return {"version": 1, "pages": pages}


def _page_sentences_text(pdf_path: Path, page_no: int) -> List[str]:
    """특정 페이지의 문장별 원문 텍스트(레이아웃과 동일 인덱스·동일 분할)."""
    import fitz  # PyMuPDF (lazy import)

    doc = fitz.open(str(pdf_path))
    try:
        if page_no < 1 or page_no > doc.page_count:
            return []
        return [s["text"] for s in _segment_page_sentences(doc[page_no - 1])]
    finally:
        doc.close()


def _sentences_for_pages(pdf_path: Path, pages: set) -> Dict[int, List[str]]:
    """여러 페이지의 문장 텍스트를 한 번에 (PDF 한 번만 열기). {page: [문장...]}."""
    import fitz  # PyMuPDF (lazy import)

    out: Dict[int, List[str]] = {}
    if not pages:
        return out
    try:
        doc = fitz.open(str(pdf_path))
    except Exception as e:
        logger.warning(f"문장 매핑용 PDF 열기 실패: {e}")
        return out
    try:
        for p in pages:
            if 1 <= p <= doc.page_count:
                out[p] = [s["text"] for s in _segment_page_sentences(doc[p - 1])]
    finally:
        doc.close()
    return out


def _norm_for_match(s: str) -> str:
    """매칭용 정규화: 공백·하이픈(줄바꿈 분철 포함) 제거 후 소문자."""
    return re.sub(r"[\s­\-]+", "", (s or "").lower())


def _locate_chunk_sentences(chunk_text: str, page_sentences: List[str], min_len: int = 8) -> List[int]:
    """청크 텍스트가 포함하는 레이아웃 문장 인덱스 목록(하이라이트 대상)."""
    chunk_norm = _norm_for_match(chunk_text)
    if not chunk_norm:
        return []
    matched: List[int] = []
    for i, st in enumerate(page_sentences):
        sn = _norm_for_match(st)
        if len(sn) >= min_len and sn in chunk_norm:
            matched.append(i)
    return matched


def _ensure_layout(paths: Dict[str, Path]) -> Dict[str, Any]:
    """레이아웃 JSON을 반환. 없으면 PDF로부터 생성·캐시(구버전 업로드 대응)."""
    lp = paths["layout"]
    if lp.exists():
        try:
            return json.loads(lp.read_text(encoding="utf-8"))
        except Exception:
            pass
    layout = _build_layout(paths["pdf"])
    try:
        lp.write_text(json.dumps(layout, ensure_ascii=False), encoding="utf-8")
    except Exception as e:
        logger.warning(f"레이아웃 캐시 저장 실패: {e}")
    return layout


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
    content_chars = _content_chars(text)
    # 페이지당 본문이 거의 없으면 스캔(이미지) PDF로 판단 → 내용 기반 Q&A 불가, OCR 필요
    is_scanned = content_chars < max(50, page_count * 20)

    # 문장 단위 좌표 전처리(호버 강조용). 실패해도 업로드는 계속 진행.
    try:
        layout = _build_layout(paths["pdf"])
        paths["layout"].write_text(json.dumps(layout, ensure_ascii=False), encoding="utf-8")
    except Exception as e:
        logger.warning(f"[{email}] 레이아웃 전처리 실패(무시): {e}")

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
        "content_chars": content_chars,
        "scanned": is_scanned,
        "rag_chunks": len(store.get("chunks", [])),
        "rag_has_embeddings": store.get("has_embeddings", False),
    }
    _save_meta(paths["meta"], meta)
    if is_scanned:
        logger.warning(f"[{email}] 스캔(이미지) PDF로 추정 — 본문 {content_chars}자만 추출됨. 내용 기반 Q&A 제한.")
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
    # 벡터스토어 / 페이지 번역 캐시도 정리
    base = _user_dir(email)
    for extra in [_vec_path(email, pdf_id), *base.glob(f"{pdf_id}.tr_*.json")]:
        if extra.exists():
            extra.unlink()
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


@router.get("/api/pdf/{pdf_id}/layout")
def get_pdf_layout(pdf_id: str, authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    """문장 단위 사각형 좌표(정규화). 캐시 없으면 즉석 생성."""
    email = _require_email(authorization)
    paths = _pdf_paths(email, pdf_id)
    if not paths["pdf"].exists():
        raise HTTPException(status_code=404, detail="PDF를 찾을 수 없습니다.")
    try:
        return _ensure_layout(paths)
    except Exception as e:
        logger.warning(f"[{email}] 레이아웃 생성 실패: {e}")
        return {"version": 1, "pages": []}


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


class TranslateRequest(BaseModel):
    page: int = 1
    lang: str = "ko"
    force: bool = False  # 캐시 무시하고 재번역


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
    store = _load_vector_store(email, pdf_id)
    if not store:
        logger.info(f"[RAG] 벡터스토어 부재 — ask 시점에 빌드: pdf_id={pdf_id}")
        store = _build_vector_store(email, pdf_id, paths["txt"].read_text(encoding="utf-8"))

    # 본문 텍스트가 없는(스캔/이미지) PDF는 내용 기반 답변 불가 — 일반 지식으로 얼버무리지 않고 명확히 안내
    if not store.get("chunks"):
        msg = (
            "이 PDF에서는 본문 텍스트를 찾지 못했습니다. 스캔(이미지)으로 만들어진 PDF로 보입니다. "
            "내용 기반 답변을 드리려면 OCR(이미지→텍스트 변환)이 필요합니다."
        )
        return {"question": question, "answer": msg, "pdf_title": meta.get("title"), "sources": [], "grounded": False}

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

    # 근거를 페이지+문단(문장 인덱스)으로 구체화 — 클릭 시 뷰어에서 해당 문단으로 이동·강조
    sent_map = _sentences_for_pages(paths["pdf"], {h["page"] for h in hits if h.get("page")})
    sources = []
    for h in hits:
        page = h.get("page")
        page_sents = sent_map.get(page, [])
        sents = _locate_chunk_sentences(h.get("text", ""), page_sents)
        # 스니펫: 매칭된 첫 문장 우선, 없으면 청크 앞부분
        if sents:
            snippet = page_sents[sents[0]].strip()
        else:
            snippet = re.sub(r"\s+", " ", h.get("text", "").strip())
        sources.append({
            "page": page,
            "score": h["score"],
            "snippet": snippet[:90],
            "sents": sents,
        })
    return {
        "question": question,
        "answer": answer,
        "pdf_title": meta.get("title"),
        "sources": sources,
        "grounded": bool(rag_context),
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


# ---------------------------------------------------------------------------
# 페이지 번역
# ---------------------------------------------------------------------------
TRANSLATE_SYSTEM_DEFAULT = (
    "당신은 전문 번역가입니다. 주어진 문서 페이지를 자연스러운 한국어로 번역하세요. "
    "단락 구조를 유지하고(단락은 빈 줄로 구분), 표제·항목도 번역하세요. "
    "원문에 없는 내용을 추가하거나 요약하지 말고, 번역문만 출력하세요. "
    "수식·코드·고유명사(인명/기관/약어)는 무리하게 바꾸지 말고 맥락에 맞게 처리하세요."
)


def _load_translate_system_prompt() -> str:
    p = settings.system_prompt_dir / TRANSLATE_PROMPT_FILE
    if p.exists():
        try:
            return p.read_text(encoding="utf-8")
        except Exception as e:
            logger.warning(f"번역 프롬프트 로드 실패, 기본 사용: {e}")
    return TRANSLATE_SYSTEM_DEFAULT


def _tr_path(email: str, pdf_id: str, lang: str) -> Path:
    safe_lang = re.sub(r"[^a-z]", "", lang.lower())[:5] or "ko"
    return _user_dir(email) / f"{pdf_id}.tr_{safe_lang}.json"


def _page_source_text(paths: Dict[str, Path], page: int) -> str:
    """저장된 .txt에서 특정 페이지 원문을 추출."""
    if not paths["txt"].exists():
        return ""
    full = paths["txt"].read_text(encoding="utf-8")
    for page_no, body in _split_pages(full):
        if page_no == page:
            return body.strip()
    return ""


TRANSLATE_SENTENCES_SYSTEM = (
    "당신은 전문 번역가입니다. 입력으로 문서 한 페이지의 문장들이 번호와 함께 주어집니다. "
    "각 문장을 자연스러운 한국어로 번역하세요. "
    "반드시 JSON 배열만 출력하며, 배열 길이는 입력 문장 수와 정확히 같고 순서도 동일해야 합니다. "
    "문장을 합치거나 나누지 마세요. 다른 설명·마크다운은 출력하지 마세요."
)


def _translate_sentences(sentences: List[str], lang: str = "ko") -> Optional[List[str]]:
    """문장 리스트를 같은 길이의 번역 리스트로 변환. 실패/길이 불일치 시 None.

    원문 문장 인덱스와 번역 인덱스를 1:1로 맞춰 원문↔번역 동기 강조를 가능하게 한다.
    """
    if not sentences:
        return []
    numbered = "\n".join(f"[{i}] {s}" for i, s in enumerate(sentences))
    prompt = (
        f"다음 문장들을 한국어로 번역해 JSON 배열로만 반환하세요. "
        f"배열 길이는 정확히 {len(sentences)}개여야 하고 순서는 입력과 같아야 합니다.\n\n"
        f"{numbered}\n\n"
        '출력 형식 예: ["첫 문장 번역", "둘째 문장 번역", ...]'
    )
    raw = _get_llm().ask_with_fallback(prompt, system=TRANSLATE_SENTENCES_SYSTEM, fallback_response="[]")
    try:
        match = re.search(r"\[[\s\S]*\]", raw)
        arr = json.loads(match.group(0)) if match else None
        if isinstance(arr, list) and len(arr) == len(sentences):
            return [str(x) for x in arr]
        logger.warning(
            f"번역 배열 길이 불일치: got={len(arr) if isinstance(arr, list) else 'N/A'}, "
            f"expected={len(sentences)} → 폴백"
        )
    except Exception as e:
        logger.warning(f"번역 JSON 파싱 실패: {e}; raw={raw[:160]!r}")
    return None


@router.post("/api/pdf/{pdf_id}/translate")
def translate_pdf(pdf_id: str, body: TranslateRequest, authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    """현재 페이지 원문을 한국어로 번역. 페이지별로 디스크에 캐시."""
    email = _require_email(authorization)
    paths = _pdf_paths(email, pdf_id)
    if not paths["txt"].exists():
        raise HTTPException(status_code=404, detail="PDF 텍스트가 없습니다.")

    page = max(1, int(body.page))
    lang = body.lang or "ko"
    cache_path = _tr_path(email, pdf_id, lang)

    # 캐시 조회 (구조: {page: {"sentences": [...]|null, "text": "..."}})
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

    # 1차: 문장 단위 번역(원문 레이아웃과 동일 인덱스 → 동기 강조 가능)
    sentences_src = _page_sentences_text(paths["pdf"], page) if paths["pdf"].exists() else []
    aligned = _translate_sentences(sentences_src, lang) if sentences_src else None

    if aligned is not None:
        result = {"sentences": aligned, "text": " ".join(aligned)}
    else:
        # 폴백: 페이지 통째 번역(문장 정렬 없음 → 동기 강조 미지원)
        src = _page_source_text(paths, page)
        if not src:
            return {"page": page, "lang": lang, "sentences": [], "text": "(이 페이지에는 번역할 텍스트가 없습니다.)", "cached": False}
        if len(src) > MAX_TRANSLATE_CHARS:
            src = src[:MAX_TRANSLATE_CHARS] + "\n\n…(이하 생략)"
        prompt = (
            f"[원문 — {page}페이지]\n{src}\n\n"
            "위 페이지 내용을 한국어로 번역하세요. 단락은 빈 줄로 구분하고, 번역문만 출력하세요."
        )
        translated = _get_llm().ask_with_fallback(
            prompt, system=_load_translate_system_prompt(),
            fallback_response="(번역에 실패했습니다. 잠시 후 다시 시도해 주세요.)",
        ).strip()
        result = {"sentences": None, "text": translated}

    # 캐시 저장
    cache[key] = result
    try:
        cache_path.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    except Exception as e:
        logger.warning(f"번역 캐시 저장 실패: {e}")

    n_sent = len(result["sentences"]) if isinstance(result["sentences"], list) else "fallback"
    logger.info(f"[{email}] 번역: pdf_id={pdf_id}, page={page}, lang={lang}, sentences={n_sent}")
    return {"page": page, "lang": lang, **result, "cached": False}


@router.post("/api/pdf/{pdf_id}/ocr")
def ocr_pdf(pdf_id: str, authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    """스캔(이미지) PDF를 비전 모델로 OCR 하여 본문 텍스트를 확보하고 RAG를 재구성한다.

    토큰 비용이 있으므로 사용자가 명시적으로 호출(버튼)할 때만 실행되며, 결과는 .txt에 저장돼 재사용된다.
    """
    email = _require_email(authorization)
    if settings.readonly_protect:
        raise HTTPException(status_code=403, detail="읽기 전용 모드입니다.")
    paths = _pdf_paths(email, pdf_id)
    if not paths["pdf"].exists():
        raise HTTPException(status_code=404, detail="PDF를 찾을 수 없습니다.")
    client = _get_openai_client()
    if client is None:
        raise HTTPException(status_code=503, detail="OCR에는 OPENAI_API_KEY가 필요합니다.")

    text, n = _ocr_pdf_vision(paths["pdf"], client)
    content = _content_chars(text)
    if content == 0:
        return {"ok": False, "message": "OCR로도 텍스트를 추출하지 못했습니다.", "pages": n}

    paths["txt"].write_text(text, encoding="utf-8")
    # 레이아웃 재생성(스캔본은 단어 좌표가 없어 비어 있을 수 있음) + 이전 번역 캐시 무효화
    try:
        paths["layout"].write_text(json.dumps(_build_layout(paths["pdf"]), ensure_ascii=False), encoding="utf-8")
    except Exception as e:
        logger.warning(f"OCR 후 레이아웃 재생성 실패: {e}")
    for trf in _user_dir(email).glob(f"{pdf_id}.tr_*.json"):
        try:
            trf.unlink()
        except Exception:
            pass

    # 벡터스토어 재빌드 → 내용 기반 Q&A 가능
    store = _build_vector_store(email, pdf_id, text)
    meta = _load_meta(paths["meta"])
    meta.update({
        "char_count": len(text),
        "content_chars": content,
        "scanned": False,
        "ocr": True,
        "rag_chunks": len(store.get("chunks", [])),
        "rag_has_embeddings": store.get("has_embeddings", False),
    })
    _save_meta(paths["meta"], meta)
    logger.info(f"[{email}] OCR 완료: pdf_id={pdf_id}, pages={n}, chars={content}, chunks={meta['rag_chunks']}")
    return {"ok": True, "pages": n, "content_chars": content, "chunks": meta["rag_chunks"]}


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
<!-- 채팅 답변 마크다운 렌더링 (chat 페이지와 동일: marked + DOMPurify, 로컬 정적 파일) -->
<script src="/static/marked.min.js"></script>
<script src="/static/purify.min.js"></script>
<style>
* { box-sizing: border-box; }
body { margin:0; font-family:'Segoe UI','Malgun Gothic',sans-serif; background:#f5f7fb; color:#1f2937; height:100vh; display:flex; flex-direction:column; }
/*__TOPBAR_CSS__*/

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
.viewer-toolbar button.active { background:#667eea; border-color:#667eea; color:#fff; }
.viewer-toolbar .pages { font-size:0.82rem; color:#64748b; }
.viewer-toolbar .title { font-weight:600; font-size:0.9rem; flex:1; min-width:0; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
.canvas-wrap { flex:1; overflow:auto; padding:1rem; text-align:center; }
/* 캔버스 + 텍스트 레이어 정렬용 컨테이너 */
.page-container { position:relative; display:inline-block; }
.page-container canvas { display:block; box-shadow:0 4px 14px rgba(0,0,0,0.18); background:#fff; }
/* 문장 단위 호버 영역 오버레이 (서버 전처리 좌표 기반, 캔버스 위에 겹침) */
.textLayer { position:absolute; left:0; top:0; overflow:hidden; }
.sent-region { position:absolute; cursor:pointer; border-radius:2px; transition:background 0.08s; }
.sent-region.src-hi { background:rgba(125,211,252,0.55); }   /* 근거 클릭 시 연하늘색 */
.sent-region.sent-hi { background:rgba(250,204,21,0.45); }   /* 마우스 호버 시 노랑(우선) */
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

/* 페이지 번역 패널 */
.translate-panel { width:min(460px,36vw); display:flex; flex-direction:column; background:#fff;
                   border-left:1px solid #e5e7eb; flex-shrink:0; }
.translate-panel .head { padding:0.85rem 1rem; border-bottom:1px solid #e5e7eb; font-weight:600;
                         font-size:0.92rem; display:flex; justify-content:space-between; align-items:center; background:#fafbff; }
.translate-panel .head .ttl { display:flex; align-items:center; gap:0.4rem; min-width:0; }
.translate-panel .head .tr-page { color:#64748b; font-weight:500; font-size:0.82rem; }
.translate-panel .head button { background:#f1f5f9; border:1px solid #cbd5e1; border-radius:6px;
                                padding:0.2rem 0.5rem; cursor:pointer; font-size:0.9rem; margin-left:0.3rem; line-height:1; }
.translate-panel .head button:hover { background:#e2e8f0; }
.tr-body { flex:1; overflow-y:auto; padding:1.1rem 1.25rem; font-size:0.92rem; line-height:1.75;
           color:#1f2937; white-space:pre-wrap; word-break:break-word; }
.tr-body .tr-status { color:#94a3b8; text-align:center; padding:2rem 0; font-size:0.88rem; }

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
<!-- visualize_screen 디자인 언어 적용 (override layer) -->
<link rel="stylesheet" href="/static/jarvis-theme.css">
<!-- PDF 학습 화면은 가독성을 위해 본문 영역을 라이트 톤으로 되돌린다 (jarvis 다크 테마 override) -->
<style>
/* 패널 사이 공백 = 연한 회색 (시각적 분리) */
.main { background:#e5e7eb !important; }
.viewer { background:#e5e7eb !important; }

/* 좌측 PDF 목록 창 — 흰색 + 검은 글씨, 우측 실선 */
.sidebar { background:#fff !important; color:#1f2937 !important;
           border-left:none !important; border-right:1px solid #cbd5e1 !important; }
.sidebar .head { background:#fff !important; color:#475569 !important; border-bottom:1px solid #e5e7eb !important; }
.sidebar .head h3 { color:#475569 !important; }
.sidebar .pdf-item, .sidebar .pdf-item .name { color:#1f2937 !important; }
.sidebar .pdf-item .meta { color:#64748b !important; }
.sidebar .pdf-item:hover { background:#eef2ff !important; }
.sidebar .pdf-item.active { background:#667eea !important; }
.sidebar .pdf-item.active .name, .sidebar .pdf-item.active .meta { color:#fff !important; }

/* 중앙 뷰어 툴바 — 흰색 */
.viewer-toolbar { background:#fff !important; border-bottom:1px solid #e5e7eb !important; }
.viewer-toolbar .title, .viewer-toolbar .pages, .viewer-toolbar span { color:#1f2937 !important; }
.viewer-toolbar button.active { background:#667eea !important; color:#fff !important; border-color:#667eea !important; }

/* 번역 창 — 흰 바탕 + 검은 글씨, 뷰어와 실선 분리 */
.translate-panel { background:#fff !important; color:#1f2937 !important;
                   border-left:1px solid #cbd5e1 !important; }
.translate-panel .head { background:#fff !important; color:#1f2937 !important; border-bottom:1px solid #e5e7eb !important; }
.translate-panel .head span, .translate-panel .head .ttl { color:#1f2937 !important; }
.translate-panel .head .tr-page { color:#64748b !important; }
.tr-body { background:#fff !important; color:#1f2937 !important; }
.tr-body .tr-status { color:#94a3b8 !important; }
/* 번역 문장 (원문 문장과 1:1) — 동기 강조 대상 */
.tr-body .tr-sent { color:#1f2937 !important; cursor:pointer; border-radius:2px; transition:background 0.08s; }
.tr-body .tr-sent.tr-hi { background:rgba(250,204,21,0.55) !important; }

/* 우측 채팅 창 — 흰색 + 좌측 실선 */
.chat { background:#fff !important; color:#1f2937 !important; border-left:1px solid #cbd5e1 !important; }
.chat .head { background:#fff !important; border-bottom:1px solid #e5e7eb !important; }
.chat .head > span { color:#1f2937 !important; }
.chat .messages { background:#fff !important; }
.msg.bot { background:#f1f5f9 !important; color:#1f2937 !important; border:none !important; }
.msg.user { background:#667eea !important; color:#fff !important; border:none !important; }
.msg.system { background:#fef3c7 !important; color:#78350f !important; border:none !important; }
.chat .input { background:#fff !important; border-top:1px solid #e5e7eb !important; }
.chat .input input { background:#fff !important; color:#1f2937 !important; border:1px solid #cbd5e1 !important; }
.chat .input input::placeholder { color:#94a3b8 !important; }
/* 봇 답변 마크다운 렌더 스타일 (블록 요소라 pre-wrap 해제 + 글자색 강제) */
.msg.bot { white-space:normal !important; }
.chat .msg.bot, .chat .msg.bot * { color:#1f2937 !important; }
.msg.bot > :first-child { margin-top:0 !important; }
.msg.bot > :last-child { margin-bottom:0 !important; }
.msg.bot p { margin:0.45em 0; }
.msg.bot ul, .msg.bot ol { margin:0.4em 0; padding-left:1.35em; }
.msg.bot li { margin:0.12em 0; }
.msg.bot h1, .msg.bot h2, .msg.bot h3, .msg.bot h4 { margin:0.6em 0 0.3em; font-size:1.02em; font-weight:700; line-height:1.3; }
.msg.bot code { background:#eef2f7 !important; padding:0.05em 0.35em; border-radius:4px; font-size:0.9em; }
.msg.bot pre { background:#eef2f7 !important; padding:0.7em 0.9em; border-radius:8px; overflow-x:auto; }
.msg.bot pre code { background:transparent !important; padding:0; }
.msg.bot blockquote { border-left:3px solid #cbd5e1; margin:0.45em 0; padding-left:0.7em; color:#475569 !important; }
.msg.bot table { border-collapse:collapse; margin:0.45em 0; }
.msg.bot th, .msg.bot td { border:1px solid #cbd5e1 !important; padding:0.25em 0.5em; }
.msg.bot a { color:#2563eb !important; text-decoration:underline; }
.msg.bot hr { border:none; border-top:1px solid #e5e7eb; margin:0.6em 0; }
/* 근거(출처) 목록 — 클릭 시 해당 문단으로 이동·강조 */
.msg.sources { align-self:stretch !important; max-width:100% !important; text-align:left !important;
               background:#f8fafc !important; border:1px solid #e2e8f0 !important; white-space:normal !important;
               padding:0.55rem 0.6rem !important; }
.msg.sources .src-title { font-weight:700; font-size:0.78rem; color:#475569 !important; margin-bottom:0.35rem; }
.msg.sources .src-item { display:flex; gap:0.45rem; align-items:baseline; padding:0.32rem 0.45rem;
                         border-radius:8px; cursor:pointer; font-size:0.82rem; }
.msg.sources .src-item:hover { background:#e0f2fe !important; }
.msg.sources .src-page { color:#0369a1 !important; font-weight:700; flex-shrink:0; }
.msg.sources .src-snip { color:#475569 !important; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
/* 드래그 선택 — 다크 테마가 글자색을 흰색으로 바꿔 안 보이던 것을 검은 글씨로 되돌림 */
::selection { background:rgba(125,211,252,0.6) !important; color:#1f2937 !important; }
::-moz-selection { background:rgba(125,211,252,0.6) !important; color:#1f2937 !important; }
</style>
</head>
<body>
<!--__TOPBAR_HTML__-->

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
      <button onclick="toggleTranslate()" id="translateBtn" title="현재 페이지를 한국어로 번역">🌐 자동 번역</button>
      <button onclick="deleteCurrent()" style="background:#fee2e2; border-color:#fca5a5; color:#991b1b;">삭제</button>
    </div>
    <div class="canvas-wrap" id="canvasWrap">
      <div class="empty-state" id="emptyState">
        ← 좌측에서 PDF를 선택하거나 업로드하세요.
      </div>
      <div class="page-container" id="pageContainer" style="display:none">
        <canvas id="pdfCanvas"></canvas>
        <div class="textLayer" id="textLayer"></div>
      </div>
    </div>
  </section>

  <!-- 번역 패널 (토글) -->
  <aside class="translate-panel" id="translatePanel" style="display:none">
    <div class="head">
      <span class="ttl">🌐 페이지 번역 <span class="tr-page" id="trPage"></span></span>
      <div style="flex-shrink:0;">
        <button onclick="retranslate()" title="다시 번역">↻</button>
        <button onclick="toggleTranslate()" title="닫기">×</button>
      </div>
    </div>
    <div class="tr-body" id="trBody">
      <div class="tr-status">PDF 페이지를 번역합니다.</div>
    </div>
  </aside>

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
if (!TOKEN) { location.href = '/chat'; }
/*__TOPBAR_SCRIPT__*/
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
let scale = 1.5;
let rendering = false;
let queuedPage = null;
let layout = null;  // 서버 전처리: 페이지별 문장 사각형(정규화 좌표)
let hiSent = null;  // 현재 강조 중인 문장 id
let translateOn = false;   // 번역 패널 토글 상태
let trCache = {};          // 페이지별 번역 결과 클라이언트 캐시 {page: text}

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
  trCache = {};  // 다른 PDF의 번역 캐시 초기화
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
    // 스캔(이미지) PDF면 OCR 안내 + 실행 버튼 노출 (내용 기반 질문 전제)
    if (meta.scanned && !meta.ocr) {
      document.getElementById('messages').innerHTML =
        '<div class="msg system">이 PDF는 <b>스캔(이미지) 문서</b>라 본문 텍스트가 없습니다.<br>' +
        '<button onclick="runOcr()" id="ocrBtn" style="margin-top:0.4rem;">📄 OCR로 텍스트 추출</button><br>' +
        'OCR 후 내용 기반 질문이 가능합니다.</div>';
    }
  } catch (e) {}

  // PDF.js 로드
  document.getElementById('emptyState').style.display = 'none';
  document.getElementById('pageContainer').style.display = 'inline-block';
  try {
    const url = '/api/pdf/' + pdfId + '/file?token=' + encodeURIComponent(TOKEN);
    pdfDoc = await pdfjsLib.getDocument(url).promise;
    document.getElementById('pageCount').textContent = pdfDoc.numPages;
    // 문장 단위 좌표(서버 전처리) 로드 — 실패해도 뷰어는 동작
    try { layout = await api('/api/pdf/' + pdfId + '/layout'); }
    catch (e) { layout = null; }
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
  // 고DPI 대응: 백킹 해상도는 devicePixelRatio 배율로 키우고 CSS 표시 크기는 그대로 유지
  const outputScale = window.devicePixelRatio || 1;
  canvas.width = Math.floor(viewport.width * outputScale);
  canvas.height = Math.floor(viewport.height * outputScale);
  canvas.style.width = Math.floor(viewport.width) + 'px';
  canvas.style.height = Math.floor(viewport.height) + 'px';
  const transform = outputScale !== 1 ? [outputScale, 0, 0, outputScale, 0, 0] : undefined;
  await page.render({ canvasContext: ctx, viewport, transform }).promise;
  // 캔버스 위에 문장 단위 호버 영역 오버레이 구성
  buildSentenceOverlay(num, viewport);
  rendering = false;
  document.getElementById('pageNum').textContent = num;
  if (translateOn) runTranslate(false, num);  // 번역 패널이 열려 있으면 현재 페이지 번역
  if (queuedPage !== null) {
    const q = queuedPage; queuedPage = null; renderPage(q);
  }
}

// === 문장 단위 호버 오버레이 (서버 전처리 좌표 기반) ===
// 캔버스 위에 글자를 다시 그리지 않고, 문장별 투명 사각형만 얹어 호버 시 노랗게 강조.
function buildSentenceOverlay(num, viewport) {
  const tl = document.getElementById('textLayer');
  tl.innerHTML = '';
  hiSent = null;
  const vw = Math.floor(viewport.width), vh = Math.floor(viewport.height);
  tl.style.width = vw + 'px';
  tl.style.height = vh + 'px';
  if (!layout || !layout.pages || !layout.pages[num - 1]) return;
  const sentences = layout.pages[num - 1].sentences || [];
  const frag = document.createDocumentFragment();
  sentences.forEach((rects, sid) => {
    rects.forEach(r => {
      const d = document.createElement('div');
      d.className = 'sent-region';
      d.dataset.sent = sid;
      d.style.left = (r.x * vw) + 'px';
      d.style.top = (r.y * vh) + 'px';
      d.style.width = (r.w * vw) + 'px';
      d.style.height = (r.h * vh) + 'px';
      frag.appendChild(d);
    });
  });
  tl.appendChild(frag);
}

// 원문(textLayer)과 번역(trBody)을 같은 문장 id로 동시 강조 (양방향)
function highlightSentence(sid) {
  if (sid === hiSent) return;
  clearHighlight();
  hiSent = sid;
  document.querySelectorAll('#textLayer [data-sent="' + sid + '"]')
    .forEach(s => s.classList.add('sent-hi'));
  document.querySelectorAll('#trBody [data-tsent="' + sid + '"]')
    .forEach(s => s.classList.add('tr-hi'));
}
function clearHighlight() {
  if (hiSent === null) return;
  document.querySelectorAll('#textLayer .sent-hi').forEach(s => s.classList.remove('sent-hi'));
  document.querySelectorAll('#trBody .tr-hi').forEach(s => s.classList.remove('tr-hi'));
  hiSent = null;
}

// 이벤트 위임: #textLayer / #trBody 엘리먼트는 유지되고 자식만 교체되므로 리스너는 1회만 등록
(function initSyncHover() {
  const tl = document.getElementById('textLayer');
  tl.addEventListener('mouseover', e => {
    const s = e.target;
    if (s.dataset && s.dataset.sent !== undefined) highlightSentence(s.dataset.sent);
  });
  tl.addEventListener('mouseleave', clearHighlight);

  // 번역 패널 → 원문 역방향 동기 강조
  const tb = document.getElementById('trBody');
  tb.addEventListener('mouseover', e => {
    const s = e.target.closest('.tr-sent');
    if (s && s.dataset.tsent !== undefined) highlightSentence(s.dataset.tsent);
  });
  tb.addEventListener('mouseleave', clearHighlight);
})();

// === 페이지 번역 ===
function toggleTranslate() {
  translateOn = !translateOn;
  document.getElementById('translatePanel').style.display = translateOn ? 'flex' : 'none';
  document.getElementById('translateBtn').classList.toggle('active', translateOn);
  if (translateOn) runTranslate(false, pageNum);
}

async function runTranslate(force, page) {
  if (!currentPdfId || !pdfDoc) return;
  page = page || pageNum;
  document.getElementById('trPage').textContent = page + ' / ' + pdfDoc.numPages;
  if (!force && trCache[page] !== undefined) {
    renderTranslation(page, trCache[page]);
    return;
  }
  document.getElementById('trBody').innerHTML = '<div class="tr-status">번역 중… (수 초 소요)</div>';
  try {
    const d = await api('/api/pdf/' + currentPdfId + '/translate', {
      method: 'POST', body: JSON.stringify({ page: page, lang: 'ko', force: !!force })
    });
    trCache[d.page] = { sentences: d.sentences || null, text: d.text || '' };
    // 응답 도착 시 사용자가 이미 다른 페이지로 이동했다면 덮어쓰지 않음
    if (d.page === pageNum && translateOn) renderTranslation(d.page, trCache[d.page]);
  } catch (e) {
    document.getElementById('trBody').innerHTML =
      '<div class="tr-status">번역 실패: ' + escapeHtml(e.message) + '</div>';
  }
}
function retranslate() { runTranslate(true, pageNum); }

// 번역 결과 렌더. sentences 가 있으면 문장별 span(data-tsent)으로 그려 동기 강조 지원.
function renderTranslation(page, data) {
  const body = document.getElementById('trBody');
  const sents = data && data.sentences;
  if (!sents || !sents.length) {
    // 폴백(정렬 없음) 또는 빈 결과 → 평문 표시
    body.textContent = (data && data.text) || '(번역 결과가 없습니다.)';
    return;
  }
  const lay = (layout && layout.pages && layout.pages[page - 1]) ? layout.pages[page - 1].sentences : null;
  let html = '';
  for (let i = 0; i < sents.length; i++) {
    if (i > 0) html += (lay && isParagraphBreak(lay[i - 1], lay[i])) ? '<br><br>' : ' ';
    html += '<span class="tr-sent" data-tsent="' + i + '">' + escapeHtml(sents[i]) + '</span>';
  }
  body.innerHTML = html;
}

// 원문 레이아웃의 수직 공백으로 단락 경계 추정(가독성용)
function isParagraphBreak(prevRects, curRects) {
  if (!prevRects || !curRects || !prevRects.length || !curRects.length) return false;
  const prevBottom = Math.max.apply(null, prevRects.map(r => r.y + r.h));
  const curTop = Math.min.apply(null, curRects.map(r => r.y));
  const lineH = Math.max.apply(null, curRects.map(r => r.h)) || 0.02;
  return (curTop - prevBottom) > lineH * 1.2;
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
    currentPdfId = null; pdfDoc = null; layout = null; trCache = {};
    document.getElementById('textLayer').innerHTML = '';
    document.getElementById('pageContainer').style.display = 'none';
    document.getElementById('emptyState').style.display = 'flex';
    document.getElementById('viewerToolbar').style.display = 'none';
    document.getElementById('sendBtn').disabled = true;
    document.getElementById('quizBtn').disabled = true;
    // 번역 패널 닫기
    translateOn = false;
    document.getElementById('translatePanel').style.display = 'none';
    document.getElementById('translateBtn').classList.remove('active');
    loadPdfList();
  } catch (e) { alert('삭제 실패: ' + e.message); }
}

// === 채팅 ===
function addMsg(text, role) {
  const el = document.createElement('div');
  el.className = 'msg ' + role;
  // 봇 답변만 마크다운 렌더 (사용자/시스템 메시지는 평문 유지)
  if (role === 'bot' && window.marked) {
    const raw = marked.parse(text || '');
    el.innerHTML = window.DOMPurify ? DOMPurify.sanitize(raw) : raw;
  } else {
    el.textContent = text;
  }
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
    // 근거 — 페이지+문단 스니펫. 클릭하면 뷰어에서 해당 문단으로 이동·강조
    if (d.sources && d.sources.length) {
      addSources(d.sources);
    } else if (d.grounded === false) {
      addMsg('⚠ 이 PDF에서 관련 본문을 찾지 못했습니다.', 'system');
    }
  } catch (e) {
    addMsg('오류: ' + e.message, 'system');
  } finally {
    btn.disabled = false; btn.textContent = '전송';
  }
}

// === 근거(출처) 표시 + 클릭 시 해당 문단으로 이동·강조 ===
function addSources(sources) {
  if (!sources || !sources.length) return;
  const box = document.getElementById('messages');
  const el = document.createElement('div');
  el.className = 'msg system sources';
  let html = '<div class="src-title">📄 근거 (클릭하면 해당 부분으로 이동)</div>';
  sources.forEach(s => {
    // 데이터는 엘리먼트 속성에 보관 → 어느 메시지든 클릭 시 정확히 동작
    const sents = JSON.stringify(s.sents || []);  // 숫자 배열이라 따옴표 없음(속성 안전)
    html += '<div class="src-item" data-page="' + s.page + '" data-sents="' + sents + '" onclick="gotoSourceEl(this)">' +
              '<span class="src-page">p.' + s.page + '</span>' +
              '<span class="src-snip">' + escapeHtml(s.snippet || '') + '…</span>' +
            '</div>';
  });
  el.innerHTML = html;
  box.appendChild(el);
  box.scrollTop = box.scrollHeight;
}

async function gotoSourceEl(elm) {
  const page = parseInt(elm.dataset.page, 10);
  let sents = [];
  try { sents = JSON.parse(elm.dataset.sents || '[]'); } catch (e) {}
  if (!pdfDoc || !page) return;
  clearSourceHi();
  if (page !== pageNum) {
    pageNum = page;
    await renderPage(page);     // 해당 페이지 렌더 + 오버레이 재구성까지 대기
  }
  highlightSourceSents(sents);
}

function highlightSourceSents(sents) {
  const tl = document.getElementById('textLayer');
  if (!tl) return;
  let first = null;
  (sents || []).forEach(i => {
    tl.querySelectorAll('[data-sent="' + i + '"]').forEach(d => {
      d.classList.add('src-hi'); if (!first) first = d;
    });
  });
  if (first) first.scrollIntoView({ behavior: 'smooth', block: 'center' });
}

function clearSourceHi() {
  document.querySelectorAll('#textLayer .src-hi').forEach(d => d.classList.remove('src-hi'));
}

// === OCR (스캔 PDF → 텍스트) ===
async function runOcr() {
  if (!currentPdfId) return;
  const btn = document.getElementById('ocrBtn');
  if (btn) { btn.disabled = true; btn.textContent = 'OCR 처리 중…'; }
  addMsg('OCR 처리 중입니다. 페이지 수에 따라 시간이 걸릴 수 있어요…', 'system');
  try {
    const d = await api('/api/pdf/' + currentPdfId + '/ocr', { method: 'POST', body: '{}' });
    if (d.ok) {
      addMsg('✅ OCR 완료: ' + d.pages + '페이지에서 ' + d.content_chars + '자 추출했습니다. 이제 내용 기반으로 질문하세요.', 'system');
      // 레이아웃 갱신(스캔본은 좌표가 없을 수 있음) — 실패해도 무시
      try { layout = await api('/api/pdf/' + currentPdfId + '/layout'); } catch (e) {}
      trCache = {};
    } else {
      addMsg('OCR 실패: ' + (d.message || '텍스트를 추출하지 못했습니다.'), 'system');
      if (btn) { btn.disabled = false; btn.textContent = '📄 OCR 다시 시도'; }
    }
  } catch (e) {
    addMsg('OCR 오류: ' + e.message, 'system');
    if (btn) { btn.disabled = false; btn.textContent = '📄 OCR 다시 시도'; }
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
    return inject_topbar(_PDF_STUDY_HTML)
