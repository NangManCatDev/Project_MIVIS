"""main/agent_rag.py — 에이전트 웹 읽기용 경량 RAG (청킹 + 임베딩 검색).

긴 페이지 전문을 청크로 쪼개 OpenAI 임베딩(text-embedding-3-small)으로 인덱싱하고,
사용자 질문(query)과 코사인 유사도가 높은 top-k 청크만 추려 LLM 컨텍스트에 넣는다.
→ 16k 모델로도 긴 문서를 다루고, 토큰을 아끼며, 강조 근거 후보도 더 정확해진다.

외부 벡터DB 없이 numpy + 메모리 세션 캐시(URL→임베딩)만 사용한다. 임베딩 불가(키/
엔드포인트/라이브러리 없음)거나 오류면 None 을 돌려 호출부가 '앞부분 절단'으로 폴백한다.
읽기 전용 — 네트워크로 보내는 것은 임베딩할 텍스트뿐이고, 클릭/입력은 일으키지 않는다.
"""
from __future__ import annotations

import logging
import re
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

_EMBED_MODEL = "text-embedding-3-small"
_CHUNK_CHARS = 800          # 청크 크기(대략)
_CHUNK_OVERLAP = 150        # 매우 긴 문단을 슬라이딩 분할할 때 겹침
_TOP_K = 8                  # 검색해 넣을 청크 수
_CTX_CHAR_BUDGET = 9000     # top-k 합산 글자 예산(관련 본문을 넉넉히 — 큰 컨텍스트 모델 권장)
_MAX_EMBED_CHARS = 60000    # 임베딩 비용/시간 보호: 이 글자수까지만 청킹
_CACHE_MAX = 8              # 세션 캐시에 보관할 페이지 수


def _is_boilerplate(chunk: str) -> bool:
    """네비게이션/링크목록/UI 같은 본문 외 청크인지 판단(검색 후보에서 제외)."""
    s = chunk.strip()
    if len(s) < 40:
        return True
    lines = [ln.strip() for ln in s.splitlines() if ln.strip()]
    if len(lines) >= 4:
        short = sum(1 for ln in lines if len(ln) < 15)
        if short / len(lines) > 0.6:        # 짧은 줄(링크/메뉴 항목) 위주
            return True
    noise = (s.count("[편집]") + s.count("목차") + s.count("다음에서 보기")
             + s.count("바로가기") + s.count("더 보기"))
    if noise >= 2:
        return True
    return False

# key -> (signature, chunks, embeddings)  — 같은 페이지 재읽기 시 재임베딩 방지
_cache: "Dict[str, Tuple[str, List[str], object]]" = {}


def _split_chunks(text: str) -> List[str]:
    """문단(빈 줄) 우선으로 나눈 뒤 약 _CHUNK_CHARS 크기로 묶는다.
    한 문단이 너무 길면 슬라이딩 윈도우로 쪼갠다."""
    paras = re.split(r"\n\s*\n", text)
    chunks: List[str] = []
    cur = ""
    for p in paras:
        p = p.strip()
        if not p:
            continue
        if len(p) > _CHUNK_CHARS:
            if cur:
                chunks.append(cur)
                cur = ""
            i = 0
            step = max(1, _CHUNK_CHARS - _CHUNK_OVERLAP)
            while i < len(p):
                chunks.append(p[i:i + _CHUNK_CHARS])
                i += step
        elif len(cur) + len(p) + 1 <= _CHUNK_CHARS:
            cur = (cur + "\n" + p) if cur else p
        else:
            if cur:
                chunks.append(cur)
            cur = p
    if cur:
        chunks.append(cur)
    return [c for c in chunks if c.strip()]


def _embed(client, texts: List[str]):
    """texts 를 정규화된 임베딩 행렬(ndarray)로. 실패 시 예외 전파."""
    import numpy as np
    resp = client.embeddings.create(model=_EMBED_MODEL, input=texts)
    vecs = np.array([d.embedding for d in resp.data], dtype="float32")
    norms = np.linalg.norm(vecs, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return vecs / norms


def retrieve(client, url: str, full_text: str, query: str) -> Optional[str]:
    """query 와 의미적으로 가까운 top-k 청크를 (문서 순서로) 합쳐 반환.
    임베딩 불가/오류면 None → 호출부가 앞부분 절단으로 폴백한다."""
    if client is None or not hasattr(client, "embeddings"):
        return None
    q = (query or "").strip()
    if not q:
        return None
    try:
        import numpy as np
    except Exception:
        return None
    try:
        material = full_text[:_MAX_EMBED_CHARS]
        sig = f"{len(full_text)}:{material[:120]}"
        key = url or "?"
        cached = _cache.get(key)
        if cached and cached[0] == sig:
            chunks, embs = cached[1], cached[2]
        else:
            chunks = [c for c in _split_chunks(material) if not _is_boilerplate(c)]
            if not chunks:
                return None
            embs = _embed(client, chunks)
            _cache[key] = (sig, chunks, embs)
            if len(_cache) > _CACHE_MAX:
                _cache.pop(next(iter(_cache)))

        qv = _embed(client, [q])[0]
        sims = embs @ qv                       # 정규화돼 있으므로 내적 = 코사인 유사도
        top = np.argsort(-sims)[:_TOP_K]
        order = sorted(int(i) for i in top.tolist())   # 문서 흐름 유지
        picked: List[str] = []
        total = 0
        for idx in order:
            c = chunks[idx]
            if total + len(c) > _CTX_CHAR_BUDGET and picked:
                break
            picked.append(c)
            total += len(c)
        if not picked:
            return None
        return "\n\n— — —\n\n".join(picked)
    except Exception as e:
        logger.warning("RAG 검색 실패(앞부분 절단으로 폴백): %s", e)
        return None
