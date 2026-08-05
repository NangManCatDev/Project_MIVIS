# MIVIS — AI 대화형 어시스턴트

아이언맨의 MIVIS처럼 동작하는 LLM 기반 대화형 AI 어시스턴트입니다.
**음성 입력**, **채팅 입력**, 그리고 **능동적 대화(BDI 모델)** 를 지원합니다.

---

## 다음 일정
- [] hwp 지원
- [] 응답 복사 기능 구현
- [] AI Agent 를 사용한 Search n Scrap 시, highlight 방안이 제대로 visualization 되지 않는 문제를 개선(이는 이미 개발된 기능이 제대로 동작하지 않는 것이므로 특정 조건 확인 필요)


## 주요 기능

| 기능 | 설명 |
|------|------|
| 🎤 음성 인식 | 마이크 입력으로 AI에게 말하기 |
| ⌨️ 채팅 입력 | 키보드로 텍스트 직접 입력 (Enter 또는 전송 버튼) |
| 🔊 TTS | AI 응답을 음성으로 출력 (ON/OFF 토글 가능) |
| 🤖 LLM 연동 | OpenAI GPT, Anthropic Claude 지원 |
| 🧠 BDI 모델 | Belief-Desire-Intention 기반 AI 행동 모델 |
| 📅 구글 캘린더 | 일정 조회 및 알림 연동 |
| 🗺️ 교통 정보 | 네이버 Maps API 기반 경로/소요시간 안내 |
| 🔄 능동적 대화 | 후속 질문 생성, 시간대별 인사, 일정 알림 자동 발화 |

---

## 설치

### 1. 의존성 설치

```bash
pip install -r requirements.txt
```

주요 패키지:

| 패키지 | 용도 |
|--------|------|
| `openai` | OpenAI API (GPT) |
| `anthropic` | Anthropic API (Claude) |
| `SpeechRecognition` + `pyaudio` | 음성 인식 |
| `pyttsx3` | 기본 TTS |
| `requests` + `pygame` | GPT-SoVITS TTS |
| `google-api-python-client` | 구글 캘린더 |
| `geocoder` | 위치 감지 |

### 2. 설정 파일 작성

첫 실행 시 `config.json`이 자동 생성됩니다.
최소 필수 설정:

```json
{
    "llm": {
        "provider": "openai",
        "api_key": "sk-...",
        "model": "gpt-4o"
    }
}
```

---

## 실행

### 메인 프로그램

```bash
python run.py
```

### .exe 빌드

```bash
python build_exe.py
```

빌드 결과물은 `dist/` 폴더에 생성됩니다:
- `Mivis.exe`: 메인 프로그램

---

## 화면 구성

`python run.py` 는 Electron 창 **두 개**를 띄운다. 하나의 Electron 프로세스가 둘 다 소유하며,
어느 모니터에 놓을지는 `config.json` 의 `ui.main_display` / `ui.second_display` 로 정한다.

### 메인 UI — 대화·작업 중심 (`main/static/index.html`)

```
┌───────────────────────────────────────────────────────────────┐
│ 타이틀바 : 로고 | 세션·앱 탭 스트립 | + | 상태칩 | 창 제어      │
├────────┬────────┬─────────────────────┬─────────┬─────────────┤
│ 시스템  │ 네트워크│                     │ 오늘일정 │ 최근 프로젝트│
│ 리소스  │ ─────  │      무 대           │ 추천작업 │ 자주 연 항목 │
│ 음악    │ 대화   │  (Live2D + 입력바)   │ 빠른도구 │ 대화 기록    │
│        │ 세션   │                     │         │             │
├────────┴────────┴─────────────────────┴─────────┴─────────────┤
│ 파일 (검색+즐겨찾기+그리드)     │  콘솔                          │
└───────────────────────────────────────────────────────────────┘
```

설계서: `MIVIS_UI_요구사항설계서.md`

### 세컨드 스크린 — 감시·제어 중심 (`main/static/second.html`)

```
┌──────────────────────────────────────────────────────────┐
│ 상단바 : 로고 | 연동상태 | 피벗 | VRM | 설정 | 종료 | 시계 │
├──────────────┬───────────────────────────┬───────────────┤
│ 연결 기기     │  [기기] / [로그]  전환      │ 시스템 지표    │
│  · 연결됨     │                           │  CPU 게이지    │
│  · 끊김       │  선택 기기 상세            │  메모리 게이지  │
│  · 기기 추가  │   - 유형별 컨트롤          │  디스크 게이지  │
│              │   - 미리보기 / 기기 정보    │  네트워크      │
│              │   - 이 기기 로그           │  상위 프로세스  │
├──────────────┴───────────────────────────┴───────────────┤
│ 캐릭터 상태바 : VRM 슬롯 | 상태·자막·파형 | 지연/세션/가동 │
└──────────────────────────────────────────────────────────┘
```

- 기기 목록/제어는 **어댑터 seam** 을 통해 백엔드에 물어본다. 어댑터가 없으면 데모 기기 4종을
  표시하고 목록 아래에 그 사실을 알린다.
- 지표는 Electron 메인 프로세스가 **한 번만** 수집해 두 창에 브로드캐스트한다(중복 폴링 없음).
- 두 화면은 `main/static/tokens.css` 를 **함께 링크**해 색·형태 토큰을 공유한다 → `PALETTE.md`
- 단축키: `L` 로그 · `D` 기기 · `P` 피벗 · `V` VRM · `/` 로그 검색

설계서: `MIVIS_세컨드스크린_요구사항설계서.md`

> 세컨드 스크린은 2026-08-05 이전까지 PyQt5 앱(`visualize_screen/`)이었다. 지금은 Electron 창이
> 그 자리를 대신하며 `run.py` 는 PyQt 쪽을 더 이상 기동하지 않는다. `visualize_screen/` 디렉터리는
> 별도 git 저장소라 삭제하지 않고 남겨 두었다.

### 입력 방법

| 방법 | 동작 |
|------|------|
| 입력창에 텍스트 입력 → `Enter` | 채팅 전송 |
| 입력창에 텍스트 입력 → `전송` 버튼 클릭 | 채팅 전송 |
| `🎤 음성 인식 시작` 버튼 클릭 | 마이크 활성화 후 발화 |

### TTS ON/OFF

⚙️ 설정 → 음성 설정 섹션 상단의 **"TTS 출력 활성화"** 체크박스로 제어합니다.
설정 저장 시 즉시 적용되며, 다음 실행 시에도 유지됩니다.

---

## 설정 (config.json)

### LLM 설정

```json
{
    "llm": {
        "provider": "openai",        // "openai" 또는 "anthropic"
        "api_key": "sk-...",
        "model": "gpt-4o",
        "system_prompt": "default",  // system_prompt/ 폴더의 파일명 (확장자 제외)
        "bdi_enabled": true          // BDI 모델 활성화 여부
    }
}
```

지원 모델:

| 프로바이더 | 모델 |
|-----------|------|
| OpenAI | `gpt-4o`, `gpt-4o-mini`, `gpt-4-turbo`, `gpt-4`, `gpt-3.5-turbo` |
| Anthropic | `claude-3-5-sonnet-20241022`, `claude-3-opus-20240229`, `claude-3-haiku-20240307` |

### 음성 / TTS 설정

```json
{
    "voice": {
        "enabled": true,
        "language": "ko-KR"
    },
    "tts": {
        "type": "pyttsx3",           // "pyttsx3" 또는 "gpt-sovits"
        "model_path": "TTS_Models/모델명",
        "api_url": "http://localhost:9880/tts"
    }
}
```

GPT-SoVITS TTS를 사용하려면:
1. `GPT-SoVITS/` 폴더의 서버를 별도로 실행
2. `tts.type`을 `"gpt-sovits"`로 변경
3. `TTS_Models/` 폴더에 학습된 모델 배치

### 능동적 대화 설정

```json
{
    "proactive": {
        "enabled": true,
        "silence_conditions": {
            "min_user_silence_minutes": 3,   // 사용자 침묵 최소 시간 (분)
            "max_recent_turns": 5,           // 최근 대화 턴 수 초과 시 DEFER
            "min_ai_silence_seconds": 30     // AI 발화 쿨다운 (초)
        },
        "followup": {
            "enabled": true,
            "use_llm_analysis": false,       // true: LLM으로 후속 질문 생성
            "ttl_minutes": 5
        },
        "events": {
            "calendar_alerts": true,
            "calendar_alert_minutes_before": 30,
            "time_based_greetings": true,
            "greeting_times": ["09:00", "12:00", "18:00"]
        }
    }
}
```

### 구글 캘린더 설정

1. [Google Cloud Console](https://console.cloud.google.com)에서 OAuth 2.0 클라이언트 ID 생성
2. `credentials.json` 파일을 프로젝트 루트에 배치
3. 설정 창(⚙️) → 구글 캘린더 → `🔐 인증 시작` 클릭
4. 인증 완료 후 `token.json` 자동 생성 (이후 자동 로그인)

```json
{
    "calendar": {
        "enabled": true,
        "credentials_file": "credentials.json",
        "token_file": "token.json"
    }
}
```

### 네이버 교통 정보 설정

```json
{
    "naver": {
        "enabled": true,
        "client_id": "...",
        "client_secret": "..."
    },
    "location": {
        "home_location": "서울시 강남구 테헤란로",
        "work_location": "판교역"
    }
}
```

교통 정보가 활성화되면 "강남역까지 얼마나 걸려?" 같은 자연어 질문에 자동으로 경로 정보를 제공합니다.

---

## 시스템 프롬프트

`system_prompt/` 폴더에 `.txt` 파일을 추가하여 AI의 성격/역할을 커스터마이징할 수 있습니다.

| 파일 | 설명 |
|------|------|
| `default.txt` | 기본 MIVIS 프롬프트 (이름 기반 폴백) |
| `bdi_template.txt` | BDI 래핑 템플릿 (직접 수정 가능) |

> 캐릭터별 시스템 프롬프트 본문은 이제 `main/static/characters/<이름>/preset.json` 의 `systemPrompt` 필드에 인라인으로 둡니다(없으면 위 이름 기반 `.txt` 폴백).

설정 창(⚙️) → 시스템 프롬프트에서 실시간으로 선택 및 미리보기 가능.

### BDI 모델

`bdi_enabled: true`로 설정하면 시스템 프롬프트가 BDI(Belief-Desire-Intention) 구조로 자동 래핑됩니다:

- **Belief**: 현재 대화 컨텍스트 인식
- **Desire**: 사용자를 돕고자 하는 목표
- **Intention**: 응답 계획 및 행동 지침

BDI 디버그 창(`🧠 BDI 디버그`)에서 원본 프롬프트, 래핑된 프롬프트, 실제 LLM에 전달된 프롬프트를 나란히 비교할 수 있습니다.

---

## 프로젝트 구조

```
Project_Javis/
├── run.py                          # 메인 진입점 (Electron + BDI_edu 기동)
├── config.json                     # 설정 파일 (자동 생성)
├── mivis.log                       # 실행 로그
│                                   # (상태 DB 는 레포가 아니라 %APPDATA%\MIVIS\state.db)
│
├── electron_poc/                   # Electron 셸 (창 2개를 한 프로세스가 소유)
│   ├── main.js                     # 창 생성 · 지표 단일 수집 · IPC 중계 · 백엔드 spawn
│   ├── preload.js                  # 메인 창 브리지 (WS ↔ pywebview.api) + 세컨드 중계
│   └── preload_second.js           # 세컨드 창 브리지 (contextIsolation)
│
├── main/static/                    # 렌더러 (두 화면)
│   ├── tokens.css                  # 디자인 토큰 정본 — 두 화면이 공유
│   ├── index.html · style.css · shell.js · chat.js …      # 메인 UI
│   ├── second.html · second.css                            # 세컨드 스크린
│   └── second.js · second_devices.js · second_log.js · second_metrics.js
│
├── main/                           # 메인 애플리케이션 (Python 백엔드)
│   ├── app.py                      # 애플리케이션 코어 (초기화, 콜백 연결)
│   ├── ws_gui.py                   # Electron 용 WebSocket GUI 어댑터
│   ├── webview_gui.py              # JsApi (JS→Py 브리지) + pywebview GUI
│   ├── llm_client.py               # LLM 클라이언트 (OpenAI, Anthropic)
│   ├── voice.py                    # 음성 인식 / TTS 합성
│   ├── prompt_manager.py           # 시스템 프롬프트 관리 및 BDI 래핑
│   │
│   ├── conversation_state_tracker.py  # 대화 상태 SQLite 추적
│   ├── user_mode.py                   # 사용자 모드 관리 (일반/방해금지 등)
│   ├── utterance_decision_engine.py   # 발화 결정 엔진 (ALLOW/DENY/DEFER)
│   ├── followup_analyzer.py           # 후속 질문 분석 및 생성
│   ├── event_based_trigger.py         # 이벤트 기반 자동 발화 (캘린더, 인사)
│   │
│   ├── calendar_service.py         # 구글 캘린더 연동
│   ├── calendar_client.py          # 구글 캘린더 API 클라이언트
│   ├── naver_api_client.py         # 네이버 Maps/Search API 클라이언트
│   ├── location_service.py         # 위치 감지 서비스
│   ├── transport_service.py        # 교통 경로 서비스
│   ├── transport_dto.py            # 교통 정보 데이터 객체
│   │
│   └── bdi_debug.py                # BDI 디버그 창
│
├── system_prompt/                  # 시스템 프롬프트 파일들
│   ├── default.txt                 # 기본/이름기반 폴백
│   └── bdi_template.txt            # BDI 래핑 템플릿
│
├── GPT-SoVITS/                     # GPT-SoVITS TTS 서버
├── TTS_Models/                     # TTS 모델 파일 (직접 배치)
└── requirements.txt
```

---

## 능동적 대화 파이프라인

MIVIS는 사용자의 입력 없이도 스스로 발화를 결정하는 능동적 대화 구조를 가집니다.

```
이벤트 발생
(캘린더 알림 / 시간대 인사)
        │
        ▼
UtteranceDecisionEngine
  ┌─────────────┐
  │ 1. TTL 확인  │  → 만료 시 DENY
  │ 2. 사용자 모드│  → 방해금지 시 DENY
  │ 3. 침묵 조건 │  → 최근 발화 있으면 DEFER
  │ 4. 쿨다운   │  → 30초 이내면 DEFER (high 우선순위 제외)
  │ 5. 중복 키  │  → 이미 처리됨 → DENY
  └─────────────┘
        │ ALLOW
        ▼
  발화 실행 (GUI 표시 + TTS)

LLM 응답 후
        │
        ▼
FollowupAnalyzer
  - 사용자 종료 신호 확인
  - 목적 달성 여부 판단
  - 후속 발화 가치 있으면 → UtteranceDecisionEngine 큐에 적재
```

---

## 로그 및 디버그

| 파일/도구 | 용도 |
|----------|------|
| `mivis.log` | 전체 실행 로그 (INFO 레벨) |
| `%APPDATA%\MIVIS\state.db` | 대화 상태 SQLite DB (발화 이력·세션·사용 기록). 실행 형태와 무관한 고정 위치 — `main/state_paths.py` |
| `🧠 BDI 디버그` 버튼 | BDI 프롬프트 래핑 상태 확인 |


## 라즈베리파이 배포 시 - 자원절약
```
MIVIS_VISION_BACKEND=legacy python run.py
```
또는 RPi 의 ~/.bashrc / 서비스 unit 파일에 export MIVIS_VISION_BACKEND=legacy 한 줄 추가
---

## 최근 프로젝트 / 자주 연 항목 (FR-PNL-08 / FR-PNL-09)

5열의 두 패널은 **백엔드 SQLite**(`main/usage_tracker.py`, `%APPDATA%\MIVIS\state.db`)에 기록을 쌓는다.
localStorage 가 아닌 이유: 캐시를 지워도 남고, 세컨드 창에서도 읽을 수 있고, 무엇보다
**LLM 이 '요즘 작업' 맥락으로 쓸 수 있다**(다음 턴 `system_suffix` 에 요약이 실린다).

### 최근 프로젝트 — 폴더가 아니라 '프로젝트 루트'

방문 경로에서 위로 올라가며 마커를 찾아 **그 루트를** 기록한다.

```
.git · .hg · .svn · package.json · pyproject.toml · requirements.txt · setup.py
Cargo.toml · go.mod · pom.xml · build.gradle · CMakeLists.txt · .vscode · .idea
*.sln · *.csproj · *.xcodeproj
```

`…/Project_Javis/main/static` 을 봐도 `Project_Javis` 하나로 모이고, 마커 없는 폴더
(`~/.conda` 등)는 애초에 안 들어온다. 홈 디렉터리·드라이브 루트·`C:\Windows` 류는
마커가 있어도 제외한다 — 홈에 `.vscode` 가 있는 건 흔해서 그대로 두면 아무 폴더나 올라온다.

### 자주 연 항목 — frecency(최근성 가중)

순수 횟수로 정렬하면 "한 달 전에 50번 연 파일"이 "오늘 3번 연 파일"을 영원히 이긴다.
최근 방문 10건에 나이별 가중치를 매겨 합산한다(1일 100 · 4일 80 · 14일 50 · 31일 25 ·
90일 8 · 그 외 2). 실측 정렬:

| 항목 | score |
|---|---|
| 오늘 12회 | 1000 |
| 7일 전 8회 | 400 |
| 오늘 3회 | 300 |
| 60일 전 50회 | 80 |

키는 **전체 경로**다(예전엔 탭 라벨이라 서로 다른 프로젝트의 `main.js` 두 개가 한 항목으로
합쳐졌다). 표시는 파일명 + 아래에 부모 폴더, 경로는 방송 모드에서 가려진다.

### 상태 DB 위치 (중요)

대화 기록·세션·사용 기록은 전부 한 파일에 들어가고, 위치는 **사용자 데이터 폴더로 고정**이다.

```
Windows : %APPDATA%\MIVIS\state.db
macOS   : ~/Library/Application Support/MIVIS/state.db
Linux   : $XDG_DATA_HOME/MIVIS/state.db   (기본 ~/.local/share/MIVIS)
```

환경변수 `MIVIS_STATE_DIR` 로 폴더를 통째로 덮어쓸 수 있다(테스트·포터블 실행용).
결정 로직은 `main/state_paths.py`, 앱에서의 진입점은 `MivisApp.state_db_path()` 다.

**왜 고정 위치인가.** 예전엔 `config.json` 옆이었는데, 그러면 실행 형태마다 위치가 달라진다
(팩 미설치=레포 루트 / 팩 설치=`dist_tts/JavisTTS/` / 배포 exe=exe 폴더). 같은 사람이 팩을
깔고 빼는 것만으로 대화 기록이 갈라졌다. 게다가 팩 폴더는 `build_tts_pack.py` 가 통째로
지우고 다시 만드는 곳이다.

그 전에는 아예 **상대경로**였는데 더 위험했다 — GPT-SoVITS 초기화가 프로세스 cwd 를 자기
폴더로 바꾸기 때문에, 그 뒤에 열리는 DB 가 `GPT-SoVITS/` 아래에 생겼다. 실제로 대화 기록이
거기 쌓이고 있었다.

**이전은 자동이다.** 고정 위치가 비어 있고 옛 위치에 기록이 있으면 첫 실행 때 한 번
복사해 온다(대화가 가장 많은 후보 선택, **원본은 남긴다**). `ConversationStateTracker` ·
`UserModeManager` · `LocationService` · `UsageTracker` 넷 다 같은 경로를 받는다.

### 수집 지점

| 신호 | 어디서 |
|---|---|
| 파일 패널이 이동한 폴더 | `#fs-path` 변화 (초기값도 1회) |
| 콘솔 작업 디렉터리 | `#term-cwd` 변화 |
| 에디터로 연 파일 | `fs_browser.js` → `mivisNoteUsage('file', …)` |
| 앱 실행 | `apps.js` → `mivisNoteUsage('app', …)` |
| **AI 가 읽은 파일** | `agent_tools.read_file` (백엔드에서 직접) |

첫 실행에 비지 않도록 `config.agent_fs.allowed_roots`(설정 → AI 파일 접근)로 시드한다.
시드 항목은 `hits=0` + 아주 오래된 시각이라 실제 사용 기록이 항상 위로 온다.
'비우기' 버튼은 백엔드의 `usage_clear` 를 부른다.

---

## Live2D (선택 기능)

메인 UI 무대에 Live2D 아바타를 띄울 수 있다. **없어도 앱은 정상 동작한다** — 그 경우
기존 캐릭터 이미지(`characters/<이름>/<감정>.png`)가 그대로 표시된다.

두 가지를 직접 넣어야 한다. 둘 다 재배포가 불가해 저장소에 포함돼 있지 않다(`.gitignore`).

### 1. Cubism Core (필수)

```
main/static/vendor/live2d/live2dcubismcore.min.js
```

받는 방법 두 가지:

1. **공식** — [live2d.com](https://www.live2d.com/sdk/download/web/) 에서 **Cubism SDK for Web** 을
   받아 그 안의 `Core/live2dcubismcore.min.js` 한 파일만 복사.
2. **npm** — `npm i --no-save live2dcubismcore` 후 패키지 안의 `live2dcubismcore.min.js` 복사.
   (비공식 미러이고 130MB 짜리라 PSD·샘플 모델까지 딸려 온다. Core 만 꺼내고 지울 것.)

> 이 파일 자체는 헤더에 *"This file corresponds to the **Redistributable Code** in the agreement"*
> 라고 명시돼 있어 재배포가 허용된 구성요소다. 다만 [Live2D Proprietary Software License](https://www.live2d.com/eula/live2d-proprietary-software-license-agreement_en.html)
> 적용을 받으므로 배포 규모에 따라 별도 계약이 필요할 수 있다.
> 현재 `.gitignore` 로 제외돼 있다 — 저장소에 포함하고 싶으면 그 줄을 지우면 된다.
> 같은 폴더의 `pixi.min.js` · `cubism4.min.js`(pixi-live2d-display)는 MIT 라 동봉돼 있다.

### 2. 모델

`.model3.json` 과 관련 에셋을 아래 구조로 둔다.

```
main/static/live2d/<모델이름>/<모델이름>.model3.json
```

세컨드 UI 쪽 모델을 쓰려면 그대로 복사하면 된다:

```bash
cp -r visualize_screen/models/live2d/huohuo main/static/live2d/
```

기본 모델 이름은 `huohuo` 이며, `#vn-live2d-box` 의 `data-model` 속성으로 바꿀 수 있다.

> **텍스처 크기 주의.** huohuo 원본은 8192×8192 텍스처 4장(디스크 46MB, GPU 메모리 약 1GB)인데
> 실제 렌더는 828×875 라 380배 오버샘플링이다. 2048 로 줄이면 화질 차이 없이 디스크 4MB /
> GPU 64MB 가 된다. 같은 GPU 에서 GPT-SoVITS 를 돌린다면 VRAM 확보에 의미가 크다.
> (CPU 사용량은 텍스처와 무관했다 — 아래 참조)
>
> ```bash
> python -c "from PIL import Image; import os,glob
> [Image.open(f).convert('RGBA').resize((2048,2048), Image.LANCZOS).save(f,'PNG',optimize=True)
>  for f in glob.glob('main/static/live2d/huohuo/huohuo.8192/*.png')]"
> ```

### 동작

| 요구사항 | 구현 |
|---|---|
| FR-STG-01 렌더링 | pixi-live2d-display(Cubism 4/5), 무대 캔버스 |
| FR-STG-02 시선 추적 | 마우스 위치 → `model.focus()` |
| FR-STG-04 립싱크 | 발화 중 `ParamMouthOpenY` 근사 구동. TTS 는 Python 이 재생해 렌더러에 PCM 이 없다 — RMS 소스가 생기면 `MivisLive2D.setMouth(0~1)` 로 교체 |
| FR-STG-05 아이들 | 모델의 motion3 를 Idle 그룹으로 등록 + 눈깜빡임 파라미터 자동 주입 |
| FR-STG-06 상태 | `body[data-state]` 관찰 (chat.js·shell.js 무수정) |

**프레임률** — 설계서의 두 조항이 이 모델에선 동시에 성립하지 않는다:
NFR-PRF-01 "Live2D 60fps 유지" vs NFR-MOT-04 "유휴 시 CPU 3% 초과 금지".
실측(2560×1440, 12코어 기준 유휴 60초 평균):

| 구성 | 유휴 CPU | Live2D 순증 |
|------|---------|------------|
| Live2D OFF (기준선) | 1.59 % | — |
| Live2D 60fps 고정 | 4.95 % | +3.36 % |
| **대기 30fps / 활동 60fps** | **3.35 %** | **+1.76 %** |

그래서 `body[data-state]` 가 idle 이면 30fps, 그 외(듣는 중·생각 중·응답 중)엔 60fps 로 올린다.
눈깜빡임·호흡은 느린 동작이라 30 에서도 자연스럽고, 대화 중에는 60 이 유지된다.
`PIXI.Ticker` 는 shared·system·Application 전용이 따로 있고 **system 은 기본이 무제한**이라
셋 다 잡아야 실제로 걸린다.

많은 배포 모델이 `model3.json` 에 표정·모션·눈깜빡임 그룹을 비워 둔다. `live2d.js` 가 로드
시점에 **메모리에서** 채우므로 모델 파일을 고칠 필요는 없다.

표정은 **무대 좌측 스트립에서 바로 눌러 볼 수 있다** — Live2D 가 켜져 있으면 그 스트립이
캐릭터 프리셋의 감정 대신 **모델이 실제로 가진 표정**으로 채워진다.
앱 감정 → 모델 표정 매핑은 `live2d.js` 의 `PROFILES[<모델>].emotions` 한 곳에 있다.

진단이 필요하면(앱 안 콘솔 패널은 PowerShell 이다 — JS 는 DevTools `Ctrl+Shift+I`):

```js
MivisLive2D.active()            // 실제로 그려지고 있는가
MivisLive2D.reason()            // 아니라면 이유
MivisLive2D.expressions()       // 이 모델이 가진 표정 이름들
MivisLive2D.setExpression('sad')
```
