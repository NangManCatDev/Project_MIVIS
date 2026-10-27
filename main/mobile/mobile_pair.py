"""main/mobile/mobile_pair.py — 폰 페어링 QR.

왜 필요한가
-----------
지금까지 폰에 주소와 43자 토큰을 **손으로** 옮겨 적었다. 그 한 단계에서 실제로 세 번
틀렸다 — `127.0.0.1` 을 그대로 두고(폰 자신을 가리킨다), 포트를 빠뜨리고(80 으로 간다),
그때마다 화면에는 "PC 에 닿지 않음" 한 줄만 떴다. 사람이 옮겨 적는 한 이 실수는 계속
난다. QR 로 주면 옮겨 적을 것이 없어져서 **그 실수 자체가 불가능해진다.**

QR 은 어떻게 만드나
-------------------
새 의존성을 들이지 않는다. OpenCV(cv2)가 이미 이 프로젝트에 있고 인코더와 **디코더가
둘 다** 있어서, 만든 QR 을 곧바로 되읽어 검증할 수 있다(tests/test_mobile_pair.py 가
그렇게 한다). 그림만 만들어 놓고 "스캔되겠지" 하고 믿지 않아도 된다.

⚠ **여백을 직접 두르지 마라.** cv2 인코더의 출력에는 조용한 여백(quiet zone) 4모듈이
  이미 들어 있다(33모듈 QR 이 41×41 로 나온다 = 33+4+4). 거기에 여백을 한 번 더 두르면
  cv2 디텍터가 오히려 못 찾는다 — 실측으로 확인했다. 화면에서 더 넉넉한 흰 테두리가
  필요하면 CSS 로 준다. 그림에 굽지 않아야 아래 왕복 검증이 성립한다.

⚠ 확대는 최근접(kron)으로 한다. 보간하면 모듈 경계에 중간색이 생겨 임계값이 흔들린다.

⚠ 이 QR 은 토큰을 담는다. 화면에 띄우는 것은 곧 토큰을 띄우는 것이다. 그래서 설정
  화면은 기본으로 감춰 두고 누를 때만 보여 준다.
"""
from __future__ import annotations

import base64
import logging
from typing import Any, Dict
from urllib.parse import quote, urlencode

logger = logging.getLogger(__name__)

# 폰 앱이 매니페스트에 등록한 스킴. 아무 QR 스캐너(삼성 카메라 포함)로 찍어도
# 안드로이드가 이 스킴을 보고 MIVIS 앱을 연다 — 앱에 카메라 코드를 넣지 않아도 된다.
PAIR_SCHEME = "mivis"
PAIR_HOST = "pair"

DEFAULT_SCALE = 8      # 모듈 하나를 몇 픽셀로 그릴지


def pair_url(base_url: str, token: str) -> str:
    """폰이 받을 딥링크. `mivis://pair?u=<주소>&t=<토큰>`.

    값은 전부 퍼센트 인코딩한다 — 주소에 `:` 와 `/` 가, 토큰에 `-` 와 `_` 가 들어간다
    (token_urlsafe). 인코딩하지 않으면 스캐너마다 다르게 잘린다.
    """
    return "%s://%s?%s" % (
        PAIR_SCHEME, PAIR_HOST,
        urlencode({"u": base_url, "t": token}, quote_via=quote),
    )


def qr_png(text: str, scale: int = DEFAULT_SCALE) -> bytes:
    """텍스트를 QR PNG 바이트로. 실패하면 예외를 올린다(호출부가 사유를 전한다)."""
    import cv2
    import numpy as np

    # 출력에는 여백 4모듈이 이미 포함돼 있다 — 더 두르지 않는다(위 주석 참조).
    img = cv2.QRCodeEncoder.create().encode(text)      # 0/255 흑백
    if img is None or not getattr(img, "size", 0):
        raise RuntimeError("QR 인코딩 실패")

    big = np.kron(img, np.ones((scale, scale), dtype=np.uint8))    # 최근접 확대
    ok, buf = cv2.imencode(".png", big)
    if not ok:
        raise RuntimeError("PNG 인코딩 실패")
    return buf.tobytes()


def decode_png(png: bytes) -> str:
    """QR PNG 를 다시 읽는다. 테스트가 '진짜 스캔되는가'를 확인하는 통로다.

    검증을 위해서만 존재하지만 프로덕션 코드에 둔다 — 테스트에만 두면 인코딩 쪽을
    고칠 때 같이 고쳐지지 않는다.
    """
    import cv2
    import numpy as np

    arr = cv2.imdecode(np.frombuffer(png, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
    if arr is None:
        return ""
    data, _pts, _rect = cv2.QRCodeDetector().detectAndDecode(arr)
    return data or ""


def build(base_url: str, token: str, scale: int = DEFAULT_SCALE) -> Dict[str, Any]:
    """설정 화면이 그대로 <img src> 에 넣을 수 있는 형태로.

    데이터 URI 로 돌려준다 — 파일로 떨어뜨리면 토큰이 담긴 그림이 디스크에 남고,
    누가 지울지가 또 하나의 문제가 된다. 메모리에서 화면으로 바로 간다.
    """
    if not base_url:
        return {"ok": False, "error": "PC 의 tailnet 주소를 아직 모릅니다."}
    if not token:
        return {"ok": False, "error": "mobile.token 이 비어 있습니다."}
    text = pair_url(base_url, token)
    try:
        png = qr_png(text, scale=scale)
    except ImportError:
        return {"ok": False, "error": "QR 생성에 opencv(cv2) 가 필요합니다."}
    except Exception as e:
        logger.error("QR 생성 실패: %s", e, exc_info=True)
        return {"ok": False, "error": str(e)}
    return {
        "ok": True,
        "data_url": "data:image/png;base64," + base64.b64encode(png).decode("ascii"),
        # 토큰 자체는 돌려주지 않는다. 화면이 알아야 할 것은 '만들어졌다'는 사실뿐이다.
        "url": base_url,
        "bytes": len(png),
    }
