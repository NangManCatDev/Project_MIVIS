"""공통 상단바(topbar) 헤더 — 모든 페이지가 import 해서 사용한다.

여기 한 곳을 수정하면 /home, /history-view, /chat, /pdf-study, /admin/prompts,
/admin/db 가 동시에 갱신된다.
"""
from __future__ import annotations

from typing import Iterable, Tuple

NavLink = Tuple[str, str]

NAV_LINKS_FULL: list[NavLink] = [
    ("/home", "홈"),
    ("/chat", "튜터 채팅"),
    ("/pdf-study", "PDF 학습"),
    ("/textbook-study", "기출 모아풀기"),
    ("/textbook-split", "교재 분할"),
    ("/diagnostic", "진단평가"),
    ("/history-view", "학습 기록"),
    ("/admin/prompts", "프롬프트 관리"),
    ("/admin/db", "DB 상태"),
]

NAV_LINKS_ADMIN: list[NavLink] = [
    ("/chat", "튜터 채팅"),
    ("/admin/prompts", "프롬프트 관리"),
    ("/admin/db", "DB 상태"),
]


TOPBAR_CSS = """
.topbar { display:flex; align-items:center; gap:1.25rem; padding:0.85rem 1.5rem;
          background:linear-gradient(135deg,#667eea 0%,#764ba2 100%);
          color:#fff; box-shadow:0 2px 10px rgba(0,0,0,0.12); flex-shrink:0; }
.topbar .brand { font-weight:700; font-size:1.1rem; }
.topbar nav { display:flex; gap:0.4rem; flex:1; }
.topbar nav a { color:#fff; text-decoration:none; padding:0.45rem 0.95rem;
                border-radius:20px; font-size:0.88rem; font-weight:500;
                background:rgba(255,255,255,0.1); border:1px solid rgba(255,255,255,0.25);
                transition:all 0.15s; }
.topbar nav a:hover { background:rgba(255,255,255,0.25); }
.topbar nav a.active { background:rgba(255,255,255,0.3); font-weight:600; }
.topbar .user { font-size:0.85rem; opacity:0.9; display:flex; align-items:center; gap:0.75rem; }
.topbar .user button { background:rgba(255,255,255,0.18); border:1px solid rgba(255,255,255,0.4);
                       color:#fff; padding:0.35rem 0.85rem; border-radius:18px; cursor:pointer; font-size:0.8rem; }
.topbar .user button:hover { background:rgba(255,255,255,0.3); }
"""


def topbar_html(links: Iterable[NavLink] | None = None) -> str:
    """공용 상단바 HTML. links 가 None 이면 일반 사용자용 6 링크."""
    items = list(links) if links is not None else NAV_LINKS_FULL
    nav_items = "\n    ".join(f'<a href="{href}">{label}</a>' for href, label in items)
    return f"""<div class="topbar">
  <div class="brand">🎓 BDI Tutor</div>
  <nav id="navBar">
    {nav_items}
  </nav>
  <div class="user" id="userBar"></div>
</div>"""


TOPBAR_SCRIPT = """
(function() {
  var EMAIL = localStorage.getItem('bdi_user_email') || '';
  var bar = document.getElementById('userBar');
  if (bar) {
    bar.innerHTML = (EMAIL ? '<span>' + EMAIL + '</span>' : '') +
      '<button onclick="bdiLogout()">로그아웃</button>';
  }
  document.querySelectorAll('#navBar a').forEach(function(a) {
    var href = a.getAttribute('href');
    if (href === location.pathname) {
      a.classList.add('active');
    } else if (href !== '/' && href !== '/chat' && location.pathname.startsWith(href)) {
      a.classList.add('active');
    }
  });
})();
window.bdiLogout = function() {
  var TOKEN = localStorage.getItem('bdi_access_token') || '';
  if (TOKEN) {
    fetch('/auth/logout', { method:'POST', headers:{'Authorization':'Bearer '+TOKEN} }).catch(function(){});
  }
  localStorage.removeItem('bdi_access_token');
  localStorage.removeItem('bdi_user_email');
  location.href = '/chat';
};
"""


def inject_topbar(html: str, links: Iterable[NavLink] | None = None) -> str:
    """raw 문자열 템플릿에 placeholder 를 채워 넣는다.

    템플릿에 다음 3 개의 placeholder 를 포함시키면 된다:
      /*__TOPBAR_CSS__*/
      <!--__TOPBAR_HTML__-->
      /*__TOPBAR_SCRIPT__*/
    """
    return (
        html.replace("/*__TOPBAR_CSS__*/", TOPBAR_CSS)
            .replace("<!--__TOPBAR_HTML__-->", topbar_html(links))
            .replace("/*__TOPBAR_SCRIPT__*/", TOPBAR_SCRIPT)
    )
