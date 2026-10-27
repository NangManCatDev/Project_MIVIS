"""main/features/pdf_study.py — 로컬 PDF 학습 도구 (BDI_edu `pdf-study` 이식본).

파일 탐색기에서 PDF 를 열면 뷰어 옆(캐릭터 몫이던 --char-w 칼럼)에 학습 도구가 붙는다.
도구는 넷이다 — 본문 근거 Q&A · 퀴즈 · 페이지 번역 · 스캔본 OCR.

BDI_edu 와 다른 점 둘.

1) 저기는 **업로드된 문서**를 다루고 여기는 **사용자 디스크의 파일을 그 자리에서** 다룬다.
   그래서 원본을 복사해 오지 않는다. 경로+mtime+크기로 만든 doc_id 를 열쇠로 파생물
   (추출 텍스트·임베딩·번역·페이지 이미지)만 %APPDATA%/MIVIS/pdf_study/<doc_id>/ 에
   캐시한다. 원본은 열고 닫을 뿐 쓰지 않는다. mtime 이 바뀌면 doc_id 가 바뀌므로 파일을
   고쳐도 옛 캐시가 새 내용 행세를 하지 못한다.

2) 저기는 pdf.js 가 캔버스에 그리고 서버 좌표를 얹었는데, 여기는 PyMuPDF 가 페이지를
   PNG 로 굽고 렌더러가 <img> 로 띄운 뒤 같은 좌표를 얹는다. CDN 을 못 쓰는 오프라인
   데스크톱 앱이라 그렇고, 문장 강조는 어차피 pdf.js 텍스트 레이어가 아니라 서버 좌표에서
   나오므로(BDI_edu 도 텍스트 레이어를 걷어냈다) 잃는 것이 없다.
"""
from __future__ import annotations

import array
import hashlib
import json
import logging
import math
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..core.state_paths import state_dir

logger = logging.getLogger(__name__)

# ── RAG / 생성 파라미터 (BDI_edu pdf_routes.py 와 같은 값) ────────────────────
EMBED_MODEL = "text-embedding-3-small"
CHUNK_SIZE = 800
CHUNK_OVERLAP = 150
RAG_TOP_K = 5
RAG_CONTEXT_CHAR_LIMIT = 6000
# 임베딩 코사인 최소 유사도 — 이 미만이면 질문과 무관한 것으로 보고 근거로 쓰지 않는다.
# (text-embedding-3-small 실측: 무관 질문 ≤0.20, 관련 질문 ≥0.42 → 0.30 이 경계)
RAG_MIN_SCORE = 0.30
# 임베딩 요청 1회당 입력 수. BDI_edu 는 전체를 한 번에 보내는데, 수백 페이지짜리 책이면
# 요청 토큰 상한을 넘겨 통째로 실패한다. 100개 × 약 250토큰 = 25k 로 잘라 보낸다.
EMBED_BATCH = 100
MAX_CHUNKS = 4000               # 임베딩 비용 상한 (약 100만 자)
MAX_TRANSLATE_CHARS = 12_000

# ── OCR(스캔 PDF → 텍스트) ──────────────────────────────────────────────────
OCR_MODEL = "gpt-4o-mini"       # 비전 지원 모델
MAX_OCR_PAGES = 30              # 1회 OCR 처리 최대 페이지(비용 안전장치)
OCR_ZOOM = 2.0                  # 페이지 렌더링 배율(≈144dpi) — OCR 정확도용
# OCR 엔진 프레이밍 — "텍스트 추출해줘"식 한국어 지시는 gpt-4o-mini 가 거부('죄송하지만 …
# 추출할 수 없습니다')하므로, OCR 엔진 역할 + 영어 지시로 거부를 회피한다(BDI_edu 실측 검증).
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

# ── 페이지 이미지 캐시 ──────────────────────────────────────────────────────
PAGE_CACHE_LIMIT = 300          # 문서당 보관할 렌더 이미지 수(넘으면 오래된 것부터 삭제)
MIN_ZOOM, MAX_ZOOM = 0.5, 3.0

# 문장 끝 감지: 마침표/물음표/느낌표/말줄임 (+ 닫는 따옴표·괄호 허용). 한국어 "~다."도 포함.
_SENT_END = re.compile(r"""[.!?。！？…]["'’”)\]]?$""")
# 약어/소수점 등으로 인한 과분할 방지(끝이 이런 토큰이면 문장 끝으로 보지 않음)
_NOT_SENT_END = re.compile(
    r"(?:^[A-Za-z]\.$)|(?:\d\.$)|(?:^(?:e\.g|i\.e|cf|vs|Fig|Eq|No|pp|et al)\.$)", re.IGNORECASE
)


class PdfStudyError(Exception):
    """사용자에게 그대로 보여 줄 만한 실패(키 없음·본문 없음 등)."""


# ═══════════════════════════════════════════════════════════════════════════
# 프롬프트 (BDI_edu system_prompt/*.txt 이식)
# ═══════════════════════════════════════════════════════════════════════════
QA_SYSTEM = """당신은 사용자가 열어 둔 PDF 를 함께 읽는 한국어 학습 도우미입니다.
아래 [검색된 PDF 청크]를 1차 근거로 삼아 사용자 질문에 한국어로 답하세요.

[규칙]
1) 청크에 답이 있으면 그 내용을 근거로 설명하고, 관련 페이지를 (p.숫자)로 표기하세요.
2) 청크가 질문 주제와 관련은 있으나 세부 정의·설명이 부족하면, 청크 내용을 바탕으로 자연스럽게 설명하고 부족한 부분만 일반 지식으로 보완하세요. 이 경우 "PDF에서 찾지 못했습니다" 같은 문구로 시작하지 마세요.
3) 청크가 "(질문과 직접 관련된 내용을 PDF에서 찾지 못했습니다.)"로 표시된 경우에만, PDF에 해당 내용이 없음을 한 문장으로 짧게 알린 뒤 일반 지식으로 답하세요.
4) 한국어로 답하고, 필요하면 목록·예시를 사용하세요.
5) 추측이나 지어낸 사실, 청크에 없는 페이지 번호를 쓰지 마세요.
6) 답변의 "가장 마지막 줄"에, 실제로 근거로 사용한 청크의 페이지를 [[USED: p.1, p.3]] 형식으로 표기하세요.
   청크 내용이 질문과 무관해서 일반 지식으로만 답했다면 반드시 [[USED: none]] 으로 표기하세요.
   (단어가 겹쳐도 의미가 다르면 none 입니다.) 이 표기는 시스템이 처리하며 사용자에게는 보이지 않습니다."""

QUIZ_SYSTEM = (
    "당신은 PDF 내용을 바탕으로 퀴즈를 출제하는 튜터입니다. "
    "반드시 JSON만 출력하세요. 다른 설명·마크다운 블록을 쓰지 마세요."
)

QUIZ_TEMPLATE = """당신은 PDF 문서를 기반으로 한국어 퀴즈를 출제하는 학습 튜터입니다.
반드시 아래 JSON 스키마로만 응답하세요. 다른 설명·마크다운 코드 블록을 쓰지 마세요.
모든 문항·선택지·해설은 PDF 청크 안의 내용만 근거로 해야 하며, 없는 사실을 지어내면 안 됩니다.

[PDF 제목]
<<TITLE>>

[검색된 PDF 핵심 청크]
<<CONTEXT>>

[요구사항]
- 문항 수: <<N>>
- 난이도: <<DIFFICULTY>>
- 각 문항은 4지선다로, 정답은 정확히 1개입니다.
- explanation: 정답인 이유를 청크 근거로 설명하고, 페이지 번호를 "(p.숫자)" 형태로 포함하세요.
- source_quote: 그 문항의 정답 근거가 되는 본문 문장을 청크에서 "그대로(원문 그대로, 한 문장)" 복사해 넣으세요. 요약·번역·변형 금지.
- hint: 정답을 직접 말하지 않고 풀이 방향만 알려주는 한 줄 힌트(한국어). 정답 선택지를 그대로 노출하지 마세요.

[응답 스키마]
{
  "questions": [
    {
      "question": "...",
      "choices": ["A", "B", "C", "D"],
      "answer_index": 0,
      "explanation": "정답 근거 설명 (p.X)",
      "source_quote": "청크에서 그대로 복사한 근거 문장",
      "hint": "정답을 직접 드러내지 않는 한 줄 힌트"
    }
  ]
}"""

TRANSLATE_SENTENCES_SYSTEM = (
    "당신은 전문 번역가입니다. 입력으로 문서 한 페이지의 문장들이 번호와 함께 주어집니다. "
    "각 문장을 자연스러운 한국어로 번역하세요. "
    "반드시 JSON 배열만 출력하며, 배열 길이는 입력 문장 수와 정확히 같고 순서도 동일해야 합니다. "
    "문장을 합치거나 나누지 마세요. 다른 설명·마크다운은 출력하지 마세요."
)

TRANSLATE_PAGE_SYSTEM = (
    "당신은 전문 번역가입니다. 주어진 문서 페이지를 자연스러운 한국어로 번역하세요. "
    "단락 구조를 유지하고(단락은 빈 줄로 구분), 표제·항목도 번역하세요. "
    "원문에 없는 내용을 추가하거나 요약하지 말고, 번역문만 출력하세요. "
    "수식·코드·고유명사(인명/기관/약어)는 무리하게 바꾸지 말고 맥락에 맞게 처리하세요."
)


# ═══════════════════════════════════════════════════════════════════════════
# 순수 함수 — PDF 텍스트·문장·청크
# ═══════════════════════════════════════════════════════════════════════════
def _content_chars(text: str) -> int:
    """페이지 마커·공백을 제외한 실제 본문 글자 수 (스캔본 감지용)."""
    return len(re.sub(r"\s", "", re.sub(r"\[페이지 \d+\]", "", text or "")))


def _extract_text(pdf_path: Path) -> Tuple[str, int]:
    """페이지별 텍스트 추출. PyMuPDF 우선, pypdf 폴백. (text, page_count) 반환.

    하이라이트/번역과 같은 PyMuPDF 소스를 써서 Q&A 근거를 화면과 일치시킨다.
    두 추출 결과 중 본문 글자 수가 더 많은 쪽을 채택한다.
    """
    candidates: List[Tuple[str, int]] = []
    try:
        import fitz  # PyMuPDF
        doc = fitz.open(str(pdf_path))
        try:
            pages = [f"[페이지 {i}]\n{doc[i - 1].get_text() or ''}"
                     for i in range(1, doc.page_count + 1)]
            candidates.append(("\n\n".join(pages), doc.page_count))
        finally:
            doc.close()
    except Exception as e:
        logger.warning("PyMuPDF 텍스트 추출 실패: %s", e)

    try:
        from pypdf import PdfReader
        reader = PdfReader(str(pdf_path))
        pages = []
        for i, pg in enumerate(reader.pages, start=1):
            try:
                pages.append(f"[페이지 {i}]\n{pg.extract_text() or ''}")
            except Exception:
                pages.append(f"[페이지 {i}]\n")
        candidates.append(("\n\n".join(pages), len(reader.pages)))
    except Exception as e:
        logger.debug("pypdf 텍스트 추출 실패: %s", e)

    if not candidates:
        raise PdfStudyError("PDF 를 읽을 수 없습니다.")
    return max(candidates, key=lambda c: _content_chars(c[0]))


def _segment_page_sentences(page) -> List[Dict[str, Any]]:
    """한 PyMuPDF 페이지를 '문장 단위'로 분할.

    각 문장 = {"text": 원문, "rects": [줄 단위 정규화 사각형 {x,y,w,h}]}.
    좌표(하이라이트)와 텍스트(번역)가 같은 인덱스를 갖도록 단일 함수로 통일한다.
    """
    pw = float(page.rect.width) or 1.0
    ph = float(page.rect.height) or 1.0
    # (x0, y0, x1, y1, word, block_no, line_no, word_no) — 좌상단 원점, 포인트 단위
    words = page.get_text("words")
    words.sort(key=lambda w: (w[5], w[6], w[7]))   # 읽기 순서(블록→줄→단어)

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
        # (블록,줄) 단위 사각형 병합 후 정규화 — 한 문장이 여러 줄에 걸치면 줄마다 하나씩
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
            {"x": round(r[0] / pw, 5), "y": round(r[1] / ph, 5),
             "w": round((r[2] - r[0]) / pw, 5), "h": round((r[3] - r[1]) / ph, 5)}
            for r in lines.values()
        ]
        if rects:
            out.append({"text": " ".join(str(w[4]) for w in sw), "rects": rects})
    return out


def _norm_for_match(s: str) -> str:
    """매칭용 정규화: 공백·하이픈(줄바꿈 분철 포함) 제거 후 소문자."""
    return re.sub(r"[\s­\-]+", "", (s or "").lower())


def _locate_chunk_sentences(chunk_text: str, page_sentences: List[str], min_len: int = 8) -> List[int]:
    """청크 텍스트가 포함하는 문장 인덱스 목록(하이라이트 대상)."""
    chunk_norm = _norm_for_match(chunk_text)
    if not chunk_norm:
        return []
    matched: List[int] = []
    for i, st in enumerate(page_sentences):
        sn = _norm_for_match(st)
        if len(sn) >= min_len and sn in chunk_norm:
            matched.append(i)
    return matched


def _split_pages(text: str) -> List[Tuple[int, str]]:
    """_extract_text 결과를 (page_no, content) 리스트로 분리."""
    out: List[Tuple[int, str]] = []
    parts = re.split(r"\n?\[페이지 (\d+)\]\n?", text)
    i = 1
    while i < len(parts):
        try:
            page_no = int(parts[i])
        except ValueError:
            page_no = 0
        out.append((page_no, (parts[i + 1] if i + 1 < len(parts) else "").strip()))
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
    for page_no, body in _split_pages(text):
        for piece in _chunk_text(body):
            if not piece.strip():
                continue
            chunks.append({"id": len(chunks), "page": page_no, "text": piece})
            if len(chunks) >= MAX_CHUNKS:
                logger.warning("[pdf] 청크 상한 %d 도달 — 이후 본문은 검색 대상에서 빠진다", MAX_CHUNKS)
                return chunks
    return chunks


def _cosine(a: List[float], b: List[float]) -> float:
    s = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return 0.0 if (na == 0 or nb == 0) else s / (na * nb)


def _cosine_many(raw: bytes, dim: int, query: List[float]) -> Optional[List[float]]:
    """float32 행렬(raw) 전체와 query 의 코사인 유사도. 실패하면 None.

    numpy 가 있으면 행렬 한 번으로 끝낸다. 파이썬 루프로 하면 4000청크 × 1536차원이
    질문 한 번에 600만 번 곱셈이라 눈에 띄게 느리다. 없으면 array 로 같은 계산을 한다 —
    numpy 는 requirements 에 있지만 이 모듈 하나 때문에 필수로 만들 이유는 없다.
    """
    if dim <= 0 or not query:
        return None
    try:
        import numpy as np
        m = np.frombuffer(raw, dtype=np.float32).reshape(-1, dim)
        q = np.asarray(query, dtype=np.float32)
        qn = float(np.linalg.norm(q))
        mn = np.linalg.norm(m, axis=1)
        if qn == 0:
            return None
        mn[mn == 0] = 1.0                       # 0 벡터는 0 점 — 나눗셈만 막는다
        return ((m @ q) / (mn * qn)).tolist()
    except ImportError:
        pass
    except Exception as e:
        logger.warning("[pdf] 유사도 계산 실패: %s", e)
        return None
    try:
        a = array.array("f")
        a.frombytes(raw)
        return [_cosine(a[i:i + dim].tolist(), query) for i in range(0, len(a), dim)]
    except Exception as e:
        logger.warning("[pdf] 유사도 계산 실패(폴백): %s", e)
        return None


def _keyword_score(query: str, text: str) -> float:
    q_tokens = [t for t in re.split(r"\s+", query.strip()) if len(t) >= 2]
    if not q_tokens:
        return 0.0
    txt = text.lower()
    hits = sum(txt.count(t.lower()) for t in q_tokens)
    return hits / max(1, len(text) / 500)


def _format_rag_context(hits: List[Dict[str, Any]], char_limit: int = RAG_CONTEXT_CHAR_LIMIT) -> str:
    buf: List[str] = []
    total = 0
    for h in hits:
        block = "[p.%s · score=%s]\n%s" % (h["page"], h["score"], h["text"].strip())
        if total + len(block) > char_limit:
            break
        buf.append(block)
        total += len(block)
    return "\n\n---\n\n".join(buf)


def _extract_json(raw: str, opener: str) -> Any:
    """LLM 응답에서 첫 JSON 블록만 뽑아 파싱. opener 는 '{' 또는 '['."""
    closer = "}" if opener == "{" else "]"
    m = re.search(re.escape(opener) + r"[\s\S]*" + re.escape(closer), raw or "")
    if not m:
        raise ValueError("JSON 블록 탐지 실패")
    return json.loads(m.group(0))


# ═══════════════════════════════════════════════════════════════════════════
# 엔진
# ═══════════════════════════════════════════════════════════════════════════
class PdfStudy:
    """열려 있는 로컬 PDF 들의 파생물을 캐시하고 학습 도구를 제공한다.

    config 는 **함수로** 받는다 — 설정 탭에서 API 키/모델을 바꾸면 다음 호출부터 바로
    반영되어야 하는데, 값을 붙잡아 두면 앱을 다시 켜야 하기 때문이다.
    """

    def __init__(self, config_getter: Callable[[], Dict[str, Any]],
                 cache_root: Optional[Path] = None):
        self._config_getter = config_getter
        self._root = Path(cache_root) if cache_root else (state_dir() / "pdf_study")
        try:
            self._root.mkdir(parents=True, exist_ok=True)
        except Exception as e:
            logger.warning("PDF 학습 캐시 폴더 생성 실패(%s): %s", self._root, e)
        self._docs: Dict[str, Dict[str, Any]] = {}          # doc_id → {path, meta}
        self._sents: Dict[str, Dict[int, List[Dict[str, Any]]]] = {}   # doc_id → {page: 문장들}
        self._locks: Dict[str, threading.Lock] = {}
        self._lock_guard = threading.Lock()
        self._client = None
        self._client_key = ""

    # ── 설정 / OpenAI ───────────────────────────────────────────────────────
    def _cfg(self) -> Dict[str, Any]:
        try:
            return self._config_getter() or {}
        except Exception:
            return {}

    def _llm_cfg(self) -> Dict[str, Any]:
        return self._cfg().get("llm") or {}

    def _api_key(self) -> str:
        """OpenAI 전용 기능(임베딩·OCR·이 도구의 답변)이 쓰는 키 — service_check._openai_key 와 같은 규칙.

        Anthropic 키(sk-ant-)는 OpenAI 에 못 쓴다. 예전엔 provider 와 상관없이 llm.api_key 를 그대로
        OpenAI 로 보내, Anthropic 키가 OpenAI 서버의 Authorization 헤더로 나갔다(감사).
        """
        key = str(self._llm_cfg().get("api_key") or "").strip()
        if not key or key.startswith("sk-ant-"):
            key = str(os.getenv("OPENAI_API_KEY") or "").strip()
        return key

    def _model(self) -> str:
        """생성용 모델. provider 가 openai 가 아니면 이 도구만 OpenAI 기본값을 쓴다.

        임베딩(text-embedding-3-small)과 OCR(비전)이 OpenAI 전용이라, 여기서 provider 를
        갈아타면 근거 검색과 답변이 서로 다른 문서를 보게 된다.
        """
        llm = self._llm_cfg()
        if str(llm.get("provider") or "openai").lower() == "openai":
            return str(llm.get("model") or "gpt-4o")
        return "gpt-4o"

    def _openai(self):
        key = self._api_key()
        if not key:
            return None
        if self._client is not None and self._client_key == key:
            return self._client
        try:
            from openai import OpenAI
            self._client = OpenAI(api_key=key)
            self._client_key = key
            return self._client
        except Exception as e:
            logger.error("[pdf] OpenAI 클라이언트 생성 실패: %s", e)
            return None

    def _require_openai(self):
        c = self._openai()
        if c is None:
            raise PdfStudyError("OpenAI API 키가 없습니다. 설정 탭에서 키를 넣어 주세요.")
        return c

    def _chat(self, system: str, user: str, max_tokens: int = 1600,
              temperature: float = 0.4, model: Optional[str] = None) -> str:
        client = self._require_openai()
        resp = client.chat.completions.create(
            model=model or self._model(),
            messages=[{"role": "system", "content": system},
                      {"role": "user", "content": user}],
            temperature=temperature,
            max_tokens=max_tokens,
        )
        return (resp.choices[0].message.content or "").strip()

    # ── 문서 식별 / 캐시 경로 ───────────────────────────────────────────────
    @staticmethod
    def _doc_id(path: Path) -> str:
        st = path.stat()
        raw = "%s|%s|%s" % (str(path.resolve()).lower(), st.st_mtime_ns, st.st_size)
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]

    def _dir(self, doc_id: str) -> Path:
        d = self._root / doc_id
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _lock(self, doc_id: str) -> threading.Lock:
        with self._lock_guard:
            if doc_id not in self._locks:
                self._locks[doc_id] = threading.Lock()
            return self._locks[doc_id]

    def _entry(self, doc_id: str) -> Dict[str, Any]:
        e = self._docs.get(doc_id)
        if not e:
            raise PdfStudyError("문서가 열려 있지 않습니다. PDF 탭을 다시 열어 주세요.")
        if not e["path"].is_file():
            raise PdfStudyError("원본 PDF 를 찾을 수 없습니다: %s" % e["path"])
        return e

    def _save_meta(self, doc_id: str, meta: Dict[str, Any]) -> None:
        try:
            (self._dir(doc_id) / "meta.json").write_text(
                json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as e:
            logger.warning("[pdf] meta 저장 실패: %s", e)

    def _text(self, doc_id: str) -> str:
        try:
            return (self._dir(doc_id) / "text.txt").read_text(encoding="utf-8")
        except Exception:
            return ""

    # ── 문장 분할 (메모리 캐시) ─────────────────────────────────────────────
    def _page_sents(self, doc_id: str, pages: List[int]) -> Dict[int, List[Dict[str, Any]]]:
        """요청한 페이지들의 문장 분할 결과. 캐시에 없는 페이지만 PDF 를 한 번 열어 채운다.

        BDI_edu 는 문서 전체 레이아웃을 업로드 시점에 통째로 구워 뒀는데, 여기서는 사용자가
        방금 클릭한 파일이라 500쪽짜리면 첫 화면이 몇 초씩 늦어진다. 그래서 페이지 단위다.
        """
        cache = self._sents.setdefault(doc_id, {})
        missing = [p for p in pages if p and p not in cache]
        if missing:
            entry = self._entry(doc_id)
            try:
                import fitz
                doc = fitz.open(str(entry["path"]))
                try:
                    for p in missing:
                        cache[p] = (_segment_page_sentences(doc[p - 1])
                                    if 1 <= p <= doc.page_count else [])
                finally:
                    doc.close()
            except Exception as e:
                logger.warning("[pdf] 문장 분할 실패(p=%s): %s", missing, e)
                for p in missing:
                    cache.setdefault(p, [])
        return {p: cache.get(p, []) for p in pages}

    def _sent_texts(self, doc_id: str, pages: List[int]) -> Dict[int, List[str]]:
        return {p: [s["text"] for s in segs]
                for p, segs in self._page_sents(doc_id, pages).items()}

    def _locate_quote(self, doc_id: str, pages: List[int], quote: str) -> Optional[Dict[str, Any]]:
        """본문 인용구를 후보 페이지들에서 찾아 {page, snippet, sents} 반환(실패 시 None).

        인용구가 여러 문장을 포함하거나(문장⊂인용), 한 문장의 일부일 때(인용⊂문장) 모두 처리.
        """
        if not (quote or "").strip():
            return None
        sent_map = self._sent_texts(doc_id, sorted({p for p in pages if p}))
        qn = _norm_for_match(quote)
        if not qn:
            return None
        best: Optional[Tuple[int, List[int]]] = None
        for page, sents in sent_map.items():
            idxs = _locate_chunk_sentences(quote, sents)             # 문장 ⊂ 인용
            if not idxs:                                            # 인용 ⊂ 문장
                idxs = [i for i, st in enumerate(sents)
                        if _norm_for_match(st) and qn in _norm_for_match(st)]
            if idxs and (best is None or len(idxs) > len(best[1])):
                best = (page, idxs)
        if not best:
            return None
        page, idxs = best
        return {"page": page, "snippet": sent_map[page][idxs[0]].strip()[:90], "sents": idxs}

    # ═══════════════════════════════════════════════════════════════════════
    # 공개 API — 전부 dict 를 돌려주고 예외를 밖으로 내보내지 않는다
    # ═══════════════════════════════════════════════════════════════════════
    def open_doc(self, path: str) -> Dict[str, Any]:
        """PDF 를 학습 대상으로 등록하고 메타를 돌려준다.

        임베딩은 여기서 하지 않는다 — 열어 보기만 한 문서에까지 비용을 물리지 않으려고
        벡터스토어는 첫 질문/퀴즈 때 만든다.
        """
        try:
            p = Path(str(path)).expanduser()
            if not p.is_file():
                return {"ok": False, "error": "파일을 찾을 수 없습니다: %s" % path}
            doc_id = self._doc_id(p)
            with self._lock(doc_id):
                d = self._dir(doc_id)
                meta_path = d / "meta.json"
                meta: Dict[str, Any] = {}
                if meta_path.exists() and (d / "text.txt").exists():
                    try:
                        meta = json.loads(meta_path.read_text(encoding="utf-8"))
                        # 쓰다 만 meta(빌드 도중 강제 종료 등)를 반쯤 믿으면 그 문서는
                        # 캐시를 손으로 지울 때까지 영영 안 열린다. 필수 키가 없으면 새로 만든다.
                        if not all(k in meta for k in ("doc_id", "title", "pages")):
                            meta = {}
                    except Exception:
                        meta = {}
                if not meta:
                    text, pages = _extract_text(p)
                    (d / "text.txt").write_text(text, encoding="utf-8")
                    content = _content_chars(text)
                    meta = {
                        "doc_id": doc_id,
                        "path": str(p),
                        "title": p.stem,
                        "pages": pages,
                        "char_count": len(text),
                        "content_chars": content,
                        # 페이지당 본문 40자 미만이면 스캔(이미지) 문서로 본다
                        "scanned": content < max(40, pages * 40),
                        "ocr": False,
                        "built_at": datetime.now(timezone.utc).isoformat(),
                    }
                    self._save_meta(doc_id, meta)
                meta["path"] = str(p)
                self._docs[doc_id] = {"path": p, "meta": meta}
            return {"ok": True, "doc_id": meta["doc_id"], "title": meta["title"],
                    "pages": meta["pages"], "content_chars": meta["content_chars"],
                    "scanned": meta["scanned"], "ocr": meta["ocr"]}
        except PdfStudyError as e:
            return {"ok": False, "error": str(e)}
        except Exception as e:
            logger.error("[pdf] open 실패: %s", e, exc_info=True)
            return {"ok": False, "error": str(e)}

    def page(self, doc_id: str, page: int = 1, zoom: float = 1.5,
             dpr: float = 1.0) -> Dict[str, Any]:
        """페이지를 PNG 로 굽고(캐시) 경로 + 표시 크기 + 문장 사각형을 돌려준다.

        렌더러는 <img src="file://…"> 로 띄우고 같은 좌표계(0~1 정규화)의 사각형을 위에 얹는다.
        """
        try:
            entry = self._entry(doc_id)
            total = int(entry["meta"].get("pages") or 0)
            page = max(1, min(int(page), total or 1))
            zoom = max(MIN_ZOOM, min(float(zoom or 1.5), MAX_ZOOM))
            dpr = max(1.0, min(float(dpr or 1.0), 3.0))

            d = self._dir(doc_id) / "pages"
            d.mkdir(parents=True, exist_ok=True)
            png = d / ("p%d@%.2fx%.2f.png" % (page, zoom, dpr))

            import fitz
            doc = fitz.open(str(entry["path"]))
            try:
                pg = doc[page - 1]
                # CSS 표시 크기는 zoom 만, 실제 픽셀은 dpr 까지 곱해 굽는다(고DPI 대응).
                width = int(round(pg.rect.width * zoom))
                height = int(round(pg.rect.height * zoom))
                if not png.exists():
                    pix = pg.get_pixmap(matrix=fitz.Matrix(zoom * dpr, zoom * dpr))
                    png.write_bytes(pix.tobytes("png"))
            finally:
                doc.close()

            self._prune_pages(d)
            sents = self._page_sents(doc_id, [page])[page]
            return {"ok": True, "page": page, "pages": total, "image": str(png),
                    "width": width, "height": height, "zoom": zoom,
                    "sentences": [s["rects"] for s in sents]}
        except PdfStudyError as e:
            return {"ok": False, "error": str(e)}
        except Exception as e:
            logger.error("[pdf] page 렌더 실패: %s", e, exc_info=True)
            return {"ok": False, "error": str(e)}

    @staticmethod
    def _prune_pages(pages_dir: Path) -> None:
        """렌더 캐시가 불어나면 오래된 것부터 지운다(줌을 여러 번 바꾸면 금방 쌓인다)."""
        try:
            files = sorted(pages_dir.glob("*.png"), key=lambda f: f.stat().st_mtime)
            for f in files[:-PAGE_CACHE_LIMIT]:
                f.unlink(missing_ok=True)
        except Exception:
            pass

    # ── RAG ────────────────────────────────────────────────────────────────
    def _embed(self, texts: List[str]) -> Optional[List[List[float]]]:
        """OpenAI 임베딩(배치 분할). 키 없음/실패 시 None → 호출부가 키워드 검색으로 폴백."""
        if not texts:
            return []
        client = self._openai()
        if client is None:
            logger.warning("[pdf] API 키 없음 — 임베딩 생략, 키워드 검색으로 폴백")
            return None
        out: List[List[float]] = []
        try:
            for i in range(0, len(texts), EMBED_BATCH):
                resp = client.embeddings.create(model=EMBED_MODEL, input=texts[i:i + EMBED_BATCH])
                out.extend(d.embedding for d in resp.data)
            return out
        except Exception as e:
            logger.error("[pdf] 임베딩 실패: %s", e)
            return None

    def _vec_path(self, doc_id: str) -> Path:
        return self._dir(doc_id) / "vec.json"

    def _vec_bin(self, doc_id: str) -> Path:
        """임베딩 본체. JSON 옆에 float32 이진으로 따로 둔다.

        JSON 에 실수를 그대로 적으면 1536차원 하나가 26KB 다(실측). 상한인 4000청크
        문서면 vec.json 만 105MB 가 되고, 질문할 때마다 그걸 통째로 파싱한다.
        같은 값이 float32 이진으로는 6KB — 76% 가 소수점 표기였던 셈이다.
        """
        return self._dir(doc_id) / "vec.f32"

    @staticmethod
    def _pack(vectors: List[List[float]]) -> bytes:
        a = array.array("f")
        for v in vectors:
            a.extend(v)
        return a.tobytes()

    def _write_vectors(self, doc_id: str, vectors: List[List[float]]) -> None:
        try:
            self._vec_bin(doc_id).write_bytes(self._pack(vectors))
        except Exception as e:
            logger.warning("[pdf] 임베딩 저장 실패: %s", e)

    def _read_vectors(self, doc_id: str, count: int) -> Optional[Tuple[bytes, int]]:
        """`(raw, dim)` — 없거나 청크 수와 안 맞으면 None.

        차원을 파일에 적지 않는다. 청크 수는 vec.json 이 알고, 길이가 그 배수가
        아니면 어차피 못 믿을 파일이라 헤더를 둬도 할 일이 같다.
        """
        p = self._vec_bin(doc_id)
        if count <= 0 or not p.exists():
            return None
        try:
            raw = p.read_bytes()
        except Exception:
            return None
        n_floats = len(raw) // 4
        if not n_floats or n_floats % count:
            logger.warning("[pdf] 임베딩 파일이 청크 수와 안 맞는다(무시): doc=%s", doc_id)
            return None
        return raw, n_floats // count

    def _build_store(self, doc_id: str) -> Dict[str, Any]:
        chunks = _build_chunks(self._text(doc_id))
        vectors = self._embed([c["text"] for c in chunks]) if chunks else []
        has_emb = vectors is not None
        store = {
            "doc_id": doc_id,
            "model": EMBED_MODEL if has_emb else "keyword",
            "has_embeddings": has_emb,
            "chunks": chunks,
            "dim": (len(vectors[0]) if has_emb and vectors else 0),
            "built_at": datetime.now(timezone.utc).isoformat(),
        }
        if has_emb and vectors:
            self._write_vectors(doc_id, vectors)
        try:
            self._vec_path(doc_id).write_text(json.dumps(store, ensure_ascii=False), encoding="utf-8")
        except Exception as e:
            logger.warning("[pdf] 벡터스토어 저장 실패: %s", e)
        logger.info("[pdf] 벡터스토어 빌드: doc=%s chunks=%d embeddings=%s",
                    doc_id, len(chunks), "on" if has_emb else "off(keyword)")
        return store

    def _migrate_inline(self, doc_id: str, store: Dict[str, Any]) -> Dict[str, Any]:
        """옛 형식(vec.json 안에 vectors) → float32 파일로 옮긴다.

        **다시 임베딩하지 않는다.** 값은 이미 여기 있고, 재임베딩은 돈이 든다.
        """
        vectors = store.pop("vectors", None)
        if not vectors:
            return store
        store["dim"] = len(vectors[0])
        self._write_vectors(doc_id, vectors)
        try:
            self._vec_path(doc_id).write_text(json.dumps(store, ensure_ascii=False), encoding="utf-8")
            logger.info("[pdf] 옛 벡터스토어를 float32 로 옮김: doc=%s chunks=%d",
                        doc_id, len(vectors))
        except Exception as e:
            logger.warning("[pdf] 벡터스토어 이전 저장 실패: %s", e)
        return store

    # 키워드로 굳은 저장소를 임베딩으로 다시 만들어 보는 간격(초) — 키가 틀렸으면 매 질문마다 401 을 사지 않게.
    EMBED_RETRY_SEC = 600

    def _stale_keyword(self, doc_id: str, store: Dict[str, Any]) -> bool:
        """임베딩 없이 저장됐는데 지금은 키가 있다 — 다시 만들 때다(간격을 두고).

        예전엔 키 없이 첫 질문을 하거나 네트워크가 잠깐 끊기면 has_embeddings:false 가 영구히 남아,
        키를 넣어도 그 PDF 는 파일이 바뀌기 전까지 키워드 검색만 했다(감사).
        """
        if store.get("has_embeddings") or not store.get("chunks") or not self._api_key():
            return False
        tried = getattr(self, "_embed_retry", None)
        if tried is None:
            tried = self._embed_retry = {}
        now = time.time()
        if now - tried.get(doc_id, 0) < self.EMBED_RETRY_SEC:
            return False
        tried[doc_id] = now
        return True

    def _store(self, doc_id: str) -> Dict[str, Any]:
        p = self._vec_path(doc_id)
        if p.exists():
            try:
                store = self._migrate_inline(doc_id, json.loads(p.read_text(encoding="utf-8")))
                if not self._stale_keyword(doc_id, store):
                    return store
            except Exception as e:
                logger.warning("[pdf] 벡터스토어 로드 실패(재빌드): %s", e)
        with self._lock(doc_id):
            if p.exists():          # 기다리는 동안 다른 스레드가 만들어 뒀을 수 있다
                try:
                    store = self._migrate_inline(doc_id, json.loads(p.read_text(encoding="utf-8")))
                    if store.get("has_embeddings") or not self._api_key():
                        return store
                except Exception:
                    pass
            return self._build_store(doc_id)

    def _search(self, doc_id: str, query: str,
                top_k: int = RAG_TOP_K) -> Tuple[List[Dict[str, Any]], bool]:
        """(상위 청크, 임베딩으로 검색했는지) 반환. 임베딩 실패 시 키워드 점수로 폴백."""
        store = self._store(doc_id)
        chunks = store.get("chunks") or []
        if not chunks:
            return [], bool(store.get("has_embeddings"))

        scored: List[Tuple[float, Dict[str, Any]]] = []
        embedded = False
        if store.get("has_embeddings"):
            packed = self._read_vectors(doc_id, len(chunks))
            qv = self._embed([query]) if packed else None
            if packed and qv:
                sims = _cosine_many(packed[0], packed[1], qv[0])
                if sims is not None:
                    scored = list(zip(sims, chunks))
                    embedded = True
            if not embedded:
                logger.warning("[pdf] 임베딩 검색 불가(파일 없음/질의 실패) → 키워드 폴백")
        if not scored:
            scored = [(_keyword_score(query, ch["text"]), ch) for ch in chunks]
        scored.sort(key=lambda x: x[0], reverse=True)
        return [{"score": round(s, 4), **ch} for s, ch in scored[:top_k]], embedded

    # ── 도구 1: 대화(Q&A) ──────────────────────────────────────────────────
    def ask(self, doc_id: str, question: str) -> Dict[str, Any]:
        try:
            meta = self._entry(doc_id)["meta"]
            question = (question or "").strip()
            if not question:
                return {"ok": False, "error": "질문이 비어 있습니다."}

            if not self._store(doc_id).get("chunks"):
                return {"ok": True, "sources": [], "grounded": False, "answer":
                        "이 PDF 에서는 본문 텍스트를 찾지 못했습니다. 스캔(이미지)으로 만들어진 "
                        "PDF 로 보입니다. 내용 기반으로 답하려면 OCR 이 필요합니다."}

            hits, embedded = self._search(doc_id, question)
            # 유사도 게이트: 임베딩이면 RAG_MIN_SCORE 이상, 키워드면 점수>0 인 것만 근거로 채택
            relevant = ([h for h in hits if h["score"] >= RAG_MIN_SCORE] if embedded
                        else [h for h in hits if h["score"] > 0])
            rag_context = _format_rag_context(relevant)
            logger.info("[pdf] ask: hits=%d relevant=%d pages=%s",
                        len(hits), len(relevant), [h["page"] for h in relevant])

            if rag_context:
                pdf_block = "[검색된 PDF 청크 (top %d)]\n%s" % (len(relevant), rag_context)
            else:
                # 관련 본문이 없음 — 일반 지식으로 얼버무리지 않도록 명시(근거도 달지 않는다)
                pdf_block = "[검색된 PDF 청크]\n(질문과 직접 관련된 내용을 PDF에서 찾지 못했습니다.)"

            prompt = (
                "[PDF 제목]\n%s\n[PDF 페이지 수]\n%s\n\n%s\n\n[사용자 질문]\n%s\n\n"
                "위 규칙에 따라 답하고, 마지막 줄에 [[USED: ...]] 표기를 반드시 넣으세요."
                % (meta.get("title", "(제목 없음)"), meta.get("pages", "?"), pdf_block, question)
            )
            answer = self._chat(QA_SYSTEM, prompt, max_tokens=1600, temperature=0.4)

            # LLM 이 실제 근거로 쓴 페이지([[USED: ...]])를 파싱 — 단어만 겹친 청크를 근거에서 뺀다.
            # None = 표기 없음(폴백: 임베딩 게이트 결과 유지)
            used: Optional[set] = None
            m = re.search(r"\[\[?\s*USED\s*:\s*([^\]]*)\]\]?", answer, re.IGNORECASE)
            if m:
                inside = m.group(1)
                answer = re.sub(r"\s*\[\[?\s*USED\s*:[^\]]*\]\]?\s*$", "", answer,
                                flags=re.IGNORECASE).strip()
                if re.search(r"none|없음", inside, re.IGNORECASE) or not re.search(r"\d", inside):
                    used = set()
                else:
                    used = {int(x) for x in re.findall(r"\d+", inside)}

            # 근거를 페이지+문장 인덱스로 구체화 — 클릭하면 뷰어가 그 문단으로 이동·강조한다
            sent_map = self._sent_texts(
                doc_id, sorted({h["page"] for h in relevant if h.get("page")}))
            sources = []
            for h in relevant:
                page_sents = sent_map.get(h.get("page"), [])
                sents = _locate_chunk_sentences(h.get("text", ""), page_sents)
                snippet = (page_sents[sents[0]].strip() if sents
                           else re.sub(r"\s+", " ", h.get("text", "").strip()))
                sources.append({"page": h.get("page"), "score": h["score"],
                                "snippet": snippet[:90], "sents": sents})
            if used is not None:
                sources = [s for s in sources if s["page"] in used]

            return {"ok": True, "answer": answer, "sources": sources, "grounded": bool(sources)}
        except PdfStudyError as e:
            return {"ok": False, "error": str(e)}
        except Exception as e:
            logger.error("[pdf] ask 실패: %s", e, exc_info=True)
            return {"ok": False, "error": str(e)}

    # ── 도구 2: 퀴즈 ───────────────────────────────────────────────────────
    def _quiz_context(self, doc_id: str, n: int) -> Tuple[str, List[int]]:
        """퀴즈용 청크 샘플링. 문서 전반을 커버하도록 대표 질의 여러 개로 검색."""
        seeds = ["핵심 개념", "중요 사건", "인물과 배경", "원인과 결과", "정의와 특징"]
        store = self._store(doc_id)
        seen: Dict[int, Dict[str, Any]] = {}
        if store.get("has_embeddings"):
            for q in seeds:
                for h in self._search(doc_id, q, top_k=3)[0]:
                    seen.setdefault(h["id"], h)
        for ch in store.get("chunks", []):       # 부족하면 앞쪽 청크로 채운다
            if len(seen) >= max(8, n * 3):
                break
            seen.setdefault(ch["id"], {"score": 0.0, **ch})
        hits = list(seen.values())[: max(8, n * 3)]
        pages = sorted({h["page"] for h in hits})
        logger.info("[pdf] quiz 컨텍스트: chunks=%d pages=%s", len(hits), pages)
        return _format_rag_context(hits, char_limit=RAG_CONTEXT_CHAR_LIMIT * 2), pages

    def quiz(self, doc_id: str, num_questions: int = 5,
             difficulty: str = "easy") -> Dict[str, Any]:
        try:
            meta = self._entry(doc_id)["meta"]
            n = max(1, min(int(num_questions or 5), 15))
            difficulty = difficulty if difficulty in {"easy", "medium", "hard"} else "medium"

            context, pages = self._quiz_context(doc_id, n)
            if not context:
                return {"ok": False, "error":
                        "본문 텍스트가 없어 퀴즈를 만들 수 없습니다. "
                        "스캔 PDF 라면 대화 탭에서 OCR 을 먼저 실행하세요."}

            prompt = (QUIZ_TEMPLATE
                      .replace("<<N>>", str(n))
                      .replace("<<DIFFICULTY>>", difficulty)
                      .replace("<<TITLE>>", str(meta.get("title", "")))
                      .replace("<<CONTEXT>>", context))
            raw = self._chat(QUIZ_SYSTEM, prompt, max_tokens=4000, temperature=0.6)
            try:
                data = _extract_json(raw, "{")
                questions = data.get("questions") or []
                if not isinstance(questions, list):
                    questions = []
            except Exception as e:
                logger.warning("[pdf] 퀴즈 파싱 실패: %s; raw=%.200s", e, raw)
                questions = []

            # 문항별 출처: LLM 이 제시한 인용구(source_quote)를 실제 페이지·문장 위치로 매핑
            for q in questions:
                if isinstance(q, dict):
                    q["source"] = self._locate_quote(doc_id, pages,
                                                     str(q.get("source_quote") or ""))
            return {"ok": True, "questions": questions, "difficulty": difficulty,
                    "source_pages": pages}
        except PdfStudyError as e:
            return {"ok": False, "error": str(e)}
        except Exception as e:
            logger.error("[pdf] quiz 실패: %s", e, exc_info=True)
            return {"ok": False, "error": str(e)}

    # ── 도구 3: 페이지 번역 ────────────────────────────────────────────────
    def _tr_path(self, doc_id: str, lang: str) -> Path:
        safe = re.sub(r"[^a-z]", "", (lang or "ko").lower())[:5] or "ko"
        return self._dir(doc_id) / ("tr_%s.json" % safe)

    def _translate_sentences(self, sentences: List[str]) -> Optional[List[str]]:
        """문장 리스트를 같은 길이의 번역 리스트로. 실패/길이 불일치면 None.

        인덱스를 1:1 로 맞춰야 원문↔번역 동기 강조가 성립한다.
        """
        if not sentences:
            return []
        numbered = "\n".join("[%d] %s" % (i, s) for i, s in enumerate(sentences))
        prompt = (
            "다음 문장들을 한국어로 번역해 JSON 배열로만 반환하세요. "
            "배열 길이는 정확히 %d개여야 하고 순서는 입력과 같아야 합니다.\n\n%s\n\n"
            '출력 형식 예: ["첫 문장 번역", "둘째 문장 번역", ...]' % (len(sentences), numbered)
        )
        raw = self._chat(TRANSLATE_SENTENCES_SYSTEM, prompt, max_tokens=4000, temperature=0.3)
        try:
            arr = _extract_json(raw, "[")
            if isinstance(arr, list) and len(arr) == len(sentences):
                return [str(x) for x in arr]
            logger.warning("[pdf] 번역 배열 길이 불일치(got=%s expected=%d) → 폴백",
                           len(arr) if isinstance(arr, list) else "N/A", len(sentences))
        except Exception as e:
            logger.warning("[pdf] 번역 JSON 파싱 실패: %s; raw=%.160s", e, raw)
        return None

    def translate(self, doc_id: str, page: int = 1, lang: str = "ko",
                  force: bool = False) -> Dict[str, Any]:
        try:
            self._entry(doc_id)
            page = max(1, int(page))
            cache_path = self._tr_path(doc_id, lang)
            cache: Dict[str, Any] = {}
            if cache_path.exists():
                try:
                    cache = json.loads(cache_path.read_text(encoding="utf-8"))
                except Exception:
                    cache = {}
            key = str(page)
            if not force and isinstance(cache.get(key), dict) and "text" in cache[key]:
                return {"ok": True, "page": page, "lang": lang, "cached": True, **cache[key]}

            # 1차: 문장 단위 번역(원문 좌표와 같은 인덱스 → 동기 강조 가능)
            src_sents = [s["text"] for s in self._page_sents(doc_id, [page])[page]]
            aligned = self._translate_sentences(src_sents) if src_sents else None
            if aligned is not None:
                result = {"sentences": aligned, "text": " ".join(aligned)}
            else:
                # 폴백: 페이지 통째 번역(문장 정렬 없음 → 동기 강조 미지원)
                src = ""
                for page_no, body in _split_pages(self._text(doc_id)):
                    if page_no == page:
                        src = body.strip()
                        break
                if not src:
                    return {"ok": True, "page": page, "lang": lang, "cached": False,
                            "sentences": [], "text": "(이 페이지에는 번역할 텍스트가 없습니다.)"}
                if len(src) > MAX_TRANSLATE_CHARS:
                    src = src[:MAX_TRANSLATE_CHARS] + "\n\n…(이하 생략)"
                translated = self._chat(
                    TRANSLATE_PAGE_SYSTEM,
                    "[원문 — %d페이지]\n%s\n\n위 페이지 내용을 한국어로 번역하세요. "
                    "단락은 빈 줄로 구분하고, 번역문만 출력하세요." % (page, src),
                    max_tokens=4000, temperature=0.3)
                result = {"sentences": None, "text": translated.strip()}

            cache[key] = result
            try:
                cache_path.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
            except Exception as e:
                logger.warning("[pdf] 번역 캐시 저장 실패: %s", e)
            return {"ok": True, "page": page, "lang": lang, "cached": False, **result}
        except PdfStudyError as e:
            return {"ok": False, "error": str(e)}
        except Exception as e:
            logger.error("[pdf] translate 실패: %s", e, exc_info=True)
            return {"ok": False, "error": str(e)}

    # ── 도구 4: OCR (스캔 PDF → 텍스트) ────────────────────────────────────
    def ocr(self, doc_id: str,
            on_progress: Optional[Callable[[int, int], None]] = None) -> Dict[str, Any]:
        """스캔 PDF 를 비전 모델로 전사해 본문을 확보하고 파생물을 다시 만든다.

        토큰 비용이 있으므로 사용자가 버튼을 눌렀을 때만 실행된다. 결과는 캐시에 남아
        다음부터는 그대로 쓰인다. 오래 걸리므로 호출부가 스레드에서 돌리고 진행을 푸시한다.
        """
        try:
            entry = self._entry(doc_id)
            client = self._require_openai()
            import base64
            import fitz

            doc = fitz.open(str(entry["path"]))
            pages_out: List[str] = []
            processed = 0
            try:
                processed = min(doc.page_count, MAX_OCR_PAGES)
                for i in range(1, processed + 1):
                    pix = doc[i - 1].get_pixmap(matrix=fitz.Matrix(OCR_ZOOM, OCR_ZOOM))
                    b64 = base64.b64encode(pix.tobytes("png")).decode("ascii")
                    txt = ""
                    try:
                        resp = client.chat.completions.create(
                            model=OCR_MODEL, temperature=0,
                            messages=[{"role": "user", "content": [
                                {"type": "text", "text": OCR_INSTRUCTION},
                                {"type": "image_url", "image_url": {
                                    "url": "data:image/png;base64," + b64, "detail": "high"}},
                            ]}],
                        )
                        txt = (resp.choices[0].message.content or "").strip()
                        if txt.startswith("```"):
                            txt = re.sub(r"^```[a-zA-Z]*\n?|\n?```$", "", txt).strip()
                        if _OCR_REFUSAL.search(txt) and len(txt) < 160:
                            logger.warning("[pdf] OCR p.%d 모델 거부 추정 — 빈 페이지 처리: %.60s",
                                           i, txt)
                            txt = ""
                    except Exception as e:
                        logger.warning("[pdf] OCR p.%d 실패: %s", i, e)
                        # 키가 틀렸거나 한도·크레딧이 다 됐으면 나머지 쪽도 똑같이 실패한다 — 30번 더 부르고
                        # 'OCR 로도 추출하지 못했습니다'로 진짜 원인을 가리던 것(감사). 바로 멈추고 사유를 돌려준다.
                        code = getattr(e, "status_code", None)
                        if code in (401, 403, 429) or type(e).__name__ in (
                                "AuthenticationError", "PermissionDeniedError", "RateLimitError"):
                            raise PdfStudyError("OCR 을 멈췄습니다 — OpenAI 가 거절했습니다(%s). "
                                                "API 키·사용 한도를 확인해 주세요." % (code or type(e).__name__))
                    pages_out.append("[페이지 %d]\n%s" % (i, txt))
                    if on_progress:
                        try:
                            on_progress(i, processed)
                        except Exception:
                            pass
            finally:
                doc.close()

            text = "\n\n".join(pages_out)
            content = _content_chars(text)
            if content == 0:
                return {"ok": False, "pages": processed,
                        "error": "OCR 로도 텍스트를 추출하지 못했습니다."}

            d = self._dir(doc_id)
            (d / "text.txt").write_text(text, encoding="utf-8")
            # 옛 파생물 무효화 — 본문이 통째로 바뀌었으므로 임베딩·번역을 재사용하면 안 된다
            self._vec_path(doc_id).unlink(missing_ok=True)
            for f in d.glob("tr_*.json"):
                f.unlink(missing_ok=True)
            self._sents.pop(doc_id, None)

            store = self._build_store(doc_id)
            meta = entry["meta"]
            meta.update({"char_count": len(text), "content_chars": content,
                         "scanned": False, "ocr": True})
            self._save_meta(doc_id, meta)
            logger.info("[pdf] OCR 완료: doc=%s pages=%d chars=%d chunks=%d",
                        doc_id, processed, content, len(store.get("chunks", [])))
            return {"ok": True, "pages": processed, "content_chars": content,
                    "chunks": len(store.get("chunks", []))}
        except PdfStudyError as e:
            return {"ok": False, "error": str(e)}
        except Exception as e:
            logger.error("[pdf] OCR 실패: %s", e, exc_info=True)
            return {"ok": False, "error": str(e)}
