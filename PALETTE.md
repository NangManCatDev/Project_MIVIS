# JARVIS 팔레트 (정본)

두 UI가 같은 색을 쓰지만 스택이 달라 토큰이 두 곳에 따로 산다. 이 문서가 **단일 참조**이며,
**정본(source of truth)은 메인 UI의 CSS** 다:

```
main/static/style.css   →  :root { --bg-deep, --teal, ... }
```

미러(같은 값을 따라가는 사본):

```
visualize_screen/theme.py   →  BG_DEEP, ACCENT_TEAL, ...   (별도 git 저장소)
```

> 왜 사본 2벌인가: 메인 UI = Electron(웹, CSS 변수), 세컨드 UI = PyQt5(파이썬 상수).
> 두 저장소가 분리돼 있어 코드 import 로 공유할 수 없다. → **값만** 아래 규칙대로 동기화한다.
> (왜 스택을 합치지 않는지는 세컨드 UI가 카메라/MediaPipe/BLE/serial 네이티브 앱이고
> 라즈베리파이 타겟이기 때문 — 아바타 외엔 웹 임베딩이 없다.)

## 토큰 표

| 개념 | 정본 CSS 변수 (`style.css :root`) | 값 | 미러 (`theme.py`) |
|------|----------------------------------|-----|-------------------|
| 배경(딥) | `--bg-deep` | `#030C12` | `BG_DEEP` |
| 배경(베이스) | `--bg-base` | `#04131B` | `BG_BASE` |
| 글래스 패널 | `--glass-bg` | `rgba(7,20,33,0.86)` | `GP_R,GP_G,GP_B,GP_A = 7,20,33,218` |
| 글래스 보더 | `--glass-bdr` | `rgba(57,197,187,0.22)` | (teal 에서 파생) |
| 글래스 보더2 | `--glass-bdr2` | `rgba(57,197,187,0.36)` | (teal 에서 파생) |
| 액센트 teal | `--teal` | `#39C5BB` | `ACCENT_TEAL` |
| teal(어둡게) | `--teal-dim` | `#174F54` | `ACCENT_DIM` |
| 액센트 mint | `--mint` | `#7EEDEA` | `ACCENT_MINT` |
| 액센트 pink | `--pink` | `#FF6B9D` | `ACCENT_PINK` |
| 텍스트 H1 | `--text-h1` | `#DFF5F3` | `TEXT_H1` |
| 텍스트 본문 | `--text-body` | `#8FBFBB` | `TEXT_BODY` |
| 텍스트 흐림 | `--text-dim` | `#2C5A58` | `TEXT_DIM` |
| 상태 OK | `--s-ok` | `#39C5BB` | `S_OK` |
| 상태 ERR | `--s-err` | `#FF6B9D` | `S_ERR` |
| 상태 INIT | `--s-init` | `#F0C278` | `S_INIT` |

### Second UI 전용 (메인 UI 엔 아직 대응 토큰 없음)

| 개념 | `theme.py` | 값 |
|------|-----------|-----|
| 연결 끊김 | `S_DISC` | `#9B89D4` |
| 미구현 장치 | `S_NOTIMPL` | `#537A8A` |
| 중앙 원형 비주얼 | `CIRCLE_BLUE` | `#6EC6F5` |

> 이 3개를 메인 UI 에서도 쓰게 되면, `style.css :root` 에 `--s-disc` 등으로 추가하고
> 이 표를 위쪽(공유) 섹션으로 옮긴다.

## 색을 바꾸는 절차

1. `main/static/style.css` 의 `:root` 에서 해당 `--*` 값을 바꾼다. **(여기가 정본)**
2. 같은 개념의 `visualize_screen/theme.py` 상수를 같은 값으로 맞춘다.
3. 이 표를 갱신한다.

glass 알파: CSS `0.86` ≈ `theme.py` 의 `GP_A=218` (218/255≈0.855). 1/255 차이는 무시 가능.
