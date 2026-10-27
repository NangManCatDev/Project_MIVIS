# MIVIS — AI 대화형 어시스턴트

아이언맨의 MIVIS처럼 동작하는 LLM 기반 대화형 AI 어시스턴트입니다.
**음성 입력**, **채팅 입력**, 그리고 **능동적 대화(BDI 모델)** 를 지원합니다.

---

## 다음 일정

- [] hwp 지원
- [] 응답 복사 기능 구현
- [] AI Agent 를 사용한 Search n Scrap 시, highlight 방안이 제대로 visualization 되지 않는 문제를 개선(이는 이미 개발된 기능이 제대로 동작하지 않는 것이므로 특정 조건 확인 필요)

## 주요 기능

| 기능        | 설명                                               |
| ----------- | -------------------------------------------------- |
| 음성 인식   | 마이크 입력으로 AI에게 말하기                      |
| 채팅 입력   | 키보드로 텍스트 직접 입력 (Enter 또는 전송 버튼)   |
| TTS         | AI 응답을 음성으로 출력 (ON/OFF 토글 가능)         |
| LLM 연동    | OpenAI GPT, Anthropic Claude 지원                  |
| BDI 모델    | Belief-Desire-Intention 기반 AI 행동 모델          |
| 구글 캘린더 | 일정 조회 및 알림 연동                             |
| 교통 정보   | 네이버 Maps API 기반 경로/소요시간 안내            |
| 능동적 대화 | 후속 질문 생성, 시간대별 인사, 일정 알림 자동 발화 |
| PDF 학습    | PDF 를 열면 뷰어 옆에 근거 Q&A · 퀴즈 · 번역 · OCR |

---

## 설치

### 1. 의존성 설치

```bash
pip install -r requirements.txt
```

주요 패키지:

| 패키지                              | 용도                                                  |
| ----------------------------------- | ----------------------------------------------------- |
| `openai`                          | OpenAI API (GPT)                                      |
| `anthropic`                       | Anthropic API (Claude)                                |
| `SpeechRecognition` + `pyaudio` | 음성 인식                                             |
| `requests` + `pygame`           | 음성 합성 — 외부 엔진 서버에 HTTP 요청·재생 (서버가 없으면 무음) |
| `google-api-python-client`        | 구글 캘린더                                           |
| `geocoder`                        | 위치 감지                                             |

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

설계서: `MIVIS_메인UI_요구사항설계서_v1.1.md`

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
- 두 화면은 `main/static/css/tokens.css` 를 **함께 링크**해 색·형태 토큰을 공유한다 → `PALETTE.md`
- 단축키: `L` 로그 · `D` 기기 · `P` 피벗 · `V` VRM · `/` 로그 검색

설계서: `MIVIS_메인UI_요구사항설계서_v1.1.md §1.2`

> 세컨드 스크린은 2026-08-05 이전까지 PyQt5 앱(`visualize_screen/`)이었다. 지금은 Electron 창이
> 그 자리를 대신하며 `run.py` 는 PyQt 쪽을 더 이상 기동하지 않는다. `visualize_screen/` 디렉터리는
> 별도 git 저장소라 삭제하지 않고 남겨 두었다.

### 입력 방법

| 방법                                      | 동작                  |
| ----------------------------------------- | --------------------- |
| 입력창에 텍스트 입력 →`Enter`          | 채팅 전송             |
| 입력창에 텍스트 입력 →`전송` 버튼 클릭 | 채팅 전송             |
| `🎤 음성 인식 시작` 버튼 클릭           | 마이크 활성화 후 발화 |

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

| 프로바이더 | 모델                                                                                    |
| ---------- | --------------------------------------------------------------------------------------- |
| OpenAI     | `gpt-4o`, `gpt-4o-mini`, `gpt-4-turbo`, `gpt-4`, `gpt-3.5-turbo`              |
| Anthropic  | `claude-3-5-sonnet-20241022`, `claude-3-opus-20240229`, `claude-3-haiku-20240307` |

### 음성 / TTS 설정

```json
{
    "voice": {
        "enabled": true,
        "language": "ko-KR"
    },
    "tts": {
        "enabled": true,
        "api_url": "http://localhost:9880",   // 외부 엔진 서버. 없으면 음성 없이 동작한다
        "use_api_server": true,
        "api_autostart": true,                // run.py 가 아래 명령으로 서버를 띄운다
        "api_server_cmd": ["<엔진 venv 의 python>", "-m", "elaina_tts.server"],
        "api_server_cwd": "<엔진 프로젝트 폴더>"
    }
}
```

음성을 쓰려면:

1. 외부 TTS 엔진 서버(Style-Bert-VITS2)를 준비한다 — 이 저장소에는 엔진이 들어 있지 않다.
2. `tts.api_server_cmd` / `api_server_cwd` 를 그 서버의 기동 명령으로 채운다.
   `api_autostart` 가 켜져 있으면 `run.py` 가 알아서 띄운다(이미 떠 있으면 건드리지 않는다).
3. 목소리(모델)는 설정 → 음성/TTS 에서 **서버가 알려 주는 목록**에서 고른다.
   로컬 모델 폴더를 뒤지지 않으므로 서버가 다른 기계에 있어도 된다.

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

| 파일                 | 설명                                 |
| -------------------- | ------------------------------------ |
| `default.txt`      | 기본 MIVIS 프롬프트 (이름 기반 폴백) |
| `bdi_template.txt` | BDI 래핑 템플릿 (직접 수정 가능)     |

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
│   ├── index.html · second.html    # 메인 UI · 세컨드 스크린 (페이지 두 개만 맨 위)
│   ├── css/                        # tokens.css(디자인 토큰 정본 — 두 화면이 공유) · style · intro · bigpicture · second
│   ├── js/                         # core(셸·부팅·빅픽처) · chat · panels · tabs · media · second
│   ├── vendor/                     # 외부 라이브러리 — marked · DOMPurify · Leaflet · KaTeX · Live2D 코어 · 글꼴
│   ├── characters/ · live2d/       # 캐릭터 이미지 · Live2D 모델
│   └── live2d.js                   # (Live2D 는 보류 영역이라 자리를 옮기지 않았다)
│
├── main/                           # 메인 애플리케이션 (Python 백엔드)
│   ├── app.py                      # 애플리케이션 코어 — 초기화·콜백 연결·대화 턴
│   ├── app_parts/                  # MivisApp 을 기능별로 나눈 조각(mixin) — Health·PDF·예약·폰·점검·세션·추적·BDI·화면 브리지
│   ├── core/                       # 상태 경로(%APPDATA%\MIVIS)·비밀 저장
│   ├── gui/                        # ws_gui(Electron WS 어댑터)·webview_gui(JsApi 브리지)
│   ├── llm/                        # LLM 클라이언트(OpenAI·Anthropic·Claude Code)·에이전트 도구·RAG·프롬프트
│   ├── conversation/               # 대화 상태(SQLite)·선제 발화 결정·후속질문·이벤트 트리거·기억 그래프
│   ├── bdi/                        # 의도(Intention) 저장소·정책·실행기·Agent
│   ├── speech/                     # 음성 출구(TTS 서버)·음성 에이전트·로컬 STT·발화 글 정리
│   ├── mobile/                     # 폰 게이트웨이·통화·이벤트·페어링·푸시
│   ├── integrations/               # 구글 캘린더·할 일·카카오 길찾기·위치·날씨
│   ├── features/                   # 예약·아침 브리핑·시작 점검·Health·PDF 학습·사용 기록·캐릭터
│   └── static/                     # 렌더러 (위 참조)
│
├── system_prompt/                  # 시스템 프롬프트 파일들
│   ├── default.txt                 # 기본/이름기반 폴백
│   └── bdi_template.txt            # BDI 래핑 템플릿
│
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

| 파일/도구                    | 용도                                                                                                     |
| ---------------------------- | -------------------------------------------------------------------------------------------------------- |
| `mivis.log`                | 전체 실행 로그 (INFO 레벨)                                                                               |
| `%APPDATA%\MIVIS\state.db` | 대화 상태 SQLite DB (발화 이력·세션·사용 기록). 실행 형태와 무관한 고정 위치 —`main/core/state_paths.py` |
| `🧠 BDI 디버그` 버튼       | BDI 프롬프트 래핑 상태 확인                                                                              |

## 라즈베리파이 배포 시 - 자원절약

```
MIVIS_VISION_BACKEND=legacy python run.py
```

또는 RPi 의 ~/.bashrc / 서비스 unit 파일에 export MIVIS_VISION_BACKEND=legacy 한 줄 추가
----------------------------------------------------------------------------------------

## 최근 프로젝트 / 자주 연 항목 (FR-PNL-08 / FR-PNL-09)

5열의 두 패널은 **백엔드 SQLite**(`main/features/usage_tracker.py`, `%APPDATA%\MIVIS\state.db`)에 기록을 쌓는다.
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

| 항목         | score |
| ------------ | ----- |
| 오늘 12회    | 1000  |
| 7일 전 8회   | 400   |
| 오늘 3회     | 300   |
| 60일 전 50회 | 80    |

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
결정 로직은 `main/core/state_paths.py`, 앱에서의 진입점은 `MivisApp.state_db_path()` 다.

**왜 고정 위치인가.** 예전엔 `config.json` 옆이었는데, 그러면 실행 형태마다 위치가 달라진다
(레포 루트 / 옛 배포 팩 폴더 / 배포 exe=exe 폴더). 실행 형태를 바꾸는 것만으로 같은 사람의
대화 기록이 갈라졌다. 게다가 그 팩 폴더는 빌드 스크립트가 통째로 지우고 다시 만드는 곳이었다.

그 전에는 아예 **상대경로**였는데 더 위험했다 — 옛 TTS 엔진이 프로세스 cwd 를 자기 폴더로
바꾸기 때문에, 그 뒤에 열리는 DB 가 그 아래에 생겼다. 실제로 대화 기록이 거기 쌓이고 있었다.

**이전은 자동이다.** 고정 위치가 비어 있고 옛 위치에 기록이 있으면 첫 실행 때 한 번
복사해 온다(대화가 가장 많은 후보 선택, **원본은 남긴다**). `ConversationStateTracker` ·
`UserModeManager` · `LocationService` · `UsageTracker` 넷 다 같은 경로를 받는다.

### 수집 지점

| 신호                      | 어디서                                              |
| ------------------------- | --------------------------------------------------- |
| 파일 패널이 이동한 폴더   | `#fs-path` 변화 (초기값도 1회)                    |
| 콘솔 작업 디렉터리        | `#term-cwd` 변화                                  |
| 에디터로 연 파일          | `fs_browser.js` → `mivisNoteUsage('file', …)` |
| 앱 실행                   | `apps.js` → `mivisNoteUsage('app', …)`        |
| **AI 가 읽은 파일** | `agent_tools.read_file` (백엔드에서 직접)         |

첫 실행에 비지 않도록 `config.agent_fs.allowed_roots`(설정 → AI 파일 접근)로 시드한다.
시드 항목은 `hits=0` + 아주 오래된 시각이라 실제 사용 기록이 항상 위로 온다.
'비우기' 버튼은 백엔드의 `usage_clear` 를 부른다.

---

## 외부 연동 · 무엇이 실측인가

없는 값을 지어내지 않는다(설계서 P-2). 아래 표가 "지금 화면에 뜨는 숫자가 진짜인가"의 답이다.

| 기능                             | 상태               | 근거                                                                                                                                                                            |
| -------------------------------- | ------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 날씨·미세먼지                   | **실데이터** | Open-Meteo (API 키 불필요). 좌표는`location_service`, 15분 캐싱 — `main/integrations/weather_client.py`                                                                                 |
| 캘린더                           | **실데이터** | 기존`CalendarService` 를 `calendar_today()` 로 노출. 미연동이면 그 사실을 표시                                                                                              |
| TTS 재생 레벨                    | **실데이터** | `voice.py` 가 재생 중 25ms 창 RMS 를 푸시 → 오디오 미터 + 립싱크                                                                                                             |
| 웹 소리 감지·제목·음소거·볼륨 | **실동작**   | `<webview>` 의 `media-started-playing` / `isCurrentlyAudible()` / `getTitle()` / `setAudioMuted()` + 페이지 내 `element.volume` — `main/static/js/media/audio_sources.js` |
| 웹 소리**레벨 미터**       | **실측**     | 페이지 안에서`captureStream()` + `AnalyserNode` 로 RMS. 렌더러가 캡처하는 게 아니라 **그 페이지가 자기 소리를 본다**                                                  |
| 덕킹 (FR-AUD-04)                 | **실동작**   | 말하는 동안 웹 소리를**음소거**. 사용자가 직접 끈 소스는 안 건드리고, 끝나면 복원                                                                                         |
| OS 알림 (FR-NTF-06)              | **동작**     | Electron`Notification`. 창이 비활성일 때만                                                                                                                                    |
| 기억 그래프                      | **실데이터** | 대화·belief·사용 기록에서 노드 생성 — 아래 절                                                                                                                                |
| iframe 안 플레이어               | 부분               | `executeJavaScript` 는 최상위 프레임에서만 돈다 → 볼륨·미터가 안 닿는다. 그때만 음소거로 물러나고 화면에도 그렇게 쓴다                                                      |
| Google Tasks                     | 없음               | `tasks` 스코프 추가 시 기존 토큰이 무효화되므로 §5.4 PKCE·safeStorage 이관과 한 판에 해야 한다                                                                              |

### Google 연동 (§5.4)

**캘린더와 할 일이 동의를 한 번만 받는다.** 스코프를 합쳐 `google_auth.GoogleAuth` 가
전담하고 같은 토큰을 나눠 쓴다. 따로 인증하면 사용자가 동의 화면을 두 번 본다.

| 설계서 §5.4 요구                    | 구현                                                                                           |
| ------------------------------------ | ---------------------------------------------------------------------------------------------- |
| 시스템 브라우저 + 임베디드 웹뷰 금지 | `run_local_server(open_browser=True)` → `webbrowser` 로 기본 브라우저                     |
| PKCE                                 | `google-auth-oauthlib` 1.2+ 가 기본 적용(`autogenerate_code_verifier=True`) — 끄지 않는다 |
| loopback                             | `port=0` 임시 포트                                                                           |
| 토큰 암호화                          | `secure_store`(Windows DPAPI) — `safeStorage` 가 내부적으로 쓰는 것과 같은 보호           |
| 스코프                               | `calendar.readonly` + `tasks`                                                              |

**왜 `safeStorage` 가 아니라 DPAPI 인가.** 토큰을 읽고 쓰는 쪽은 Python 인데 `safeStorage` 는
Electron(JS) API 다. 매번 IPC 로 왕복시키면 백엔드가 렌더러에 의존하게 되고 백엔드 단독
실행에서는 아예 못 쓴다. `safeStorage` 가 Windows 에서 실제로 하는 일이 DPAPI 이므로 같은
보호를 Python 에서 직접 부른다(`ctypes` 만 사용, 추가 의존성 없음).

> 한계를 분명히: DPAPI 는 **같은 사용자로 로그인한 프로세스**라면 복호화할 수 있다
> (`safeStorage` 도 마찬가지다). 막는 것은 "디스크에 평문으로 남아 백업·동기화·실수로
> 새어 나가는 것" 이다.

**부팅 중에 로그인 창을 띄우지 않는다.** 예전 캘린더 코드는 토큰이 없으면 초기화 도중
곧바로 브라우저를 열었다 — 상주 앱이 시작하자마자 그러면 놀랍고, 그 사이 초기화가 멈춘다.
지금은 저장된 토큰이 있을 때만 조용히 붙고, 실제 로그인은 사용자가 **'연결' 을 눌렀을 때만**
별도 스레드에서 일어난다.

**동의 화면(OAuth consent screen)도 설정해야 한다.** 클라이언트가 살아 있어도 여기서 막히면
`403 access_denied` 가 뜨고, 이번에도 **리다이렉트가 오지 않아** 앱에서는 '시간 초과' 로만 보인다.

| 게시 상태                             | 되는가 | 주의                                                                          |
| ------------------------------------- | ------ | ----------------------------------------------------------------------------- |
| 테스트 + 테스트 사용자에 내 계정 있음 | ✔     | **refresh token 이 7일 후 만료** → 매주 재로그인                       |
| 테스트 + 테스트 사용자에 없음         | ✘     | `403 access_denied`                                                         |
| 프로덕션(미검증)                      | ✔     | 미검증 경고 화면이 한 번 뜨지만 본인 계정은 사용 가능.**7일 만료 없음** |

Calendar·Tasks 는 민감한 스코프라 프로덕션 검증을 정식으로 받으려면 심사가 필요하다. 개인용
이라면 검증 없이 프로덕션으로 게시하는 쪽이 7일 만료를 피할 수 있어 낫다.
프로젝트에서 **Google Calendar API** 와 **Google Tasks API** 를 사용 설정하는 것도 잊지 말 것.

**클라이언트가 죽었으면 브라우저를 열기 전에 잡는다.** Google Cloud 콘솔에서 OAuth
클라이언트를 지우면 그 `credentials.json` 으로는 동의 화면 대신 `401 deleted_client` 페이지가
뜨고 **리다이렉트가 오지 않는다** — loopback 서버는 타임아웃까지 몇 분을 조용히 기다리고
사용자는 앱이 멈춘 줄 안다. 그래서 로그인 전에 토큰 엔드포인트를 잘못된 refresh_token 으로
한 번 두드려 구분한다:

| 응답                                        | 뜻                                                                     |
| ------------------------------------------- | ---------------------------------------------------------------------- |
| `400 invalid_grant`                       | 토큰만 틀림 =**클라이언트는 정상** → 로그인 진행                |
| `401 deleted_client` / `invalid_client` | 클라이언트가 삭제·비활성 → 브라우저를 열지 않고 즉시 사유 표시       |
| 네트워크 오류                               | 판단 보류 — 막지 않는다(오프라인이라고 로그인을 못 하게 하면 안 된다) |

실측 0.4초 안에 판정된다. 상태에 `project` 와 `client_id` 끝자리를 실어 **어느 클라이언트가
문제인지** 콘솔에서 바로 대조할 수 있게 했다.

**`credentials.json` 은 `%APPDATA%\MIVIS\` 에 둔다.** 예전엔 백엔드가 별도 배포 폴더 안에서
돌았고 그 폴더에는 `config.json` 사본만 있었다. 게다가 그런 폴더는 재빌드 때 통째로 지워진다.
상태 폴더에 두면 두 문제가 다 없고 배포본에도 안 섞인다.
(찾는 순서: 절대경로 → 상태 폴더 → `config.json` 옆 → exe/레포 루트)

### 오디오 패널이 소스별로 아는 것 (§3.12)

"Electron 에서 재생되는 **모든 소리**가 대상" 이라는 설계 문구를 문자 그대로 지킨다.
소스마다 알 수 있는 게 다르므로 **아는 것만** 보여 준다.

|                      | 재생 여부 | 제목 | 음소거 | 볼륨      | 레벨(파형)                          |
| -------------------- | --------- | ---- | ------ | --------- | ----------------------------------- |
| TTS 음성             | ✔        | —   | —     | —        | **✔** Python 이 RMS 푸시     |
| 웹뷰 탭 (YouTube 등) | ✔        | ✔   | ✔     | ✔ 드래그 | **✔** 페이지 내 AnalyserNode |

**"렌더러가 캡처할 수 없다" 는 벽이 아니었다.** 캡처하려 하지 말고 **페이지 안에서 코드를
돌리면** 된다 — 그 페이지가 자기 소리를 보는 것이라 크로스 오리진 제약이 없다.
볼륨(`element.volume`)도, 파형(`captureStream()` + `AnalyserNode`)도 같은 원리다.

`createMediaElementSource` 는 쓰지 않는다. 그건 요소 출력을 AudioContext 로 **재라우팅**해서
컨텍스트가 죽으면 소리가 아예 끊기고 되돌릴 수도 없다. `captureStream()` 은 **병렬 탭**이라
원래 출력 경로를 건드리지 않는다(실측: 미터가 도는 동안 `isCurrentlyAudible()` 계속 true).

### 립싱크가 진짜인 이유 (FR-STG-04)

렌더러는 TTS 오디오를 **캡처할 수 없다** — Python 프로세스의 mixer 가 재생하기 때문이다.
그래서 반대로 **Python 이 밀어 준다**: 재생 직전 프래그먼트(numpy 배열)에서 25ms 창 RMS
엔벨로프를 만들고, `pygame.mixer.music.get_pos()` 로 재생 위치를 **시간(ms) 기준** 인덱싱해
40ms 쓰로틀로 보낸다. 렌더러는 `window.mivisAudioLevel(v)` 로 받아 미터와 `setMouth()` 에 쓴다.

- 샘플 수가 아니라 시간으로 인덱싱한다 — `frag_sr` 이 mixer 주파수와 다르면 입이 어긋난다.
- 레벨이 들어오는 동안은 `body.speaking` 게이트보다 **우선**한다. 그 플래그는 chat.js 타자기가
  좌우해서 정작 음성이 나가는 구간엔 이미 false 다(가장 놓치기 쉬운 실패 모드).
- 소스가 끊기면 300ms 뒤 입이 스스로 닫힌다. 안 그러면 마지막 값에서 얼어붙는다.
- `VoiceSynthesis` 생성 지점이 **두 곳**(부팅·`reload_config`)이라 콜백을 양쪽에 꽂는다.
  한쪽을 빠뜨리면 "설정을 한 번 저장하면 립싱크가 조용히 죽는" 버그가 된다.

## 기억 그래프 (§3.5)

대화 패널의 **지식 탭**에 3D 그래프로 뜬다. 노드 유형 5종(대화·개념·프로젝트·문서·인물),
크기는 연결 수 비례. **데이터는 이미 쌓여 있는 상태 DB 에서 만든다** — 별도 서버가 필요 없다.

| 노드           | 출처                                                       |
| -------------- | ---------------------------------------------------------- |
| 대화           | `conversations`                                          |
| 개념           | `session_state` 의 `beliefs:<cid>` / `desires:<cid>` |
| 프로젝트·문서 | `usage_items` (frecency 사용 기록)                       |
| 인물           | `main/static/characters/<이름>/` + 사용자                |

관계는 참여 · 언급 · **함께 나옴**(같은 대화에 등장) · 관련 · 포함 · 작업이다. "함께 나옴" 이
없으면 개념이 대화에만 매달린 별 모양이 되어 기억이 어떻게 이어지는지 안 보인다.
3D 좌표는 FR-KG-03 대로 **force layout** 으로 렌더러가 잡는다(임베딩을 쓰지 않는다).

**Neo4j 로 바꾸려면** `config.json` 의 `memory_graph.neo4j.uri` 만 채우면 된다. 연결되면
그쪽이 정본이 되고, 실패하면 로컬 기억으로 되돌아가면서 **그 사실을 화면에 표시한다**
(조용히 폴백하면 어느 데이터를 보고 있는지 알 수 없다).

```json
"memory_graph": { "neo4j": { "uri": "bolt://localhost:7687", "user": "neo4j", "password": "…" } }
```

구현: `main/conversation/memory_graph.py`(공급자) · `main/static/js/panels/memory_graph.js`(투영·상호작용).

## PDF 학습 탭

파일 패널에서 PDF 를 열면 **뷰어 + 학습 도구**가 한 탭에 뜬다. 도구는 BDI_edu 의
`pdf-study` 를 옮겨 온 것으로 넷이다.

| 도구      | 하는 일                                                                    |
| --------- | -------------------------------------------------------------------------- |
| 대화      | 본문을 근거로 답한다. 답 아래 근거(p.N + 문장)를 누르면 그 문단으로 이동·강조 |
| 퀴즈      | 문항 수·난이도를 골라 4지선다 생성. 힌트·해설·출처 링크 포함                 |
| 페이지 번역 | 현재 페이지를 한국어로. 원문 문장에 올리면 번역 문장이 같이 뜬다(양방향)     |
| OCR       | 스캔(이미지) PDF 를 전사해 위 셋을 쓸 수 있게 만든다                        |

**도구 칼럼은 캐릭터가 서 있던 자리에 선다.** pane 은 전부 무대 사각형에 절대배치되므로,
폭 `--char-w`(400px) 인 이 칼럼은 대화 탭에서 Live2D 캔버스(`#vn-live2d-box`)와 정적
캐릭터 이미지(`#vn-char`)가 차지하던 **바로 그 사각형**이다. 탭을 오가도 오른쪽 기둥이
제자리에 있으라고 새 폭을 만들지 않고 같은 토큰을 쓴다. 상단 바 `⇥` 로 접을 수 있다.

```
┌─ 탭: [대화] [문서.pdf ×] ────────────────────────────────┐
│ 경로            ◀ 3/16 ▶  − +  맞춤  🌐번역  ⇥          │
├──────────────────────────────┬───────────────────────────┤
│                              │ 💬대화  📝퀴즈  🌐번역     │
│         PDF 페이지            ├───────────────────────────┤
│      (PyMuPDF 가 구운 PNG      │                           │
│       + 문장 좌표 오버레이)     │        400px              │
│                              │   (= Live2D 자리)          │
└──────────────────────────────┴───────────────────────────┘
```

### pdf.js 를 쓰지 않는 이유

BDI_edu 는 pdf.js 로 캔버스에 그렸지만 여기서는 **PyMuPDF 가 페이지를 PNG 로 굽고**
렌더러가 `<img>` 로 띄운다. CDN 을 못 쓰는 오프라인 데스크톱 앱이기 때문이고, 문장 강조는
어차피 pdf.js 텍스트 레이어가 아니라 서버가 준 정규화 좌표(0~1) 사각형을 이미지 위에
얹어서 만든다 — 저쪽도 같은 이유로 텍스트 레이어를 걷어냈다. 잃는 것이 없다.

### 원본은 읽기만 한다

사용자가 방금 클릭한 자기 파일이므로 **복사해 오지도, 고치지도 않는다.**
`경로 + mtime + 크기` 로 만든 `doc_id` 를 열쇠로 파생물만 캐시한다.

```
%APPDATA%/MIVIS/pdf_study/<doc_id>/
  text.txt     추출 본문      vec.json   임베딩(첫 질문 때 생성)
  tr_ko.json   페이지별 번역   pages/     렌더한 페이지 PNG
```

파일을 고치면 mtime 이 바뀌어 `doc_id` 가 갈리므로, 옛 캐시가 새 내용 행세를 하지 못한다.
임베딩은 **첫 질문·퀴즈 때** 만든다 — 열어 보기만 한 문서에 요금을 물리지 않기 위해서다.

### EDU 모드의 "교재 PDF 학습" 과는 다른 도구다

이름이 비슷해서 헷갈리기 쉬운데 둘은 하는 일이 다르다. 화면에 동시에 뜨지도 않는다 —
상단 `대화`/`학습` 토글로 모드를 바꿔야 한다.

|            | 메인 모드 · PDF 학습 탭        | 학습(EDU) 모드 · 교재 PDF 학습        |
| ---------- | ------------------------------ | ------------------------------------- |
| 여는 법    | 파일 패널에서 PDF 클릭         | EDU 툴바의 문서 아이콘                |
| 문서       | 디스크의 파일을 **그 자리에서** | BDI_edu 계정으로 **업로드**(사본이 생긴다) |
| 계정       | 필요 없음                      | BDI_edu 로그인 필요                   |
| 학습 기록  | 남지 않는다                    | 대화가 학생 기록에 쌓이고, 학습자 맥락이 답변에 반영된다 |
| 구현       | `main/features/pdf_study.py`            | `BDI_edu/interface/pdf_routes.py` (`:8000`) |

한 번 읽고 끝낼 문서면 메인 모드가 편하고, 진도·오답이 쌓여야 하는 교재면 EDU 모드다.

### 키가 없을 때

뷰어·페이지 이동·문장 호버는 LLM 과 무관하므로 그대로 동작하고, 대화/퀴즈/번역/OCR 만
"OpenAI API 키가 없습니다" 라고 분명히 말한다(빈 답으로 뭉개지 않는다). 임베딩·OCR 이
OpenAI 전용이라 `llm.provider` 가 anthropic 이어도 이 탭은 OpenAI 키를 쓴다.

구현: `main/features/pdf_study.py`(엔진) · `main/static/js/tabs/pdf_study.js`(화면) · `tests/test_pdf_study.py`.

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
> GPU 64MB 가 된다. 같은 GPU 에서 음성 엔진 서버와 STT 를 함께 돌린다면 VRAM 확보에 의미가 크다.
> (CPU 사용량은 텍스처와 무관했다 — 아래 참조)
>
> ```bash
> python -c "from PIL import Image; import os,glob
> [Image.open(f).convert('RGBA').resize((2048,2048), Image.LANCZOS).save(f,'PNG',optimize=True)
>  for f in glob.glob('main/static/live2d/huohuo/huohuo.8192/*.png')]"
> ```

### 동작

| 요구사항            | 구현                                                                                                                                                                                                    |
| ------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| FR-STG-01 렌더링    | pixi-live2d-display(Cubism 4/5), 무대 캔버스                                                                                                                                                            |
| FR-STG-02 시선 추적 | 마우스 위치 →`model.focus()`                                                                                                                                                                         |
| FR-STG-04 립싱크    | **실측 RMS 구동.** 렌더러는 PCM 을 캡처할 수 없어(Python 이 재생) 반대로 `voice.py` 가 25ms 창 RMS 를 밀어 준다 → `MivisLive2D.setMouth(0~1)`. pygame 이 없는 폴백 경로에서만 기존 난수 근사 |
| FR-STG-05 아이들    | 모델의 motion3 를 Idle 그룹으로 등록 + 눈깜빡임 파라미터 자동 주입                                                                                                                                      |
| FR-STG-06 상태      | `body[data-state]` 관찰 (chat.js·shell.js 무수정)                                                                                                                                                    |

**프레임률** — 설계서의 두 조항이 이 모델에선 동시에 성립하지 않는다:
NFR-PRF-01 "Live2D 60fps 유지" vs NFR-MOT-04 "유휴 시 CPU 3% 초과 금지".
실측(2560×1440, 12코어 기준 유휴 60초 평균):

| 구성                              | 유휴 CPU         | Live2D 순증       |
| --------------------------------- | ---------------- | ----------------- |
| Live2D OFF (기준선)               | 1.59 %           | —                |
| Live2D 60fps 고정                 | 4.95 %           | +3.36 %           |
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
