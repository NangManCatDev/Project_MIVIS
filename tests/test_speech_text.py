# -*- coding: utf-8 -*-
"""TTS 로 가는 글에서 마크다운을 걷는다(speech_text.clean_for_speech).

지키는 것:
  · 표시 기호(** # - > | ``` 등)는 지우고 글자 내용은 남긴다. 주소·코드 블록·HTML 은 지운다.
  · 낱말 속 밑줄(snake_case)·곱셈 같은 홑 별표는 건드리지 않는다.
  · 두 번 돌려도 같다(일본어 대사 정리 → synthesize 입구, 두 번 지난다).
  · 일본어 대사 정리(voice_agent)가 '/' 를 지워 링크가 'https:x.coma' 로 망가지던 것 — 마크다운이 먼저.
  · synthesize 는 걷어낸 글을 엔진에 보낸다. 걷고 나서 말할 게 없으면 무음 알림 없이 건너뛴다.
"""
import sys

sys.path.insert(0, ".")
from main.speech.speech_text import clean_for_speech as C

ok = True


def check(label, got, want):
    global ok
    good = got == want
    print(("  OK   " if good else "  FAIL ") + label + ("" if good else " | got=%r want=%r" % (got, want)))
    if not good:
        ok = False


print("=== 강조·취소선 ===")
check("**굵게**", C("오늘은 **부대찌개** 어떠세요?"), "오늘은 부대찌개 어떠세요?")
check("__굵게__ · *기울임* · _기울임_", C("__가__ *나* _다_"), "가 나 다")
check("겹친 강조 ***굵은 기울임***", C("***정말*** 좋아요"), "정말 좋아요")
check("~~취소~~", C("~~어제~~ 오늘"), "어제 오늘")
check("일본어 강조", C("今夜は**プデチゲ**はどう？"), "今夜はプデチゲはどう？")

print("=== 줄 단위 표시 ===")
check("# 제목", C("# 오늘의 요약\n내용이에요."), "오늘의 요약 내용이에요.")
check("목록(-, *, +, 1.)", C("- 사과\n* 배\n+ 감\n1. 귤\n2) 밤"), "사과 배 감 귤 밤")
check("할 일 목록", C("- [ ] 장보기\n- [x] 청소"), "장보기 청소")
check("> 인용", C("> 그가 말했다.\n> 좋다고."), "그가 말했다. 좋다고.")
check("가로줄", C("위\n\n---\n\n아래"), "위 아래")
check("표", C("| 이름 | 가격 |\n|---|---:|\n| 사과 | 1000 |"), "이름 가격 사과 1000")

print("=== 링크·주소·코드·HTML ===")
check("[글](주소) → 글", C("자세한 건 [공식 사이트](https://example.com/a?b=1)에 있어요."), "자세한 건 공식 사이트에 있어요.")
check("괄호가 든 주소", C("[위키](https://ko.wikipedia.org/wiki/X_(Y)) 참고"), "위키 참고")
check("이미지는 설명만", C("![고양이 사진](cat.png) 귀엽죠"), "고양이 사진 귀엽죠")
check("맨 주소는 지운다", C("여기 https://example.com/x 와 www.naver.com 을 보세요"), "여기 와 을 보세요")
check("<주소>", C("<https://example.com> 참고"), "참고")
check("`인라인 코드`는 글자만", C("`ls -al` 을 쓰세요"), "ls -al 을 쓰세요")
check("코드 블록은 통째로", C("예시:\n```python\nprint(1)\n```\n끝"), "예시: 끝")
check("HTML 태그", C("한 줄<br>두 줄 <b>굵게</b>"), "한 줄 두 줄 굵게")

print("=== 건드리지 않는 것 ===")
check("snake_case 낱말 속 밑줄", C("변수 user_name 을 봐"), "변수 user_name 을 봐")
check("홑 별표(곱셈)", C("2*3 은 6"), "2*3 은 6")
check("#해시태그(띄어쓰기 없는 #)", C("#오늘 날씨"), "#오늘 날씨")
check("평범한 문장", C("좋은 아침이에요. 오늘은 맑아요!"), "좋은 아침이에요. 오늘은 맑아요!")
check("빈 글", C(""), "")
check("코드 블록뿐이면 빈 글", C("```\nrm -rf /\n```"), "")

print("=== 두 번 돌려도 같다 ===")
samples = ["# 제목\n- **가** [링크](https://a.b/c)\n> 인용", "今夜は**プデチゲ**？\n- ハム\n- ソーセージ",
           "| a | b |\n|---|---|\n| 1 | 2 |", "user_name 과 2*3"]
for s in samples:
    once = C(s)
    check("멱등: %r" % s[:20], C(once), once)

print("=== 일본어 대사 정리(voice_agent) ===")
from main.speech.voice_agent import _strip_unspeakable  # noqa: E402

got = _strip_unspeakable("詳しくは[公式サイト](https://example.com/a)を見てね！\n- **ハム**\n- ソーセージ")
check("링크는 글자만 — 'https:' 찌꺼기 없음", got, "詳しくは公式サイトを見てね！ ハム ソーセージ")

print("=== synthesize: 엔진에 가는 글 ===")
import requests  # noqa: E402
from main.speech.voice import VoiceSynthesis  # noqa: E402

sent, silent = [], []


class R:
    status_code = 200
    content = b"RIFF" + b"\0" * 200


_orig = requests.post
requests.post = lambda url, json=None, **kw: (sent.append(json["text"]), R())[1]
try:
    vs = VoiceSynthesis(api_url="http://127.0.0.1:9/tts")
    vs._use_api_server = True
    vs._silent = lambda why: silent.append(why)
    vs.synthesize("오늘은 **부대찌개**!\n- 햄\n- [레시피](https://x.com/r)")
    check("마크다운을 걷은 글이 엔진으로", sent[-1] if sent else None, "오늘은 부대찌개! 햄 레시피")
    n = len(sent)
    r = vs.synthesize("```\nprint(1)\n```")
    check("말할 게 없으면 엔진을 부르지 않는다", (r, len(sent)), (None, n))
    check("…무음 알림도 띄우지 않는다", silent, [])
finally:
    requests.post = _orig

print()
print("결과:", "전부 통과" if ok else "*** 실패 있음 ***")
sys.exit(0 if ok else 1)
