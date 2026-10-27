"""main/llm/agent_rag.py — 에이전트 웹 읽기용 경량 RAG (청킹 + 임베딩 검색).

긴 페이지 전문을 청크로 쪼개 OpenAI 임베딩(text-embedding-3-small)으로 인덱싱하고,
사용자 질문(query)과 코사인 유사도가 높은 top-k 청크만 추려 LLM 컨텍스트에 넣는다.
→ 16k 모델로도 긴 문서를 다루고, 토큰을 아끼며, 강조 근거 후보도 더 정확해진다.

외부 벡터DB 없이 numpy + 메모리 세션 캐시(URL→임베딩)만 사용한다.
읽기 전용 — 네트워크로 보내는 것은 임베딩할 텍스트뿐이고, 클릭/입력은 일으키지 않는다.

임베딩을 못 쓰면 **낱말 검색**(keyword_retrieve)으로 고른다. 예전엔 곧바로 '앞부분 절단'이었다 —
실측(2026-10-27): 대화 AI 를 Claude 구독으로 바꾸자 llm_client.client 에 임베딩이 없어 긴 문서는
늘 앞 6천 자만 읽혔고, OpenAI 크레딧이 바닥난 뒤로는 그마저 매번 실패 왕복을 했다. 이제
  · 임베딩 클라이언트는 대화 AI 와 따로 구한다(embedding_client — OpenAI 키가 있으면).
  · 크레딧·키 문제로 실패하면 10분 동안 임베딩을 쉬고(헛된 왕복 방지) 낱말 검색으로 간다.
  · 낱말 검색: 한글은 2글자 조각(조사가 붙어도 맞는다), 영문은 낱말 — 드문 조각에 가중치.
  · 질문과 겹치는 데가 하나도 없으면 None → 호출부가 앞부분을 보여 준다.
"""
from __future__ import annotations

import logging
import math
import os
import re
import time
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


_EMBED_COOLDOWN_SEC = 600
_embed_down = {"until": 0.0, "why": ""}
_client_cache: Dict[str, object] = {}


def embedding_client(app):
    """임베딩에 쓸 OpenAI 클라이언트. 대화 AI 가 OpenAI 면 그것을, 아니면(Claude 구독 등) 설정의
    OpenAI 키로 따로 만든다(pdf_study 와 같은 키 규칙). 없으면 None."""
    llm = getattr(app, "llm_client", None) if app is not None else None
    c = getattr(llm, "client", None)
    if c is not None and hasattr(c, "embeddings"):
        return c
    cfg = (getattr(app, "config", None) or {}).get("llm") or {} if app is not None else {}
    key = str(cfg.get("api_key") or "").strip()
    if not key or key.startswith("sk-ant-"):
        key = str(os.getenv("OPENAI_API_KEY") or "").strip()
    if not key:
        return None
    if key not in _client_cache:
        try:
            from openai import OpenAI
            _client_cache.clear()
            _client_cache[key] = OpenAI(api_key=key, timeout=20, max_retries=0)
        except Exception as e:
            logger.debug("임베딩 클라이언트 생성 실패: %s", e)
            return None
    return _client_cache[key]


def embeddings_resting() -> str:
    """임베딩을 쉬는 중이면 그 이유(크레딧 소진 등), 아니면 ''."""
    return _embed_down["why"] if time.time() < _embed_down["until"] else ""


_HANGUL = re.compile(r"[가-힣]")
_STOP = {"the", "and", "for", "with", "that", "this", "from", "what", "how", "are", "was", "about",
         "요약", "정리", "알려", "설명", "내용", "관련"}


# 낱말 끝의 조사. 떼지 않으면 '에서'·'서의' 같은 조각이 거의 모든 청크에 걸려 점수를 흐린다.
# 긴 것부터 본다. 어간이 2글자보다 짧아지면 떼지 않는다('이순신' 의 '신' 같은 오탐 방지는 못 하지만
# 조각 하나가 더 붙을 뿐이라 해가 작다).
_JOSA = sorted(("에서의", "에서는", "으로의", "에게서", "까지의", "부터의", "에서", "에게", "으로", "까지",
                "부터", "에는", "와의", "과의", "의", "은", "는", "이", "가", "을", "를", "과", "와", "도",
                "에", "로", "만"), key=len, reverse=True)


def _stem(tok: str) -> str:
    for j in _JOSA:
        if len(tok) - len(j) >= 2 and tok.endswith(j):
            return tok[: -len(j)]
    return tok


def _grams(text: str) -> List[str]:
    """한글 낱말은 조사를 떼고 2글자 조각, 그 밖은 3글자 이상 낱말. ('임진왜란의' → 임진·진왜·왜란)"""
    out: List[str] = []
    for tok in re.findall(r"[0-9a-z가-힣]+", text.lower()):
        if tok in _STOP:
            continue
        if _HANGUL.search(tok):
            tok = _stem(tok)
            if len(tok) < 2:
                continue
            out.extend(tok[i:i + 2] for i in range(len(tok) - 1))
        elif len(tok) >= 3 or tok.isdigit():
            out.append(tok)
    return out


def keyword_retrieve(full_text: str, query: str) -> Optional[str]:
    """임베딩 없이 질문과 겹치는 조각이 많은 청크를 고른다(문서 순서로). 하나도 안 겹치면 None."""
    qg = set(_grams(query))
    if not qg:
        return None
    chunks = [c for c in _split_chunks(full_text[:_MAX_EMBED_CHARS]) if not _is_boilerplate(c)]
    if not chunks:
        return None
    cg = [_grams(c) for c in chunks]
    n = len(chunks)
    df = {g: sum(1 for gs in cg if g in gs) for g in qg}
    scores = []
    for i, gs in enumerate(cg):
        counts: Dict[str, int] = {}
        for g in gs:
            if g in qg:
                counts[g] = counts.get(g, 0) + 1
        sc = sum(min(c, 3) * math.log(1 + n / (1 + df[g])) for g, c in counts.items())
        scores.append(sc / (1 + len(chunks[i]) / 2000.0))
    ranked = [i for i in sorted(range(n), key=lambda i: -scores[i]) if scores[i] > 0][:_TOP_K]
    if not ranked:
        return None
    picked, total = [], 0
    for idx in sorted(ranked):
        c = chunks[idx]
        if total + len(c) > _CTX_CHAR_BUDGET and picked:
            break
        picked.append(c)
        total += len(c)
    return "\n\n— — —\n\n".join(picked)


def _embed(client, texts: List[str]):
    """texts 를 정규화된 임베딩 행렬(ndarray)로. 실패 시 예외 전파."""
    import numpy as np
    resp = client.embeddings.create(model=_EMBED_MODEL, input=texts)
    vecs = np.array([d.embedding for d in resp.data], dtype="float32")
    norms = np.linalg.norm(vecs, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return vecs / norms


def retrieve(client, url: str, full_text: str, query: str) -> Optional[str]:
    """query 와 가까운 top-k 청크를 (문서 순서로) 합쳐 반환. 임베딩을 못 쓰면 낱말 검색으로.
    둘 다 고를 게 없으면 None → 호출부가 앞부분 절단으로 폴백한다."""
    q = (query or "").strip()
    if not q:
        return None
    if client is None or not hasattr(client, "embeddings") or embeddings_resting():
        return keyword_retrieve(full_text, q)
    picked = _embed_retrieve(client, url, full_text, q)
    return picked if picked is not None else keyword_retrieve(full_text, q)


def _embed_retrieve(client, url: str, full_text: str, q: str) -> Optional[str]:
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
        from .llm_client import _is_quota_exhausted
        name = type(e).__name__
        if _is_quota_exhausted(e) or name in ("AuthenticationError", "PermissionDeniedError"):
            # 기다려도 안 풀리는 실패 — 한동안 임베딩을 쉰다(읽을 때마다 헛된 왕복을 하지 않게).
            _embed_down.update(until=time.time() + _EMBED_COOLDOWN_SEC,
                               why="크레딧 소진" if _is_quota_exhausted(e) else "키 거부")
            logger.warning("임베딩 불가(%s) — %d분간 낱말 검색으로 읽습니다", _embed_down["why"],
                           _EMBED_COOLDOWN_SEC // 60)
        else:
            logger.warning("RAG 검색 실패(낱말 검색으로 폴백): %s", e)
        return None
