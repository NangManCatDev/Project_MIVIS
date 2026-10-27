# -*- coding: utf-8 -*-
"""MivisApp 의 소스 전부 — main/app.py 와 그 조각(main/app_parts/*.py).

배선(콜백 등록·메서드 존재)을 소스에서 확인하는 시험들이 쓴다. MivisApp 을 기능별 mixin 으로 나눈 뒤
'main/app.py 에 있는가'는 '이 클래스의 소스 어딘가에 있는가'가 됐다.
"""
import glob
import io
import os

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def app_source() -> str:
    paths = [os.path.join(_ROOT, "main", "app.py")] + sorted(
        glob.glob(os.path.join(_ROOT, "main", "app_parts", "*.py")))
    return "\n".join(io.open(p, encoding="utf-8").read() for p in paths)
