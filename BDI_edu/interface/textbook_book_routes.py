"""교재(원본 책) 단원 분할 — 대용량 PDF를 단원별로 잘라 단원 집중 모드에 표시.

흐름:
- 사용자가 `textbook_inbox/` 폴더에 원본 PDF(수백 MB)를 복사한다(브라우저 업로드 회피).
- `/textbook-split` 화면에서 단원별 페이지 범위를 입력 → 서버가 PyMuPDF로 물리 분할.
- 슬라이스는 `textbook_book/unit_<n>.pdf`, 메타는 `textbook_book/manifest.json`.
- 단원 집중 모드(/unit/{id})는 manifest.map(튜터단원→교재단원)으로 해당 슬라이스를 iframe 표시.
저장물(원본·슬라이스)은 .gitignore 로 커밋 제외.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel

from ._layout_shared import inject_topbar
from . import accounts
from . import pdf_routes as P  # 인증 헬퍼(_require_email) 재사용

logger = logging.getLogger(__name__)
router = APIRouter()

_BASE = Path(__file__).resolve().parent.parent
INBOX_DIR = _BASE / "textbook_inbox"
BOOK_DIR = _BASE / "textbook_book"
INBOX_DIR.mkdir(parents=True, exist_ok=True)
BOOK_DIR.mkdir(parents=True, exist_ok=True)
MANIFEST_PATH = BOOK_DIR / "manifest.json"


def _safe_source(name: str) -> Path:
    """INBOX_DIR 안의 파일명만 허용(경로 탈출 차단)."""
    base = Path(name or "").name
    if not base.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="PDF 파일만 사용할 수 있습니다.")
    fp = INBOX_DIR / base
    if not fp.exists():
        raise HTTPException(status_code=404, detail="inbox에서 파일을 찾을 수 없습니다.")
    return fp


def _pdf_page_count(fp: Path) -> int:
    import fitz
    doc = fitz.open(str(fp))
    try:
        return doc.page_count
    finally:
        doc.close()


def _load_manifest() -> Dict[str, Any]:
    if not MANIFEST_PATH.exists():
        return {}
    try:
        return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


# ── 슬라이스 RAG: 단원 페이지 채팅이 교재 PDF에서 답하도록 인덱스/컨텍스트 빌드 ──
_TB_BOOK_NS = "tb_book"


def _slice_pdf_id(book_n: int) -> str:
    return f"unit_{int(book_n)}"


def _slice_pdf_path(book_n: int) -> Path:
    return BOOK_DIR / f"unit_{int(book_n)}.pdf"


def book_unit_for(tutor_unit: int) -> Optional[int]:
    """튜터 단원(/unit/{id}) → 연결된 교재 단원 n.
    map 명시 우선. 명시 없으면 n==tutor_unit 슬라이스가 있을 때 기본 매핑으로 본다
    (프런트 loadTextbook 의 기본 선택과 동일 — 사용자가 화면에서 보고 있는 슬라이스 그대로)."""
    tu = int(tutor_unit)
    mf = _load_manifest()
    raw = (mf.get("map") or {}).get(str(tu))
    try:
        explicit = int(raw) if raw is not None else 0
    except (TypeError, ValueError):
        explicit = 0
    if explicit > 0 and _slice_pdf_path(explicit).exists():
        return explicit
    # 기본 매핑: 같은 번호 슬라이스가 분할돼 있으면 그것
    if _slice_pdf_path(tu).exists() and any(int(u.get("n", 0)) == tu for u in (mf.get("units") or [])):
        return tu
    return None


def _slice_sig(fp: Path) -> str:
    """슬라이스 파일 서명(크기·수정 시각) — 다시 분할하면 바뀐다."""
    st = fp.stat()
    return f"{st.st_size}:{st.st_mtime_ns}"


def _index_is_current(book_n: int, fp: Path, store: Dict[str, Any]) -> bool:
    """색인이 지금 슬라이스로 만든 것인가. 서명이 있으면 그것으로, 없으면(이 검사 전에 만든 색인) 색인 파일이
    슬라이스보다 나중에 쓰였는지로 본다."""
    sig = store.get("source_sig")
    if sig:
        return sig == _slice_sig(fp)
    try:
        return P._vec_path(_TB_BOOK_NS, _slice_pdf_id(book_n)).stat().st_mtime_ns >= fp.stat().st_mtime_ns
    except OSError:
        return False


def ensure_slice_indexed(book_n: int) -> bool:
    """슬라이스의 RAG 벡터 스토어(없거나 옛 슬라이스 것이면 빌드). 슬라이스 파일이 없으면 False.

    예전엔 색인이 있기만 하면 그대로 썼다 — 페이지 범위나 원본 책을 바꿔 다시 분할해도 옛 슬라이스의
    unit_N.vec.json 이 남아, /unit/N 답변과 출처 페이지가 옛 슬라이스 기준으로 나왔다(감사)."""
    pid = _slice_pdf_id(book_n)
    fp = _slice_pdf_path(book_n)
    if not fp.exists():
        return False
    store = P._load_vector_store(_TB_BOOK_NS, pid)
    if store and _index_is_current(book_n, fp, store):
        return True
    if store:
        logger.info(f"[교재 RAG] unit_{book_n} 색인이 지금 슬라이스와 다름 → 지우고 다시 빌드")
        try:
            P._vec_path(_TB_BOOK_NS, pid).unlink()   # 새로 못 만들더라도 옛 색인이 다시 쓰이지 않게
        except OSError:
            pass
    sig = _slice_sig(fp)
    try:
        text, _ = P._extract_pdf_text(fp)
    except Exception as e:
        logger.warning(f"[교재 RAG] 텍스트 추출 실패 unit_{book_n}: {e}")
        return False
    if P._content_chars(text) < 50:
        logger.warning(f"[교재 RAG] 본문 텍스트 부족 unit_{book_n} → 스킵(스캔 PDF면 OCR 필요)")
        return False
    P._build_vector_store(_TB_BOOK_NS, pid, text, extra={"source_sig": sig})
    logger.info(f"[교재 RAG] 인덱스 빌드 완료 unit_{book_n}")
    return True


def build_slice_context(book_n: int, question: str) -> Tuple[str, List[Dict[str, Any]]]:
    """단원 슬라이스에서 질문에 맞는 청크를 검색해 (context, citations) 반환.
    citations: [{title, page, score, snippet}] — chat_ui 의 답변 푸터가 그대로 씀."""
    if not ensure_slice_indexed(book_n):
        return "", []
    pid = _slice_pdf_id(book_n)
    hits = P._rag_search(_TB_BOOK_NS, pid, question, top_k=P.RAG_TOP_K)
    if not hits:
        return "", []
    store = P._load_vector_store(_TB_BOOK_NS, pid) or {}
    emb = bool(store.get("has_embeddings"))
    relevant = [h for h in hits if (h.get("score", 0) >= P.RAG_MIN_SCORE if emb else h.get("score", 0) > 0)]
    if not relevant:
        return "", []
    context = P._format_rag_context(relevant)
    title = f"교재 {book_n}단원"
    citations = [{"title": title, "page": h.get("page"), "score": h.get("score", 0),
                  "snippet": (h.get("text") or "").strip().replace("\n", " ")[:90]}
                 for h in relevant]
    return context, citations


def _save_manifest(data: Dict[str, Any]) -> None:
    MANIFEST_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


# ---------------------------------------------------------------------------
# 조회
# ---------------------------------------------------------------------------
@router.get("/api/textbook-book/inbox")
def list_inbox(authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    """textbook_inbox/ 폴더의 PDF 목록(파일명·크기·페이지수)."""
    P._require_email(authorization)
    items: List[Dict[str, Any]] = []
    for fp in sorted(INBOX_DIR.glob("*.pdf")):
        info: Dict[str, Any] = {"name": fp.name, "size": fp.stat().st_size}
        try:
            info["pages"] = _pdf_page_count(fp)
        except Exception as e:  # noqa: BLE001
            info["pages"] = None
            info["error"] = str(e)
        items.append(info)
    return {"inbox_dir": str(INBOX_DIR), "items": items}


@router.get("/api/textbook-book/manifest")
def get_manifest(authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    """현재 분할 상태(단원·페이지범위·매핑)."""
    P._require_email(authorization)
    return _load_manifest() or {"units": [], "map": {}}


# ---------------------------------------------------------------------------
# 분할
# ---------------------------------------------------------------------------
class UnitRange(BaseModel):
    n: int
    label: str = ""
    start: int
    end: int


class SplitBody(BaseModel):
    source: str
    units: List[UnitRange]


@router.post("/api/textbook-book/split")
def split_textbook(body: SplitBody, request: Request, authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    """원본 PDF를 단원별 페이지 범위로 물리 분할 → unit_<n>.pdf + manifest.json."""
    email = P._require_email(authorization)
    accounts.require_admin(request, email)   # 모든 사용자의 단원 교재를 바꾼다 — 관리자만(감사)
    src_fp = _safe_source(body.source)
    if not body.units:
        raise HTTPException(status_code=400, detail="단원 범위를 한 개 이상 입력하세요.")

    import fitz
    src = fitz.open(str(src_fp))
    total = src.page_count
    # 검증
    seen_n: set[int] = set()
    for u in body.units:
        if u.n in seen_n:
            src.close()
            raise HTTPException(status_code=400, detail=f"단원 번호 {u.n} 가 중복됩니다.")
        seen_n.add(u.n)
        if not (1 <= u.start <= u.end <= total):
            src.close()
            raise HTTPException(status_code=400,
                                detail=f"{u.n}단원 페이지 범위 오류: 1 ≤ 시작({u.start}) ≤ 끝({u.end}) ≤ 총 {total} 이어야 합니다.")

    prev_map = (_load_manifest() or {}).get("map", {})
    units_out: List[Dict[str, Any]] = []
    try:
        for u in sorted(body.units, key=lambda x: x.n):
            out = fitz.open()
            try:
                out.insert_pdf(src, from_page=u.start - 1, to_page=u.end - 1)
                fname = f"unit_{u.n}.pdf"
                out_fp = BOOK_DIR / fname
                out.save(str(out_fp), garbage=4, deflate=True)
            finally:
                out.close()
            units_out.append({
                "n": u.n, "label": u.label or f"{u.n}단원",
                "start": u.start, "end": u.end, "pages": u.end - u.start + 1,
                "size": out_fp.stat().st_size, "file": fname,
            })
            logger.info(f"[교재분할] {u.n}단원 p{u.start}-{u.end} → {fname} ({out_fp.stat().st_size//1024}KB)")
    finally:
        src.close()

    new_ns = {u["n"] for u in units_out}
    _drop_stale_slices(new_ns)
    # 사라진 교재 단원을 가리키는 연결은 뺀다(화면이 없는 파일을 열지 않게)
    prev_map = {k: v for k, v in (prev_map or {}).items() if _as_int(v) in new_ns}
    manifest = {
        "source": src_fp.name, "total_pages": total,
        "split_at": datetime.now(timezone.utc).isoformat(),
        "units": units_out, "map": prev_map,
    }
    _save_manifest(manifest)
    return manifest


def _as_int(v: Any) -> Optional[int]:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _drop_stale_slices(keep: set) -> None:
    """다시 분할한 뒤 옛 것을 지운다 — 새 manifest 에 없는 unit_N.pdf, 그리고 **모든** unit_N.vec.json
    (남은 단원도 페이지가 바뀌었을 수 있다; 다음 질문 때 새 슬라이스로 다시 만든다)."""
    for fp in BOOK_DIR.glob("unit_*.pdf"):
        m = re.fullmatch(r"unit_(\d+)\.pdf", fp.name)
        if m and int(m.group(1)) not in keep:
            try:
                fp.unlink()
                logger.info(f"[교재분할] 새 분할에 없는 옛 슬라이스 삭제: {fp.name}")
            except OSError as e:
                logger.warning(f"[교재분할] 옛 슬라이스 삭제 실패 {fp.name}: {e}")
    for vf in P._user_dir(_TB_BOOK_NS).glob("unit_*.vec.json"):
        try:
            vf.unlink()
            logger.info(f"[교재분할] 옛 슬라이스 색인 삭제: {vf.name}")
        except OSError as e:
            logger.warning(f"[교재분할] 옛 색인 삭제 실패 {vf.name}: {e}")


@router.get("/api/textbook-book/unit/{n}/file")
def get_unit_file(n: int, token: str = "", authorization: Optional[str] = Header(None)):
    """단원 슬라이스 PDF 서빙(iframe 용, ?token= 허용)."""
    auth_header = authorization or (f"Bearer {token}" if token else None)
    P._require_email(auth_header)
    fp = BOOK_DIR / f"unit_{n}.pdf"
    if not fp.exists():
        raise HTTPException(status_code=404, detail="해당 단원 교재가 없습니다.")
    return FileResponse(fp, media_type="application/pdf")


class MapBody(BaseModel):
    tutor_unit: int
    book_unit: int = 0   # 0 = 연결 해제


@router.post("/api/textbook-book/map")
def set_unit_map(body: MapBody, request: Request, authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    """튜터 단원(/unit/{id}) ↔ 교재 단원(unit_<n>) 매핑 저장."""
    email = P._require_email(authorization)
    accounts.require_admin(request, email)   # 전역 연결 — 관리자만(감사)
    manifest = _load_manifest()
    if not manifest:
        raise HTTPException(status_code=400, detail="먼저 교재를 분할하세요.")
    m = manifest.get("map") or {}
    if body.book_unit:
        m[str(body.tutor_unit)] = body.book_unit
    else:
        m.pop(str(body.tutor_unit), None)
    manifest["map"] = m
    _save_manifest(manifest)
    return {"tutor_unit": body.tutor_unit, "book_unit": body.book_unit, "map": m}


# ---------------------------------------------------------------------------
# 페이지 — 교재 분할 도구
# ---------------------------------------------------------------------------
_SPLIT_PAGE = r"""<!DOCTYPE html>
<html lang="ko"><head>
<meta charset="utf-8"/>
<title>교재 분할 · BDI Tutor</title>
<style>
/*__TOPBAR_CSS__*/
*{box-sizing:border-box;} body{margin:0;font-family:'Segoe UI','Malgun Gothic',sans-serif;background:#eef1f5;color:#1f2937;}
.ts-wrap{max-width:980px;margin:0 auto;padding:22px 20px 60px;}
.ts-card{background:#fff;border:1px solid #e3e8ef;border-radius:14px;padding:18px 20px;margin-bottom:16px;}
.ts-card h2{margin:0 0 4px;font-size:16px;} .ts-card .sub{color:#64748b;font-size:12.5px;margin-bottom:12px;line-height:1.6;}
.ts-path{font-family:Consolas,monospace;background:#f1f5f9;border:1px solid #e3e8ef;border-radius:8px;padding:7px 10px;font-size:12px;color:#334155;word-break:break-all;}
.ts-row{display:flex;align-items:center;gap:10px;flex-wrap:wrap;}
select,input{font-family:inherit;}
.ts-sel{border:1px solid #cbd5e1;border-radius:8px;padding:8px 10px;font-size:13px;min-width:280px;background:#fff;}
.ts-btn{background:#4f46e5;color:#fff;border:none;border-radius:9px;padding:9px 16px;cursor:pointer;font-weight:700;font-size:13px;}
.ts-btn.gray{background:#eef1f5;color:#475569;border:1px solid #e3e8ef;}
.ts-btn.green{background:#16a34a;}
.ts-btn:disabled{opacity:.5;cursor:not-allowed;}
table{width:100%;border-collapse:collapse;margin-top:6px;}
th,td{padding:7px 8px;border-bottom:1px solid #eef1f5;font-size:13px;text-align:left;}
th{color:#64748b;font-size:12px;font-weight:700;}
td input{border:1px solid #cbd5e1;border-radius:7px;padding:6px 8px;font-size:13px;}
td input.num{width:80px;} td input.lbl{width:100%;}
.tu-del{border:none;background:transparent;color:#cbd5e1;cursor:pointer;font-size:15px;}
.tu-del:hover{color:#ef4444;}
.ts-note{font-size:12px;color:#94a3b8;margin-top:8px;}
.ts-warn{color:#b45309;}
.mf-unit{display:flex;justify-content:space-between;border:1px solid #e3e8ef;border-radius:9px;padding:9px 11px;margin-bottom:6px;font-size:13px;}
.mf-unit a{color:#4f46e5;text-decoration:none;}
#tot{font-weight:800;color:#4f46e5;}
#ts-toast{position:fixed;bottom:24px;left:50%;transform:translateX(-50%);background:#1f2937;color:#fff;padding:10px 18px;border-radius:10px;font-size:13px;z-index:200;opacity:0;transition:opacity .2s;pointer-events:none;}
#ts-toast.show{opacity:.95;}
</style></head>
<body>
<!--__TOPBAR_HTML__-->
<div class="ts-wrap">
  <div class="ts-card">
    <h2>1) 원본 교재 PDF 선택</h2>
    <div class="sub">아래 폴더에 교재 PDF를 복사한 뒤 새로고침하면 목록에 나타납니다(브라우저 업로드 불필요).</div>
    <div class="ts-path" id="ts-inbox">…</div>
    <div class="ts-row" style="margin-top:10px">
      <select class="ts-sel" id="ts-source"><option value="">— 불러오는 중 —</option></select>
      <button class="ts-btn gray" id="ts-refresh">새로고침</button>
      <span id="ts-pages" class="ts-note"></span>
    </div>
  </div>

  <div class="ts-card">
    <h2>2) 단원별 페이지 범위</h2>
    <div class="sub">각 단원의 시작·끝 페이지를 입력하세요. 페이지는 원본 PDF 기준 1부터입니다.</div>
    <table><thead><tr><th style="width:60px">단원</th><th>이름</th><th style="width:96px">시작</th><th style="width:96px">끝</th><th style="width:60px">페이지</th><th style="width:30px"></th></tr></thead>
      <tbody id="ts-rows"></tbody></table>
    <div class="ts-row" style="margin-top:10px">
      <button class="ts-btn gray" id="ts-addrow">＋ 단원 추가</button>
      <span class="ts-note">총 <span id="tot">0</span>단원 · 원본 <span id="ts-total">?</span>페이지</span>
    </div>
    <div class="ts-row" style="margin-top:14px">
      <button class="ts-btn green" id="ts-split">분할 실행</button>
      <span class="ts-note ts-warn">대용량(수백 MB)은 1~3분 걸릴 수 있어요. 완료될 때까지 기다려 주세요.</span>
    </div>
  </div>

  <div class="ts-card">
    <h2>3) 현재 분할 결과</h2>
    <div class="sub">분할된 단원 슬라이스입니다. 단원 집중 모드에서 어떤 교재 단원을 볼지는 그 페이지에서 연결합니다.</div>
    <div id="ts-manifest"><div class="ts-note">아직 분할된 교재가 없습니다.</div></div>
  </div>
</div>
<div id="ts-toast"></div>
/*__TOPBAR_SCRIPT__*/
<script>
(function(){
  var TOKEN=localStorage.getItem('bdi_access_token')||'';
  if(!TOKEN){ location.href='/chat'; return; }
  function api(url,opts){ opts=opts||{}; opts.headers=Object.assign({'Authorization':'Bearer '+TOKEN},opts.headers||{});
    return fetch(url,opts).then(function(r){ if(r.status===401){location.href='/chat';throw new Error('인증');}
      if(!r.ok) return r.json().then(function(e){throw new Error(e.detail||('오류 '+r.status));},function(){throw new Error('오류 '+r.status);});
      return r.json(); }); }
  function esc(s){ return (s==null?'':String(s)).replace(/[&<>"]/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c];}); }
  var _tt; function toast(m){ var t=document.getElementById('ts-toast'); t.textContent=m; t.classList.add('show'); clearTimeout(_tt); _tt=setTimeout(function(){t.classList.remove('show');},3200); }
  var INBOX=[];

  async function loadInbox(){
    try{ var d=await api('/api/textbook-book/inbox'); }catch(e){ toast('inbox 로드 실패: '+e.message); return; }
    document.getElementById('ts-inbox').textContent=d.inbox_dir;
    INBOX=d.items||[];
    var sel=document.getElementById('ts-source');
    sel.innerHTML='<option value="">— 교재 PDF 선택 —</option>'+INBOX.map(function(it){
      return '<option value="'+esc(it.name)+'">'+esc(it.name)+' ('+Math.round(it.size/1048576)+'MB'+(it.pages?(', '+it.pages+'p'):'')+')</option>'; }).join('');
    if(!INBOX.length) sel.innerHTML='<option value="">(폴더에 PDF가 없습니다)</option>';
  }
  document.getElementById('ts-refresh').onclick=loadInbox;
  document.getElementById('ts-source').addEventListener('change', function(){
    var it=INBOX.filter(function(x){return x.name===this.value;}.bind(this))[0];
    var p=it&&it.pages?it.pages:null;
    document.getElementById('ts-pages').textContent=p?('총 '+p+'페이지'):'';
    document.getElementById('ts-total').textContent=p||'?';
  });

  function rowHtml(n,label,s,e){
    return '<tr data-n="'+n+'"><td><input class="num" type="number" min="1" value="'+n+'" data-f="n"/></td>'+
      '<td><input class="lbl" value="'+esc(label||(n+'단원'))+'" data-f="label"/></td>'+
      '<td><input class="num" type="number" min="1" value="'+(s||'')+'" data-f="start"/></td>'+
      '<td><input class="num" type="number" min="1" value="'+(e||'')+'" data-f="end"/></td>'+
      '<td class="pg">'+((s&&e)?(e-s+1):'')+'</td>'+
      '<td><button class="tu-del" title="삭제">🗑</button></td></tr>';
  }
  function renderRows(units){
    var tb=document.getElementById('ts-rows');
    if(!units||!units.length){ units=[]; for(var i=1;i<=7;i++) units.push({n:i,label:i+'단원'}); }
    tb.innerHTML=units.map(function(u){return rowHtml(u.n,u.label,u.start,u.end);}).join('');
    updateTot();
  }
  function updateTot(){ document.getElementById('tot').textContent=document.querySelectorAll('#ts-rows tr').length; }
  document.getElementById('ts-rows').addEventListener('input', function(e){
    var tr=e.target.closest('tr'); if(!tr) return;
    var s=parseInt(tr.querySelector('[data-f=start]').value,10), en=parseInt(tr.querySelector('[data-f=end]').value,10);
    tr.querySelector('.pg').textContent=(!isNaN(s)&&!isNaN(en)&&en>=s)?(en-s+1):'';
  });
  document.getElementById('ts-rows').addEventListener('click', function(e){
    var d=e.target.closest('.tu-del'); if(d){ d.closest('tr').remove(); updateTot(); } });
  document.getElementById('ts-addrow').onclick=function(){
    var n=document.querySelectorAll('#ts-rows tr').length+1;
    document.getElementById('ts-rows').insertAdjacentHTML('beforeend', rowHtml(n,'',null,null)); updateTot();
  };

  document.getElementById('ts-split').onclick=async function(){
    var source=document.getElementById('ts-source').value;
    if(!source){ toast('원본 교재 PDF를 선택하세요.'); return; }
    var units=[]; var bad=false;
    Array.prototype.forEach.call(document.querySelectorAll('#ts-rows tr'), function(tr){
      var n=parseInt(tr.querySelector('[data-f=n]').value,10);
      var label=tr.querySelector('[data-f=label]').value.trim();
      var s=parseInt(tr.querySelector('[data-f=start]').value,10);
      var en=parseInt(tr.querySelector('[data-f=end]').value,10);
      if(isNaN(n)||isNaN(s)||isNaN(en)){ bad=true; return; }
      units.push({n:n,label:label,start:s,end:en});
    });
    if(bad||!units.length){ toast('모든 단원의 번호·시작·끝 페이지를 채우세요.'); return; }
    var btn=this; btn.disabled=true; toast('분할 중… 수백 MB는 1~3분 걸릴 수 있어요');
    try{
      var d=await api('/api/textbook-book/split',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({source:source,units:units})});
      toast('분할 완료: '+d.units.length+'개 단원'); renderManifest(d);
    }catch(e){ toast('분할 실패: '+e.message); }
    btn.disabled=false;
  };

  function renderManifest(mf){
    var host=document.getElementById('ts-manifest');
    if(!mf||!(mf.units||[]).length){ host.innerHTML='<div class="ts-note">아직 분할된 교재가 없습니다.</div>'; return; }
    host.innerHTML='<div class="ts-note" style="margin-bottom:8px">원본: '+esc(mf.source||'')+' · 총 '+(mf.total_pages||'?')+'페이지</div>'+
      mf.units.map(function(u){
        return '<div class="mf-unit"><span>'+esc(u.label)+' &nbsp;<span class="ts-note">p'+u.start+'–'+u.end+' · '+u.pages+'p · '+Math.round(u.size/1048576*10)/10+'MB</span></span>'+
          '<a href="/api/textbook-book/unit/'+u.n+'/file?token='+encodeURIComponent(TOKEN)+'" target="_blank">미리보기 ↗</a></div>';
      }).join('');
  }
  async function loadManifest(){
    try{ var mf=await api('/api/textbook-book/manifest'); }catch(e){ return; }
    renderManifest(mf);
    if(mf&&(mf.units||[]).length){ renderRows(mf.units); if(mf.source){ /* keep */ } }
  }

  renderRows(null);
  loadInbox();
  loadManifest();
})();
</script>
</body></html>"""


@router.get("/textbook-split", response_class=HTMLResponse)
def textbook_split_page() -> str:
    return inject_topbar(_SPLIT_PAGE)
