"""
지도 위치 선택 모듈
로컬 HTTP 서버 + 브라우저를 통해 Naver Maps에서 위치를 선택하고 좌표를 반환합니다.
"""
import json
import logging
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Optional, Tuple
from urllib.parse import parse_qs, urlparse

logger = logging.getLogger(__name__)

_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="UTF-8">
  <title>{title}</title>
  <script type="text/javascript"
    src="https://openapi.map.naver.com/openapi/v3/maps.js?ncpClientId={ncp_client_id}&submodules=geocoder">
  </script>
  <style>
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{ font-family: 'Segoe UI', sans-serif; background: #1a1a2e; color: #eee; height: 100vh; display: flex; flex-direction: column; }}
    #toolbar {{
      display: flex; align-items: center; gap: 8px;
      padding: 10px 14px; background: #16213e; border-bottom: 1px solid #0f3460;
      flex-shrink: 0;
    }}
    #search-input {{
      flex: 1; padding: 7px 12px; border-radius: 4px; border: 1px solid #0f3460;
      background: #0f3460; color: #eee; font-size: 14px; outline: none;
    }}
    #search-input:focus {{ border-color: #4af; }}
    .btn {{
      padding: 7px 16px; border: none; border-radius: 4px; cursor: pointer;
      font-size: 13px; font-weight: bold;
    }}
    #btn-search {{ background: #0f3460; color: #4af; }}
    #btn-search:hover {{ background: #1a4a80; }}
    #btn-confirm {{
      background: #4af; color: #000; opacity: 0.4; cursor: not-allowed;
    }}
    #btn-confirm.active {{ opacity: 1; cursor: pointer; }}
    #btn-confirm.active:hover {{ background: #2bd; }}
    #status {{
      font-size: 12px; color: #aaa; white-space: nowrap; overflow: hidden;
      text-overflow: ellipsis; max-width: 320px;
    }}
    #map {{ flex: 1; }}
    #overlay {{
      display: none; position: fixed; inset: 0;
      background: rgba(0,0,0,0.75); z-index: 999;
      flex-direction: column; align-items: center; justify-content: center;
    }}
    #overlay.show {{ display: flex; }}
    #overlay-box {{
      background: #16213e; border: 1px solid #4af; border-radius: 8px;
      padding: 36px 48px; text-align: center;
    }}
    #overlay-box h2 {{ color: #4af; margin-bottom: 12px; }}
    #overlay-box p {{ color: #ccc; font-size: 14px; }}
  </style>
</head>
<body>
  <div id="toolbar">
    <input id="search-input" type="text" placeholder="주소나 장소명을 검색하거나, 지도를 클릭해 위치를 선택하세요" />
    <button class="btn" id="btn-search" onclick="doSearch()">검색</button>
    <span id="status">지도를 클릭해 위치를 선택하세요</span>
    <button class="btn" id="btn-confirm" onclick="confirmSelection()">선택 완료</button>
  </div>
  <div id="map"></div>

  <div id="overlay">
    <div id="overlay-box">
      <h2>✓ 위치가 선택되었습니다</h2>
      <p id="overlay-addr"></p>
      <p style="margin-top:12px; color:#888;">이 창을 닫아도 됩니다.</p>
    </div>
  </div>

  <script>
    var map = new naver.maps.Map('map', {{
      center: new naver.maps.LatLng({init_lat}, {init_lng}),
      zoom: 14,
      mapTypeId: naver.maps.MapTypeId.NORMAL
    }});

    var marker = null;
    var selectedLat = null, selectedLng = null, selectedAddress = '';

    // 지도 클릭 → 마커 + 역지오코딩
    naver.maps.Event.addListener(map, 'click', function(e) {{
      selectedLat = e.coord.lat();
      selectedLng = e.coord.lng();
      placeMarker(e.coord);
      setStatus('좌표: ' + selectedLat.toFixed(6) + ', ' + selectedLng.toFixed(6));
      selectedAddress = selectedLat.toFixed(6) + ', ' + selectedLng.toFixed(6);
      document.getElementById('btn-confirm').classList.add('active');

      // 역지오코딩
      naver.maps.Service.reverseGeocode({{
        coords: e.coord,
        orders: [naver.maps.Service.OrderType.ROAD_ADDR, naver.maps.Service.OrderType.ADDR]
      }}, function(status, response) {{
        if (status === naver.maps.Service.Status.OK) {{
          var results = response.v2 && response.v2.results;
          if (results && results.length > 0) {{
            var r = results[0];
            var area = (r.region && r.region.area1) ? r.region.area1.name : '';
            var area2 = (r.region && r.region.area2) ? r.region.area2.name : '';
            var area3 = (r.region && r.region.area3) ? r.region.area3.name : '';
            var land = r.land || {{}};
            var roadName = land.name || '';
            var buildingNo = land.number1 ? land.number1 + (land.number2 ? '-' + land.number2 : '') : '';
            var addr = [area, area2, area3, roadName, buildingNo].filter(Boolean).join(' ');
            if (addr) {{
              selectedAddress = addr;
              setStatus(addr);
            }}
          }}
        }}
      }});
    }});

    function placeMarker(coord) {{
      if (marker) marker.setMap(null);
      marker = new naver.maps.Marker({{ position: coord, map: map }});
    }}

    function setStatus(text) {{
      document.getElementById('status').textContent = text;
    }}

    function doSearch() {{
      var query = document.getElementById('search-input').value.trim();
      if (!query) return;
      naver.maps.Service.geocode({{ query: query }}, function(status, response) {{
        if (status !== naver.maps.Service.Status.OK || !response.v2.addresses.length) {{
          setStatus('주소를 찾을 수 없습니다: ' + query);
          return;
        }}
        var item = response.v2.addresses[0];
        selectedLat = parseFloat(item.y);
        selectedLng = parseFloat(item.x);
        selectedAddress = item.roadAddress || item.jibunAddress || query;
        var coord = new naver.maps.LatLng(selectedLat, selectedLng);
        map.setCenter(coord);
        map.setZoom(16);
        placeMarker(coord);
        setStatus(selectedAddress);
        document.getElementById('btn-confirm').classList.add('active');
      }});
    }}

    function confirmSelection() {{
      if (selectedLat === null) return;
      fetch('/select', {{
        method: 'POST',
        headers: {{'Content-Type': 'application/json'}},
        body: JSON.stringify({{lat: selectedLat, lng: selectedLng, address: selectedAddress}})
      }}).then(function() {{
        document.getElementById('overlay-addr').textContent = selectedAddress;
        document.getElementById('overlay').classList.add('show');
        document.getElementById('btn-confirm').classList.remove('active');
      }}).catch(function(e) {{
        setStatus('오류: ' + e);
      }});
    }}

    document.getElementById('search-input').addEventListener('keydown', function(e) {{
      if (e.key === 'Enter') doSearch();
    }});
  </script>
</body>
</html>
"""


class _PickerHandler(BaseHTTPRequestHandler):
    """로컬 HTTP 핸들러"""
    result: Optional[dict] = None
    event: Optional[threading.Event] = None
    html: str = ""

    def log_message(self, format, *args):
        pass  # suppress access log

    def do_GET(self):
        if self.path == "/" or self.path.startswith("/?"):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(_PickerHandler.html.encode("utf-8"))
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        if self.path == "/select":
            try:
                length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(length)
                data = json.loads(body)
                _PickerHandler.result = data
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"ok":true}')
            except Exception as e:
                logger.error(f"map_picker POST 오류: {e}")
                self.send_response(500)
                self.end_headers()
            finally:
                if _PickerHandler.event:
                    _PickerHandler.event.set()
        else:
            self.send_response(404)
            self.end_headers()


def open_map_picker(
    ncp_client_id: str,
    title: str = "위치 선택",
    init_lat: float = 37.5665,
    init_lng: float = 126.9780,
    timeout: int = 300,
    port: int = 54321,
) -> Tuple[Optional[float], Optional[float], Optional[str]]:
    """
    브라우저 Naver Maps에서 위치를 선택하고 (lat, lng, address)를 반환합니다.

    Args:
        ncp_client_id: 네이버 클라우드 플랫폼 Maps API Client ID
        title: 창 제목
        init_lat: 초기 지도 중심 위도
        init_lng: 초기 지도 중심 경도
        timeout: 최대 대기 시간 (초)

    Returns:
        (lat, lng, address) 또는 (None, None, None) if cancelled/timeout
    """
    event = threading.Event()
    _PickerHandler.result = None
    _PickerHandler.event = event
    _PickerHandler.html = _HTML_TEMPLATE.format(
        title=title,
        ncp_client_id=ncp_client_id,
        init_lat=init_lat,
        init_lng=init_lng,
    )

    server = HTTPServer(("127.0.0.1", port), _PickerHandler)

    server_thread = threading.Thread(target=_serve_until_done, args=(server, event), daemon=True)
    server_thread.start()

    url = f"http://127.0.0.1:{port}/"
    logger.info(f"지도 선택 서버 시작: {url}")
    webbrowser.open(url)

    # 사용자가 선택할 때까지 대기
    event.wait(timeout=timeout)
    server.shutdown()

    result = _PickerHandler.result
    if result:
        return result.get("lat"), result.get("lng"), result.get("address", "")
    return None, None, None


def _serve_until_done(server: HTTPServer, event: threading.Event):
    """event가 set될 때까지 서버 요청 처리"""
    while not event.is_set():
        server.handle_request()
