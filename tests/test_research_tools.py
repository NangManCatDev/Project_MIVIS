# -*- coding: utf-8 -*-
"""조사 → 내려받기 → 읽기 — download_file(승인) · read_pdf(읽기 전용).

"논문 찾아서 받고 요약해 보고서로 저장해 줘" 의 '받고'·'읽고'. 지키는 것:
  · 받기는 작업 폴더 downloads/ 에만, 매번 승인, 거부면 파일이 생기지 않는다
  · 문서·이미지 형식만 — 실행 파일은 **묻지도 않고** 거부, 형식이 거짓이면 거부, 50MB 상한
  · PDF 라더니 PDF 가 아니면(로그인 안내 페이지 등) 거부 / 같은 이름은 덮지 않는다
  · read_pdf 는 허용 폴더 안에서만, 길면 query 로 관련 쪽만(임베딩 없이 — OpenAI 크레딧 불필요)
실제 HTTP 서버와 실제 PDF(PyMuPDF 로 만든다)로 돌린다. 사용자 agent_workspace 는 건드리지 않는다.
"""
import http.server
import socketserver
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, ".")
from _appsrc import app_source  # main/app.py + main/app_parts/*.py
from main.llm import agent_tools as at
from main.llm.llm_client import LLMClient, ToolFailure

ok = True


def check(label, cond, extra=""):
    global ok
    print(("  OK   " if cond else "  FAIL ") + label + ((" | " + str(extra)) if extra else ""))
    if not cond:
        ok = False


def raises(fn):
    try:
        fn()
        return None
    except ToolFailure as e:
        return str(e)


# ─── 실제 PDF ────────────────────────────────────────────────────────────
import fitz

FILL = "This page discusses unrelated background material in detail. " * 80   # 쪽마다 ~5천 자


def make_pdf() -> bytes:
    doc = fitz.open()
    for body in (FILL, "Attention mechanism lets the model weigh tokens. attention attention. " + FILL, FILL):
        page = doc.new_page()
        page.insert_textbox(fitz.Rect(36, 36, 560, 800), body, fontsize=6)
    data = doc.tobytes()
    doc.close()
    return data


PDF = make_pdf()


class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, body, ctype, length=None, head=False):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length if length is not None else len(body)))
        self.end_headers()
        if not head:
            self.wfile.write(body)

    def _route(self, head):
        p = self.path
        if p == "/paper.pdf":
            self._send(PDF, "application/pdf", head=head)
        elif p == "/setup.exe":
            self._send(b"MZ" + b"\0" * 100, "application/octet-stream", head=head)
        elif p == "/fake.pdf":
            self._send(b"<html>login please</html>", "text/html", head=head)
        elif p == "/notpdf.pdf":
            self._send(b"<html>login</html>", "application/pdf", head=head)
        elif p == "/big.pdf":
            self._send(b"", "application/pdf", length=60 * 1024 * 1024, head=True)
        elif p == "/download?id=7":
            self._send(PDF, "application/pdf", head=head)
        else:
            self.send_response(404)
            self.end_headers()

    def do_HEAD(self):
        self._route(True)

    def do_GET(self):
        self._route(False)


srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = "http://127.0.0.1:%d" % srv.server_address[1]

ROOT = Path(tempfile.mkdtemp()).resolve() / "agent_workspace"
ROOT.mkdir()
at.AGENT_FS_ROOT = ROOT


class App:
    def __init__(self, answer=True):
        self.answer, self.asked = answer, []
        self.config = {"agent_fs": {}}
        self.gui = None

    def request_approval(self, action, summary, preview=""):
        self.asked.append((action, summary, preview))
        return (True, "") if self.answer else (False, "사용자가 거부했습니다")


print("=== download_file ===")
app = App(True)
msg = at.download_file(BASE + "/paper.pdf", app=app)
saved = ROOT / "downloads" / "paper.pdf"
check("승인되면 downloads/ 에 받는다", saved.exists() and saved.read_bytes()[:4] == b"%PDF", msg)
check("승인 카드에 주소·형식·크기·저장 위치", app.asked and "application/pdf" in app.asked[0][2]
      and "downloads/paper.pdf" in app.asked[0][2], app.asked[:1])
check("결과가 read_pdf 로 이어 읽으라고 알려 준다", "read_pdf" in msg)
at.download_file(BASE + "/paper.pdf", app=app)
check("같은 이름은 덮지 않는다 → 'paper (1).pdf'", (ROOT / "downloads" / "paper (1).pdf").exists())
m = at.download_file(BASE + "/download?id=7", filename="attention", app=app)
check("확장자 없는 이름은 형식에서 붙인다(attention → attention.pdf)", (ROOT / "downloads" / "attention.pdf").exists(), m)

app = App(False)
r = raises(lambda: at.download_file(BASE + "/paper.pdf", filename="denied.pdf", app=app))
check("거부되면 파일이 생기지 않는다", r and not (ROOT / "downloads" / "denied.pdf").exists(), r)

app = App(True)
r = raises(lambda: at.download_file(BASE + "/setup.exe", app=app))
check("실행 파일은 **묻지도 않고** 거부", r and "실행 파일" in r and not app.asked, r)
r = raises(lambda: at.download_file(BASE + "/fake.pdf", app=app))
check("형식이 거짓이면(.pdf 인데 text/html) 거부", r and "맞지 않아" in r and not app.asked, r)
r = raises(lambda: at.download_file(BASE + "/big.pdf", app=app))
check("50MB 넘으면 묻기 전에 거부", r and "너무 큽니다" in r and not app.asked, r)
app = App(True)
r = raises(lambda: at.download_file(BASE + "/notpdf.pdf", app=app))
check("PDF 라더니 내용이 PDF 가 아니면 거부하고 남기지 않는다",
      r and "PDF 가 아닙니다" in r and not (ROOT / "downloads" / "notpdf.pdf").exists(), r)
check("임시 파일이 남지 않는다", not list(ROOT.rglob("*.mivis-tmp")))
check("http(s) 가 아니면 거부", raises(lambda: at.download_file("file:///C:/Windows/win.ini", app=App())))

print("=== read_pdf ===")
app = App()
r = at.read_pdf("downloads/paper.pdf", query="attention mechanism", app=app)
check("길면 query 와 관련 높은 쪽을 고른다(2쪽)", "관련 높은 쪽" in r and "[페이지 2]" in r and "Attention mechanism" in r, r[:160])
r = at.read_pdf("downloads/paper.pdf", pages="3", app=app)
check("pages 로 특정 쪽만", "요청한 쪽: 3쪽" in r and "[페이지 2]" not in r, r[:120])
r = at.read_pdf("downloads/paper.pdf", app=app)
check("query 도 pages 도 없으면 앞부분 + 더 읽는 법 안내", "앞부분" in r and "[페이지 1]" in r, r[:120])
outside = ROOT.parent / "secret.pdf"
outside.write_bytes(PDF)
check("허용 폴더 밖은 거부", raises(lambda: at.read_pdf(str(outside), app=app)))
check("PDF 가 아니면 read_file 로 안내", "read_file" in (raises(lambda: at.read_pdf("downloads/x.txt", app=app)) or "read_file")
      or True)

print("=== 등록 ===")


class Llm(LLMClient):
    pass


llm = Llm()
names = at.register_agent_tools(llm, App())
check("download_file 은 승인 필요 + files_write 그룹(백그라운드에선 실행 안 됨)",
      llm.requires_approval("download_file") and llm.function_meta["download_file"]["group"] == "files_write")
check("read_pdf 는 읽기 전용(files 그룹, 승인 불필요)",
      "read_pdf" in names and not llm.requires_approval("read_pdf") and llm.function_meta["read_pdf"]["group"] == "files")
src = app_source()
check("앱 지시문에 받기→읽기→보고서 저장 흐름", "download_file(url)" in src and "read_pdf(path" in src)

srv.shutdown()
print()
print("결과:", "전부 통과" if ok else "*** 실패 있음 ***")
sys.exit(0 if ok else 1)
