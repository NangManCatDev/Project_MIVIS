"""기억 그래프 — 노드/관계 공급자 (설계서 §3.5 FR-KG)

무엇을 그래프로 만드는가
------------------------
설계서는 소스를 "Neo4j 노드·관계 + ChromaDB 임베딩 3D 축소 좌표"로 적었다. 그런데 이 앱에는
Neo4j 서버가 떠 있지 않고 chromadb 도 설치돼 있지 않다. 그렇다고 빈 화면을 두면 §3.5 가
요구하는 "기억을 훑는다"는 목적이 하나도 달성되지 않는다.

이 앱은 이미 **기억이라 부를 만한 것들을 SQLite 에 쌓고 있다**:

    conversations       대화 세션            → 노드 conv
    session_state       세션별 belief/desire → 노드 concept  (+ conv 와의 관계)
    usage_items         프로젝트·파일        → 노드 project / doc
    characters/         캐릭터, 사용자        → 노드 person

그래서 **그 실데이터로 그래프를 만든다.** 없는 임베딩을 흉내 내지 않고, 3D 좌표는 설계서가
초기 배치로 명시한 force layout 으로 렌더러가 잡는다(FR-KG-03).

어댑터 자리
-----------
나중에 Neo4j 를 세우면 그쪽이 정본이 되도록 **공급자를 갈아 끼울 수 있게** 했다.
config.json 의 memory_graph.neo4j.uri 가 있고 실제로 연결되면 Neo4jProvider 가,
아니면 SqliteProvider 가 쓰인다. 화면은 source 필드로 어느 쪽인지 알 수 있다.

노드 상한
---------
설계서 한계: 캔버스 2D 직접 투영은 약 200노드. 여기서도 200 을 넘기지 않도록
최근·연결 많은 것 우선으로 자른다(잘랐다는 사실은 truncated 로 알린다).
"""
from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

MAX_NODES = 200          # 설계서 §3.5 한계
MAX_FACT_LEN = 42        # 개념 라벨은 짧게 — 그래프에서 긴 문장은 못 읽는다

# belief 의 category 는 내부 enum(long/short/…)이라 화면에 그대로 내면 안 된다.
# 옛 문자열 스키마 항목은 category 가 아예 없어 여기서 '사실' 로 표시돼 왔는데,
# 스키마를 dict 로 올리면 같은 항목이 갑자기 'long' 으로 보인다 — 마이그레이션이
# 화면을 바꾸면 안 되므로 enum → 한국어 라벨을 여기서 되돌린다.
_CAT_LABEL = {
    "long": "사실", "short": "단기", "relation": "관계",
    "goal": "목표", "episode": "일화",
}

# 노드 유형 5종 (FR-KG-01)
TYPES = ("conv", "doc", "concept", "person", "project")


# ════════════════════════════════════════════════════════════════════════════
# 공급자
# ════════════════════════════════════════════════════════════════════════════

class SqliteProvider:
    """앱이 이미 쌓아 둔 SQLite 상태에서 그래프를 만든다. 추가 의존성 없음."""

    source = "sqlite"

    def __init__(self, db_path: str):
        self.db_path = db_path

    # ── 조회 헬퍼 ──────────────────────────────────────────────────────────
    def _rows(self, conn, sql: str, args: tuple = ()) -> List[sqlite3.Row]:
        try:
            return list(conn.execute(sql, args))
        except sqlite3.Error as e:
            logger.debug("memory_graph 조회 실패(%s): %s", sql.split()[1] if len(sql.split()) > 1 else sql, e)
            return []

    def build(self) -> Dict[str, Any]:
        if not os.path.exists(self.db_path):
            return {"ok": True, "source": self.source, "nodes": [], "edges": [],
                    "reason": "상태 DB 가 아직 없습니다"}

        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            nodes: Dict[str, Dict[str, Any]] = {}
            edges: List[Dict[str, str]] = []

            def add_node(nid: str, ntype: str, name: str, meta: str = "",
                         snippet: str = "", ts: Optional[float] = None) -> str:
                if nid not in nodes:
                    nodes[nid] = {"id": nid, "type": ntype, "name": name, "meta": meta,
                                  "snippet": snippet, "degree": 0, "ts": ts}
                elif ts and (nodes[nid].get("ts") or 0) < ts:
                    nodes[nid]["ts"] = ts          # 같은 개념이 여러 세션에 나오면 최신 시각으로
                return nid

            def add_edge(a: str, b: str, rel: str) -> None:
                if a == b or a not in nodes or b not in nodes:
                    return
                edges.append({"source": a, "target": b, "rel": rel})

            # ── 인물: 사용자 + 캐릭터 ──
            me = add_node("person:user", "person", "나", "사용자")
            self._add_characters(add_node, add_edge, me)

            # ── 대화 ──
            convs = self._rows(conn, """
                SELECT id, title, created_at, updated_at, archived
                  FROM conversations ORDER BY updated_at DESC LIMIT 60
            """)
            turn_counts = self._turn_counts(conn)
            for c in convs:
                cid = c["id"]
                n = add_node("conv:" + cid, "conv", (c["title"] or "대화").strip() or "대화",
                             f"{turn_counts.get(cid, 0)}턴" + (" · 보관됨" if str(c["archived"]) == "1" else ""),
                             "", _epoch(c["updated_at"]))
                add_edge(me, n, "참여")

            # ── 개념: belief facts + desire items ──
            self._add_beliefs(conn, add_node, add_edge, convs)

            # ── 프로젝트 / 문서 ──
            self._add_usage(conn, add_node, add_edge)

            # ── 개념끼리: 같은 대화에 함께 나온 것끼리 잇는다 ──
            #    이게 없으면 개념이 대화에만 매달린 별 모양이 되어 '기억이 어떻게
            #    이어져 있는지'가 안 보인다. 그래프의 의미는 이 가로선에서 나온다.
            self._link_cooccurring(edges, add_edge)

            # ── 개념 ↔ 프로젝트: 개념 문장이 프로젝트 이름을 담고 있으면 잇는다 ──
            self._link_mentions(nodes, add_edge)

            # ── 정리: degree 계산 → 상한 적용 ──
            for e in edges:
                nodes[e["source"]]["degree"] += 1
                nodes[e["target"]]["degree"] += 1

            node_list = list(nodes.values())
            truncated = 0
            if len(node_list) > MAX_NODES:
                # 연결이 많은 것 우선으로 남긴다 — 고립 노드부터 잘라야 그림이 덜 상한다.
                node_list.sort(key=lambda n: (-n["degree"], n["type"]))
                keep = {n["id"] for n in node_list[:MAX_NODES]}
                truncated = len(node_list) - MAX_NODES
                node_list = node_list[:MAX_NODES]
                edges = [e for e in edges if e["source"] in keep and e["target"] in keep]

            return {"ok": True, "source": self.source, "nodes": node_list,
                    "edges": _dedupe_edges(edges), "truncated": truncated}
        finally:
            conn.close()

    # ── 부분 빌더 ──────────────────────────────────────────────────────────

    def _turn_counts(self, conn) -> Dict[str, int]:
        out: Dict[str, int] = {}
        for r in self._rows(conn, """
            SELECT conversation_id AS cid, COUNT(*) AS n
              FROM conversation_events
             WHERE event_type = 'user_message' AND conversation_id IS NOT NULL
             GROUP BY conversation_id
        """):
            out[r["cid"]] = r["n"]
        return out

    def _add_characters(self, add_node, add_edge, me: str) -> None:
        """main/static/characters/<이름>/ 폴더가 곧 인물 목록이다(character_manager 와 같은 규약).
        없으면 건너뛴다."""
        try:
            root = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static", "characters")
            if not os.path.isdir(root):
                return
            for name in sorted(os.listdir(root))[:12]:
                if name.startswith(".") or not os.path.isdir(os.path.join(root, name)):
                    continue
                nid = add_node("person:" + name.lower(), "person", name, "캐릭터")
                add_edge(me, nid, "대화 상대")
        except Exception as e:
            logger.debug("캐릭터 노드 수집 실패: %s", e)

    def _add_beliefs(self, conn, add_node, add_edge, convs) -> None:
        """session_state 의 beliefs:<cid> / desires:<cid> 를 개념 노드로.

        같은 문장이 여러 세션에 나오면 **하나의 노드로 합친다** — 그래야 '이 개념이
        어느 대화들에 걸쳐 있는지'가 그래프에서 보인다(그게 기억 그래프의 핵심이다)."""
        known = {c["id"] for c in convs}
        rows = self._rows(conn, """
            SELECT key, value FROM session_state
             WHERE key LIKE 'beliefs%' OR key LIKE 'desires%'
        """)
        for r in rows:
            key, raw = r["key"], r["value"]
            kind = "belief" if key.startswith("beliefs") else "desire"
            cid = key.split(":", 1)[1] if ":" in key else None
            try:
                data = json.loads(raw) if raw else {}
            except Exception:
                continue

            items = data.get("facts") if kind == "belief" else data.get("items")
            for it in (items or []):
                text = it.get("text") if isinstance(it, dict) else it
                text = str(text or "").strip()
                if not text:
                    continue
                cat = (it.get("category") if isinstance(it, dict) else None) or ""
                cat = _CAT_LABEL.get(cat, cat) or ("목표" if kind == "desire" else "사실")
                nid = "concept:" + _slug(text)
                add_node(nid, "concept", _clip(text, MAX_FACT_LEN), cat, text,
                         _epoch(data.get("updated_at")))
                if cid and cid in known:
                    add_edge("conv:" + cid, nid, "언급")
                else:
                    add_edge("person:user", nid, "기억")

    @staticmethod
    def _link_cooccurring(edges: List[Dict[str, str]], add_edge) -> None:
        """같은 대화에 함께 언급된 개념끼리 '함께 나옴' 관계를 만든다.
        한 대화의 개념이 많으면 조합이 폭발하므로 6개까지만 본다(15쌍 상한)."""
        by_conv: Dict[str, List[str]] = {}
        for e in edges:
            if e.get("rel") == "언급" and e["source"].startswith("conv:"):
                by_conv.setdefault(e["source"], []).append(e["target"])
        for _, cons in by_conv.items():
            cons = cons[:6]
            for i in range(len(cons)):
                for j in range(i + 1, len(cons)):
                    add_edge(cons[i], cons[j], "함께 나옴")

    @staticmethod
    def _link_mentions(nodes: Dict[str, Dict[str, Any]], add_edge) -> None:
        """개념 문장이 프로젝트/문서 이름을 담고 있으면 잇는다.
        이름이 2글자 이하면 우연히 겹치기 쉬워 건너뛴다."""
        targets = [(nid, n["name"]) for nid, n in nodes.items()
                   if n["type"] in ("project", "doc") and len(n["name"] or "") > 2]
        if not targets:
            return
        for nid, n in list(nodes.items()):
            if n["type"] != "concept":
                continue
            hay = (n.get("snippet") or n["name"]).lower()
            for tid, tname in targets:
                if tname.lower() in hay:
                    add_edge(nid, tid, "관련")

    def _add_usage(self, conn, add_node, add_edge) -> None:
        """usage_items — kind=project 는 프로젝트, 나머지(file/folder/app)는 문서로 본다."""
        rows = self._rows(conn, """
            SELECT path, kind, name, project, hits, last_at
              FROM usage_items ORDER BY hits DESC LIMIT 120
        """)
        proj_by_path: Dict[str, str] = {}
        for r in rows:
            if r["kind"] != "project":
                continue
            nid = add_node("project:" + _slug(r["path"]), "project", r["name"] or r["path"],
                           "프로젝트", r["path"], _num(r["last_at"]))
            # 프로젝트가 고립되면 그래프에서 떠다니는 점이 된다 — 사용자와 잇는다.
            add_edge("person:user", nid, "작업")
            proj_by_path[(r["path"] or "").lower()] = nid

        for r in rows:
            if r["kind"] == "project":
                continue
            nid = add_node("doc:" + _slug(r["path"]), "doc", r["name"] or os.path.basename(r["path"] or ""),
                           str(r["kind"]), r["path"], _num(r["last_at"]))
            owner = proj_by_path.get(str(r["project"] or "").lower())
            if owner:
                add_edge(owner, nid, "포함")
            else:
                add_edge("person:user", nid, "열람")


class Neo4jProvider:
    """Neo4j 가 실제로 연결될 때 쓰는 공급자.

    서버가 없으면 생성 자체가 실패하므로 build() 는 호출되지 않는다.
    스키마 가정: (:Node {id, type, name, meta})-[r]->(:Node) — 나중에 실제 그래프
    모델이 정해지면 이 쿼리만 바꾸면 된다."""

    source = "neo4j"

    def __init__(self, uri: str, user: str = "", password: str = "", database: str = ""):
        from neo4j import GraphDatabase                       # 없으면 ImportError → 폴백
        auth = (user, password) if user else None
        self._driver = GraphDatabase.driver(uri, auth=auth)
        self._database = database or None
        self._driver.verify_connectivity()                    # 서버가 죽어 있으면 여기서 예외

    def build(self) -> Dict[str, Any]:
        q_nodes = ("MATCH (n) RETURN coalesce(n.id, toString(id(n))) AS id, "
                   "coalesce(n.type, head(labels(n)), 'concept') AS type, "
                   "coalesce(n.name, n.title, n.id, '') AS name, "
                   "coalesce(n.meta, '') AS meta LIMIT $lim")
        q_edges = ("MATCH (a)-[r]->(b) RETURN coalesce(a.id, toString(id(a))) AS source, "
                   "coalesce(b.id, toString(id(b))) AS target, type(r) AS rel LIMIT $lim")
        with self._driver.session(database=self._database) as s:
            nodes = [dict(r, degree=0, snippet="", ts=None) for r in s.run(q_nodes, lim=MAX_NODES)]
            ids = {n["id"] for n in nodes}
            edges = [dict(r) for r in s.run(q_edges, lim=MAX_NODES * 6)]
        edges = [e for e in edges if e["source"] in ids and e["target"] in ids]
        by_id = {n["id"]: n for n in nodes}
        for e in edges:
            by_id[e["source"]]["degree"] += 1
            by_id[e["target"]]["degree"] += 1
        for n in nodes:
            if n["type"] not in TYPES:
                n["type"] = "concept"
        return {"ok": True, "source": self.source, "nodes": nodes,
                "edges": _dedupe_edges(edges), "truncated": 0}

    def close(self):
        try:
            self._driver.close()
        except Exception:
            pass


# ════════════════════════════════════════════════════════════════════════════
# 진입점
# ════════════════════════════════════════════════════════════════════════════

def build_graph(db_path: str, config: Optional[dict] = None) -> Dict[str, Any]:
    """설정에 Neo4j 가 있고 실제로 붙으면 그쪽, 아니면 SQLite.

    Neo4j 연결 실패를 조용히 넘기지 않는다 — 사용자가 연결했다고 믿는데 로컬
    데이터가 나오면 더 헷갈리므로, 폴백했다는 사실을 fallback_reason 으로 알린다."""
    cfg = ((config or {}).get("memory_graph") or {}).get("neo4j") or {}
    uri = str(cfg.get("uri") or "").strip()
    fallback_reason = ""

    if uri:
        try:
            prov = Neo4jProvider(uri, cfg.get("user", ""), cfg.get("password", ""), cfg.get("database", ""))
            try:
                return prov.build()
            finally:
                prov.close()
        except ImportError:
            fallback_reason = "neo4j 드라이버가 없어 로컬 기억으로 대체했습니다"
        except Exception as e:
            fallback_reason = f"Neo4j({uri}) 에 연결하지 못해 로컬 기억으로 대체했습니다"
            logger.info("memory_graph: Neo4j 연결 실패 — %s", e)

    out = SqliteProvider(db_path).build()
    if fallback_reason:
        out["fallback_reason"] = fallback_reason
    return out


# ── 유틸 ────────────────────────────────────────────────────────────────────

def _dedupe_edges(edges: List[Dict[str, str]]) -> List[Dict[str, str]]:
    seen, out = set(), []
    for e in edges:
        k = (e["source"], e["target"], e.get("rel", ""))
        if k in seen:
            continue
        seen.add(k)
        out.append(e)
    return out


def _slug(text: str) -> str:
    """같은 대상을 같은 노드로 모으기 위한 키. 공백·기호를 접고 소문자로."""
    s = re.sub(r"\s+", " ", str(text or "").strip().lower())
    return re.sub(r"[^0-9a-z가-힣 ._\\/-]", "", s)[:80]


def _clip(text: str, n: int) -> str:
    text = str(text or "").strip()
    return text if len(text) <= n else text[: n - 1] + "…"


def _num(v) -> Optional[float]:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _epoch(v) -> Optional[float]:
    """ISO 문자열이든 epoch 숫자든 **epoch 초**로 통일한다.
    화면이 두 형태를 구분하려 들면 NaN 이 새어 나온다(실제로 그랬다)."""
    if v is None or v == "":
        return None
    n = _num(v)
    if n is not None:
        return n / 1000.0 if n > 1e12 else n
    try:
        from datetime import datetime
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def _ago(ts) -> str:
    try:
        import time
        secs = time.time() - float(ts)
    except Exception:
        return ""
    if secs < 3600:
        return f"{int(secs // 60)}분 전"
    if secs < 86400:
        return f"{int(secs // 3600)}시간 전"
    return f"{int(secs // 86400)}일 전"
