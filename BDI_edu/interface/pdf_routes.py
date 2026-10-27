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

from starlette.concurrency import run_in_threadpool
from fastapi import APIRouter, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel

from config.settings import settings
from . import accounts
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
# 임베딩 코사인 최소 유사도 — 이 미만이면 질문과 무관한 것으로 보고 근거로 쓰지 않음.
# (text-embedding-3-small 측정: 무관 질문 ≤0.20, 관련 질문 ≥0.42 → 0.30이 경계)
RAG_MIN_SCORE = 0.30
QUIZ_PROMPT_FILE = "pdf_quiz_prompt.txt"
QA_PROMPT_FILE = "pdf_qa_prompt.txt"
TRANSLATE_PROMPT_FILE = "pdf_translate_prompt.txt"
MAX_TRANSLATE_CHARS = 12_000  # 페이지 1회 번역에 넣을 최대 원문 문자 수

# --- OCR(스캔 PDF → 텍스트) 파라미터 ---
OCR_MODEL = "gpt-4o-mini"   # 비전 지원 모델
MAX_OCR_PAGES = 30          # 1회 OCR 처리 최대 페이지(비용 안전장치)
OCR_ZOOM = 2.0              # 페이지 렌더링 배율(≈144dpi) — OCR 정확도용
# OCR 엔진 프레이밍 — "텍스트 추출해줘"식 한국어 지시는 gpt-4o-mini가 거부('죄송하지만 …
# 추출할 수 없습니다')하므로, OCR 엔진 역할 + 영어 지시로 거부를 회피한다(실측 검증됨).
OCR_INSTRUCTION = (
    "You are an OCR engine. Transcribe verbatim ALL text visible in this image of the "
    "user's own uploaded study document. Output ONLY the transcribed text, preserving line "
    "breaks; do not summarize, translate, refuse, or add commentary. Korean text stays Korean. "
    "Do not wrap the output in code fences."
)
# 모델이 그래도 거부할 때의 응답 패턴 — 본문으로 오인하지 않도록 빈 페이지 처리한다.
_OCR_REFUSAL = re.compile(
    r"(죄송하지만|텍스트를?\s*추출할\s*수\s*없|i'?m sorry|can'?t (assist|extract|help|process))",
    re.IGNORECASE,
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
    """계정(이메일)이면 users.storage_key, 교재 네임스페이스(tb_shared·tb_book·tb_u_<키>)면 그 이름 그대로.
    예전엔 이메일의 '@'·'.' 만 바꿔, tb_u_alice@x.com 으로 가입하면 이 폴더가 alice 의 개인 기출 폴더와 겹쳐
    목록·파일·삭제가 다 됐다(감사)."""
    d = PDF_ROOT / accounts.storage_dir_name(email)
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
                # 코드펜스 제거
                if txt.startswith("```"):
                    txt = re.sub(r"^```[a-zA-Z]*\n?|\n?```$", "", txt).strip()
                # 모델 거부 응답은 본문이 아니므로 빈 페이지 처리
                if _OCR_REFUSAL.search(txt) and len(txt) < 160:
                    logger.warning(f"OCR 페이지 {i} 모델 거부 추정 — 빈 페이지 처리: {txt[:60]!r}")
                    txt = ""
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


def _locate_quote(pdf_path: Path, pages: List[int], quote: str) -> Optional[Dict[str, Any]]:
    """본문 인용구를 후보 페이지들에서 찾아 {page, snippet, sents} 반환(실패 시 None).

    인용구가 여러 문장을 포함하거나(문장⊂인용), 한 문장의 일부일 때(인용⊂문장) 모두 처리.
    """
    if not quote or not quote.strip():
        return None
    sent_map = _sentences_for_pages(pdf_path, {p for p in pages if p})
    qn = _norm_for_match(quote)
    if not qn:
        return None
    best: Optional[Tuple[int, List[int]]] = None
    for page, sents in sent_map.items():
        idxs = _locate_chunk_sentences(quote, sents)            # 문장 ⊂ 인용
        if not idxs:                                            # 인용 ⊂ 문장
            idxs = [i for i, st in enumerate(sents)
                    if _norm_for_match(st) and qn in _norm_for_match(st)]
        if idxs and (best is None or len(idxs) > len(best[1])):
            best = (page, idxs)
    if not best:
        return None
    page, idxs = best
    return {"page": page, "snippet": sent_map[page][idxs[0]].strip()[:90], "sents": idxs}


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


def _build_vector_store(email: str, pdf_id: str, text: str,
                        extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """extra 는 색인에 같이 적을 값(예: 교재 슬라이스의 원본 서명 source_sig)."""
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
    if extra:
        store.update(extra)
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


def build_multi_pdf_context(
    email: str,
    pdf_ids: List[str],
    query: str,
    per_pdf_top_k: int = RAG_TOP_K,
    char_limit: int = RAG_CONTEXT_CHAR_LIMIT,
) -> Tuple[str, List[Dict[str, Any]]]:
    """튜터 채팅에서 체크된 여러 PDF를 한 번에 검색해 LLM용 컨텍스트와 인용 메타를 반환.

    PDF 학습 화면의 단일-PDF RAG(`_rag_search`)를 그대로 재사용하되, 여러 PDF의 결과를
    통합 점수순으로 병합하고 글자수 예산 내로 자른다.

    반환:
      context_text: 프롬프트에 넣을 "[참고 PDF 자료]" 블록 (관련 청크 없으면 "")
      citations:    [{"pdf_id","title","page","score"}...] — 참고 푸터/뱃지용 (PDF·페이지 중복 제거)
    """
    if not pdf_ids or not (query or "").strip():
        return "", []

    all_hits: List[Dict[str, Any]] = []
    for pdf_id in pdf_ids:
        try:
            paths = _pdf_paths(email, pdf_id)
        except HTTPException:
            logger.warning(f"[RAG] 튜터 참조: 잘못된 pdf_id 무시 ({pdf_id})")
            continue
        if not paths["txt"].exists():
            continue
        store = _load_vector_store(email, pdf_id)
        if not store:
            store = _build_vector_store(email, pdf_id, paths["txt"].read_text(encoding="utf-8"))
        if not store.get("chunks"):
            continue
        title = _load_meta(paths["meta"]).get("title", "(제목 없음)")
        emb = bool(store.get("has_embeddings"))
        for h in _rag_search(email, pdf_id, query, top_k=per_pdf_top_k):
            # ask 엔드포인트와 동일한 유사도 게이트 적용
            if (emb and h["score"] >= RAG_MIN_SCORE) or (not emb and h["score"] > 0):
                all_hits.append({**h, "pdf_id": pdf_id, "title": title})

    if not all_hits:
        logger.info(f"[RAG] 튜터 다중 PDF 검색: pdfs={len(pdf_ids)} → 관련 청크 없음")
        return "", []

    # 전체 PDF 통합 점수순 정렬 후 글자수 예산 내로 컷
    all_hits.sort(key=lambda x: x["score"], reverse=True)
    buf: List[str] = []
    citations: List[Dict[str, Any]] = []
    seen = set()
    total = 0
    for h in all_hits:
        block = f"[{h['title']} · p.{h['page']}]\n{h['text'].strip()}"
        if total + len(block) > char_limit:
            break
        buf.append(block)
        total += len(block)
        key = (h["pdf_id"], h["page"])
        if key not in seen:
            seen.add(key)
            citations.append({
                "pdf_id": h["pdf_id"], "title": h["title"],
                "page": h["page"], "score": h["score"],
            })

    context_text = "[참고 PDF 자료]\n" + "\n\n---\n\n".join(buf)
    logger.info(
        f"[RAG] 튜터 다중 PDF 검색: pdfs={len(pdf_ids)}, hits={len(all_hits)}, "
        f"used_blocks={len(buf)}, chars={total}"
    )
    return context_text, citations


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
        "각 문항에 정답 근거 설명(explanation, 페이지 (p.X) 포함), "
        "근거가 된 본문 문장을 그대로 복사한 source_quote, "
        "정답을 직접 드러내지 않는 한 줄 hint 를 넣으세요.\n"
        '반드시 JSON {"questions":[{"question":..., "choices":[...], '
        '"answer_index":0, "explanation":..., "source_quote":"본문 원문 문장", "hint":"한 줄 힌트"}]} 로 응답하세요.'
    )


# ---------------------------------------------------------------------------
# 사용자 컨텍스트 수집 (개인 DB 기반)
# ---------------------------------------------------------------------------
def _student_db(email: str) -> Path:
    return accounts.student_db_path(email)   # users.storage_key(accounts)


def _user_context_snippet(email: str, intention: str = "pdf_study") -> str:
    """최근 숙련도 + **같은 갈래(intention)의** 최근 대화. 갈래를 거르지 않아 PDF A 답변에 PDF B·튜터·기출 대화가
    섞였다 — 대화를 intention 으로 나눈다는 설계에 어긋났다(감사)."""
    db = _student_db(email)
    if not db.exists():
        return ""
    try:
        conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            recent = conn.execute(
                "SELECT question, answer FROM conversations WHERE intention = ? ORDER BY id DESC LIMIT 5",
                (intention,)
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
    # 파싱·레이아웃·임베딩(수십 초)은 스레드에서 — async 핸들러에서 그대로 돌리면 그동안 이벤트 루프가 멈춰
    # 다른 사용자의 /ask 와 EDU 화면 전체가 멈췄다(감사).
    return await run_in_threadpool(_ingest_pdf, email, pdf_id, paths, data, file.filename, title)


def _ingest_pdf(email: str, pdf_id: str, paths: Dict[str, Any], data: bytes,
                filename: str, title: str) -> Dict[str, Any]:
    """업로드한 PDF 를 저장하고 본문·좌표·검색 색인을 만든다(막는 일 — 스레드에서 부른다)."""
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
    }
    _save_meta(paths["meta"], meta)
    if is_scanned:
        logger.warning(f"[{email}] 스캔(이미지) PDF로 추정 — 본문 {content_chars}자만 추출됨. 내용 기반 Q&A 제한.")
    logger.info(
        f"[{email}] PDF 업로드: {filename} ({len(data)//1024}KB, {page_count}p, "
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
    # 내 PDF 삭제는 읽기 전용 모드에서도 허용 (사용자 본인 자료 정리)
    email = _require_email(authorization)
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
    "아래 [검색된 PDF 청크]를 1차 근거로 삼아 한국어로 답하세요. "
    "청크에 답이 있으면 근거와 함께 (p.숫자)로 표기해 설명하세요. "
    "청크가 질문 주제와 관련은 있으나 세부가 부족하면, 청크를 바탕으로 자연스럽게 설명하고 부족한 부분만 일반 지식으로 보완하되 "
    "'PDF에서 찾지 못했습니다' 같은 문구로 시작하지 마세요. "
    "청크가 '(질문과 직접 관련된 내용을 PDF에서 찾지 못했습니다.)'로 표시된 경우에만 PDF에 없음을 한 문장으로 알린 뒤 일반 지식으로 답하세요. "
    "답변 마지막 줄에 실제 근거로 쓴 페이지를 [[USED: p.1, p.3]] 형식으로, 청크를 근거로 쓰지 않았으면 [[USED: none]] 으로 표기하세요(시스템 처리용, 사용자 비표시)."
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
    # 유사도 게이트: 임베딩이면 RAG_MIN_SCORE 이상, 키워드면 점수>0 인 것만 '관련 근거'로 채택
    emb = bool(store.get("has_embeddings"))
    relevant = [h for h in hits if h["score"] >= RAG_MIN_SCORE] if emb else [h for h in hits if h["score"] > 0]
    rag_context = _format_rag_context(relevant)
    used_pages = [h["page"] for h in relevant]
    logger.info(
        f"[RAG] ask retrieval: hits={len(hits)}, relevant={len(relevant)} "
        f"(gate={'>=%.2f' % RAG_MIN_SCORE if emb else '>0'}), pages={used_pages}, "
        f"top_score={max((h['score'] for h in hits), default=0):.3f}"
    )

    user_ctx = _user_context_snippet(email)
    kb_ctx = _kb_context_snippet(question)

    if rag_context:
        pdf_block = f"[검색된 PDF 청크 (top {len(relevant)})]\n{rag_context}"
    else:
        # 질문과 관련된 본문이 없음 — 일반 지식으로 얼버무리지 않도록 명시(근거도 달지 않음)
        pdf_block = "[검색된 PDF 청크]\n(질문과 직접 관련된 내용을 PDF에서 찾지 못했습니다.)"

    prompt = (
        f"[PDF 제목]\n{meta.get('title','(제목 없음)')}\n"
        f"[PDF 페이지 수]\n{meta.get('pages','?')}\n\n"
        f"{pdf_block}\n\n"
        f"{('[학습자 맥락]\n' + user_ctx + chr(10) + chr(10)) if user_ctx else ''}"
        f"{(kb_ctx + chr(10) + chr(10)) if kb_ctx else ''}"
        f"[사용자 질문]\n{question}\n\n"
        "위 규칙에 따라 답하고, 마지막 줄에 [[USED: ...]] 표기를 반드시 넣으세요."
    )
    logger.debug(f"[RAG] ask prompt chars={len(prompt)}")

    llm = _get_llm()
    answer = llm.ask_with_fallback(prompt, system=_load_qa_system_prompt())

    # LLM이 실제 근거로 사용한 페이지([[USED: ...]])를 파싱 → 의미상 무관한(단어만 겹친) 청크는 근거에서 제외
    used_pages_llm = None  # None = 표기 없음(폴백: 임베딩 게이트 결과 유지)
    m = re.search(r"\[\[?\s*USED\s*:\s*([^\]]*)\]\]?", answer, re.IGNORECASE)
    if m:
        inside = m.group(1)
        answer = re.sub(r"\s*\[\[?\s*USED\s*:[^\]]*\]\]?\s*$", "", answer, flags=re.IGNORECASE).strip()
        if re.search(r"none|없음|없음\.?", inside, re.IGNORECASE) or not re.search(r"\d", inside):
            used_pages_llm = set()
        else:
            used_pages_llm = {int(x) for x in re.findall(r"\d+", inside)}
    _save_conversation(email, question, answer, topic=meta.get("title", "PDF 학습"))

    # 근거를 페이지+문단(문장 인덱스)으로 구체화 — 관련 청크(relevant)만, 클릭 시 해당 문단으로 이동·강조
    sent_map = _sentences_for_pages(paths["pdf"], {h["page"] for h in relevant if h.get("page")})
    sources = []
    for h in relevant:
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

    # LLM이 근거로 사용했다고 표기한 페이지만 남김 (표기 없으면 임베딩 게이트 결과 그대로)
    if used_pages_llm is not None:
        sources = [s for s in sources if s["page"] in used_pages_llm]
    grounded = bool(sources)
    logger.info(f"[RAG] ask grounding: used_pages_llm={used_pages_llm}, final_sources={len(sources)}")

    return {
        "question": question,
        "answer": answer,
        "pdf_title": meta.get("title"),
        "sources": sources,
        "grounded": grounded,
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

    n = max(1, min(body.num_questions, 15))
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

    # 문항별 출처: LLM이 제시한 본문 인용구(source_quote)를 실제 페이지·문장 위치로 매핑
    for q in questions:
        if not isinstance(q, dict):
            continue
        loc = _locate_quote(paths["pdf"], pages, str(q.get("source_quote") or ""))
        q["source"] = loc  # {page, snippet, sents} 또는 None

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
    # OCR(스캔 PDF→텍스트)은 읽기 전용 모드에서도 허용 (내용 기반 학습을 위해 필요)
    email = _require_email(authorization)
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
/* 카테고리 탭 + 패널 (대화/퀴즈/…) — 카테고리 추가 시 .chat-tab + .chat-pane 1쌍만 늘리면 됨 */
.chat-tabs { display:flex; border-bottom:1px solid #e5e7eb; background:#fafbff; flex-shrink:0; }
.chat-tab { flex:1; padding:0.8rem 0.4rem; background:transparent; border:none; border-bottom:2px solid transparent;
            cursor:pointer; font-size:0.88rem; font-weight:600; color:#64748b; }
.chat-tab:hover { background:#f1f5f9; }
.chat-tab.active { color:#667eea; border-bottom-color:#667eea; }
.chat-pane { flex:1; display:none; flex-direction:column; min-height:0; }
.chat-pane.active { display:flex; }
.quiz-pane-body { flex:1; overflow-y:auto; padding:1rem; }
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

/* 퀴즈 (대화 패널의 퀴즈 카테고리에 렌더) */
.quiz-q { border:1px solid #e5e7eb; border-radius:10px; padding:1rem; margin-bottom:1rem; }
.quiz-q .qtext { font-weight:600; margin-bottom:0.75rem; }
.quiz-q .choice { display:block; padding:0.55rem 0.8rem; border:1px solid #cbd5e1; border-radius:8px;
                  margin-bottom:0.4rem; cursor:pointer; font-size:0.9rem; }
.quiz-q .choice:hover { background:#eef2ff; }
.quiz-q .choice.correct { background:#d1fae5; border-color:#10b981; }
.quiz-q .choice.wrong { background:#fee2e2; border-color:#ef4444; }
.quiz-q .expl { margin-top:0.6rem; font-size:0.82rem; color:#64748b; padding:0.55rem; background:#f8fafc; border-radius:6px; display:none; }
.quiz-q .expl.show { display:block; }
</style>
<!-- visualize_screen 디자인 언어 적용 (override layer) -->
<link rel="stylesheet" href="/static/mivis-theme.css">
<link rel="stylesheet" href="/static/topbar-unify.css">
<!-- PDF 학습 화면은 가독성을 위해 본문 영역을 라이트 톤으로 되돌린다 (mivis 다크 테마 override) -->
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
.chat-tabs { background:#fafbff !important; border-bottom:1px solid #e5e7eb !important; }
.chat-tab { background:transparent !important; color:#64748b !important; border:none !important;
            border-bottom:2px solid transparent !important; border-radius:0 !important; font-weight:600 !important;
            letter-spacing:0 !important; }
.chat-tab:hover { background:#f1f5f9 !important; color:#475569 !important; }
.chat-tab.active { color:#667eea !important; border-bottom:2px solid #667eea !important; }
.quiz-pane-body { background:#fff !important; border:none !important; border-radius:0 !important; color:#1f2937 !important; }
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
/* === 퀴즈 (대화 패널 카테고리) 라이트 톤 + 설정 패널 + 결과/출처 === */
/* .quiz-* 클래스는 다크 테마 [class*="quiz"] 가 어두운 글래스 배경을 입히므로 라이트로 되돌림 */
.quiz-setup { background:transparent !important; border:none !important; box-shadow:none !important; color:#1f2937 !important; }
.quiz-q { background:#fff !important; border:1px solid #e5e7eb !important; color:#1f2937 !important; }
.quiz-q .qtext { color:#1f2937 !important; }
.quiz-q .choice { background:#fff !important; border:1px solid #cbd5e1 !important; color:#1f2937 !important; }
.quiz-q .choice:hover { background:#eef2ff !important; }
.quiz-q .choice.correct { background:#d1fae5 !important; border-color:#10b981 !important; color:#065f46 !important; }
.quiz-q .choice.wrong { background:#fee2e2 !important; border-color:#ef4444 !important; color:#991b1b !important; }
.quiz-q .expl { background:#f8fafc !important; color:#475569 !important; }
/* 힌트: 작은 토글 버튼 + 접이식 영역 */
.quiz-q .hint-btn { display:inline-block; margin-top:0.5rem; background:#fff7ed !important; color:#9a3412 !important;
                    border:1px solid #fed7aa !important; border-radius:14px !important; padding:0.22rem 0.7rem !important;
                    font-size:0.74rem !important; font-weight:600 !important; cursor:pointer; letter-spacing:0 !important; }
.quiz-q .hint-btn:hover { background:#ffedd5 !important; }
.quiz-q .hint-box { display:none; margin-top:0.5rem; font-size:0.82rem; color:#7c2d12 !important;
                    background:#fff7ed !important; border:1px solid #fed7aa; border-radius:8px; padding:0.55rem 0.7rem; }
.quiz-q .hint-box.show { display:block; }
.quiz-setup .qs-label { font-weight:700; font-size:0.85rem; color:#475569 !important; margin:1rem 0 0.5rem; }
.quiz-setup .qs-pills { display:flex; gap:0.5rem; flex-wrap:wrap; }
.quiz-setup .qs-pill { background:#ececef !important; color:#1f2937 !important; border:none !important;
                       border-radius:18px !important; padding:0.5rem 1.15rem !important; cursor:pointer;
                       font-size:0.9rem !important; font-weight:600 !important; letter-spacing:0 !important; }
.quiz-setup .qs-pill.active { background:#1f2430 !important; color:#fff !important; }
.quiz-setup .qs-generate { display:block; width:100%; margin-top:1.6rem !important; background:#5b5680 !important;
                           color:#fff !important; border:none !important; border-radius:10px !important; padding:0.85rem !important;
                           font-size:0.95rem !important; font-weight:700 !important; cursor:pointer; letter-spacing:0 !important; }
.quiz-setup .qs-generate:hover { background:#4a4569 !important; }
.quiz-setup .qs-prompt-link { display:block; text-align:center; margin-top:0.9rem; font-size:0.78rem;
                              color:#667eea !important; text-decoration:none; }
.quiz-setup .qs-prompt-link:hover { text-decoration:underline; }
.qs-newquiz { display:block; width:100%; margin:0.2rem 0 1rem; background:#eef2ff !important; color:#3730a3 !important;
              border:1px solid #c7d2fe !important; border-radius:10px !important; padding:0.6rem !important;
              font-weight:700 !important; cursor:pointer; letter-spacing:0 !important; }
.qs-newquiz:hover { background:#e0e7ff !important; }
.quiz-score { background:#eef2ff !important; color:#3730a3 !important; border:none !important; border-radius:10px;
              padding:0.7rem 0.9rem; font-weight:700; margin-bottom:1rem; text-align:center; }
.quiz-q .qsrc { margin-top:0.5rem; font-size:0.8rem; display:none; color:#475569 !important; }
.quiz-q .qsrc.show { display:block; }
.quiz-q .qsrc .src-link { color:#0369a1 !important; cursor:pointer; text-decoration:underline; }
.quiz-q .qsrc .src-link:hover { color:#075985 !important; }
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

  <!-- 우측: PDF 학습 패널 (탭으로 카테고리 전환) -->
  <aside class="chat">
    <!-- 카테고리 탭 — 이후 새 카테고리는 여기에 .chat-tab 1개 + 아래 .chat-pane 1개만 추가하면 됨 -->
    <div class="chat-tabs" id="chatTabs">
      <button class="chat-tab active" data-tab="chat" onclick="switchTab('chat')">💬 대화</button>
      <button class="chat-tab" data-tab="quiz" onclick="switchTab('quiz')">📝 퀴즈</button>
    </div>

    <!-- 대화 카테고리 -->
    <div class="chat-pane active" data-pane="chat">
      <div class="messages" id="messages">
        <div class="msg system">PDF를 선택한 뒤 질문을 입력하세요.</div>
      </div>
      <div class="input">
        <input type="text" id="chatInput" placeholder="PDF 내용에 대해 질문하세요..." onkeydown="if(event.key==='Enter')sendChat()"/>
        <button id="sendBtn" onclick="sendChat()" disabled>전송</button>
      </div>
    </div>

    <!-- 퀴즈 카테고리 (모달 대신 같은 패널 재활용) -->
    <div class="chat-pane" data-pane="quiz">
      <div class="quiz-pane-body" id="quizBody"></div>
    </div>
  </aside>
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
  document.getElementById('messages').innerHTML =
    '<div class="msg system">PDF가 로드됐습니다. 내용에 대해 질문하세요.</div>';
  showQuizSetup();  // 퀴즈 패널을 새 PDF 기준 설정 화면으로 초기화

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
    quizState = null;
    showQuizSetup();  // 퀴즈 패널 초기화('먼저 PDF 선택' 안내)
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

// === 카테고리 탭 (대화 / 퀴즈 / …) ===
// 새 카테고리 추가: HTML에 .chat-tab + .chat-pane 1쌍 추가하고, 진입 시 초기화가 필요하면 TAB_HOOKS에 등록.
const TAB_HOOKS = { quiz: onQuizTabShow };
function switchTab(tab) {
  document.querySelectorAll('.chat-tab').forEach(t => t.classList.toggle('active', t.dataset.tab === tab));
  document.querySelectorAll('.chat-pane').forEach(p => p.classList.toggle('active', p.dataset.pane === tab));
  if (TAB_HOOKS[tab]) TAB_HOOKS[tab]();
}
function onQuizTabShow() {
  // 진행 중인 퀴즈가 없으면 설정 화면 표시
  if (!quizState) showQuizSetup();
}

// === 퀴즈 ===
let quizState = null;  // {questions, answered, correct}

// 퀴즈 설정 화면(문제 수/난이도/생성)을 퀴즈 패널에 렌더
function showQuizSetup() {
  quizState = null;
  const body = document.getElementById('quizBody');
  if (!currentPdfId) {
    body.innerHTML = '<p style="text-align:center; color:#94a3b8; padding:2rem 0;">먼저 좌측에서 PDF를 선택하세요.</p>';
    return;
  }
  body.innerHTML =
    '<div class="quiz-setup">' +
      '<div class="qs-label">문제 수</div>' +
      '<div class="qs-pills" id="qsCount">' +
        '<button class="qs-pill active" data-v="5" onclick="selectQsPill(this)">5</button>' +
        '<button class="qs-pill" data-v="10" onclick="selectQsPill(this)">10</button>' +
        '<button class="qs-pill" data-v="15" onclick="selectQsPill(this)">15</button>' +
      '</div>' +
      '<div class="qs-label">난이도</div>' +
      '<div class="qs-pills" id="qsDiff">' +
        '<button class="qs-pill active" data-v="easy" onclick="selectQsPill(this)">쉬움</button>' +
        '<button class="qs-pill" data-v="hard" onclick="selectQsPill(this)">어려움</button>' +
      '</div>' +
      '<button class="qs-generate" onclick="generateQuiz()">퀴즈 생성</button>' +
      '<a href="/admin/prompts?file=pdf_quiz_prompt.txt" class="qs-prompt-link" title="퀴즈 생성 프롬프트 편집">⚙ 프롬프트 편집</a>' +
    '</div>';
}

function selectQsPill(btn) {
  btn.parentNode.querySelectorAll('.qs-pill').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
}
function qsValue(groupId) {
  const a = document.querySelector('#' + groupId + ' .qs-pill.active');
  return a ? a.dataset.v : null;
}

async function generateQuiz() {
  const num = parseInt(qsValue('qsCount') || '5', 10);
  const diff = qsValue('qsDiff') || 'easy';
  document.getElementById('quizBody').innerHTML = '<p style="text-align:center; color:#94a3b8">생성 중… (10~20초)</p>';
  try {
    const d = await api('/api/pdf/' + currentPdfId + '/quiz', {
      method:'POST', body: JSON.stringify({ num_questions: num, difficulty: diff })
    });
    renderQuiz(d.questions || []);
  } catch (e) {
    document.getElementById('quizBody').innerHTML = '<p style="color:#dc2626">생성 실패: ' + escapeHtml(e.message) + '</p>';
  }
}

function renderQuiz(questions) {
  if (!questions.length) {
    document.getElementById('quizBody').innerHTML = '<p style="color:#94a3b8">퀴즈를 생성하지 못했습니다. 다시 시도해 주세요.</p>';
    return;
  }
  quizState = { questions: questions, answered: 0, correct: 0 };
  const html = questions.map((q, i) => {
    const choices = (q.choices || []).map((c, j) =>
      '<div class="choice" data-q="' + i + '" data-c="' + j + '" onclick="pickChoice(' + i + ',' + j + ',' + (parseInt(q.answer_index, 10) || 0) + ')">' + (j+1) + '. ' + escapeHtml(c) + '</div>'
    ).join('');
    let srcHtml = '';
    if (q.source && q.source.page) {
      const sents = JSON.stringify(q.source.sents || []);
      srcHtml = '<div class="qsrc" id="qsrc-' + i + '">📄 출처: ' +
        '<span class="src-link" data-page="' + q.source.page + '" data-sents="' + sents + '" onclick="quizSourceClick(this)">' +
        'p.' + q.source.page + ' · ' + escapeHtml(q.source.snippet || '') + '…</span></div>';
    }
    let hintHtml = '';
    if (q.hint) {
      hintHtml = '<button class="hint-btn" onclick="toggleHint(' + i + ')">💡 힌트</button>' +
                 '<div class="hint-box" id="hint-' + i + '">' + escapeHtml(q.hint) + '</div>';
    }
    return '<div class="quiz-q">' +
      '<div class="qtext">Q' + (i+1) + '. ' + escapeHtml(q.question) + '</div>' +
      choices +
      hintHtml +
      '<div class="expl" id="expl-' + i + '">💡 ' + escapeHtml(q.explanation || '') + '</div>' +
      srcHtml +
    '</div>';
  }).join('');
  document.getElementById('quizBody').innerHTML = '<div id="quizScore"></div>' + html;
}

// 힌트 토글 (다시 누르면 접힘)
function toggleHint(i) {
  const box = document.getElementById('hint-' + i);
  if (box) box.classList.toggle('show');
}

function pickChoice(qi, ci, correct) {
  if (!quizState || quizState.questions[qi]._done) return;
  quizState.questions[qi]._done = true;
  document.querySelectorAll('[data-q="'+qi+'"]').forEach(el => {
    const c = parseInt(el.dataset.c);
    if (c === correct) el.classList.add('correct');
    if (c === ci && ci !== correct) el.classList.add('wrong');
    el.style.pointerEvents = 'none';
  });
  quizState.answered++;
  if (ci === correct) quizState.correct++;
  // 모든 문제를 다 풀면 설명·출처 공개 + 점수
  if (quizState.answered === quizState.questions.length) revealAll();
}

function revealAll() {
  quizState.questions.forEach((q, i) => {
    const ex = document.getElementById('expl-' + i); if (ex) ex.classList.add('show');
    const sr = document.getElementById('qsrc-' + i); if (sr) sr.classList.add('show');
  });
  const total = quizState.questions.length;
  const sc = document.getElementById('quizScore');
  if (sc) sc.innerHTML =
    '<div class="quiz-score">결과: ' + total + '문제 중 ' + quizState.correct + '개 정답</div>' +
    '<button class="qs-newquiz" onclick="showQuizSetup()">↻ 새 퀴즈 만들기</button>';
}

// 퀴즈 출처 클릭 → (모달 아님) 가운데 PDF 뷰어에서 해당 문단으로 이동·강조 (gotoSourceEl 재사용)
function quizSourceClick(elm) { gotoSourceEl(elm); }

loadPdfList();
</script>
</body>
</html>"""


@router.get("/pdf-study", response_class=HTMLResponse)
def pdf_study_page() -> str:
    return inject_topbar(_PDF_STUDY_HTML)
