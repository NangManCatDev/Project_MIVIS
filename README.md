# JARVIS — AI 대화형 어시스턴트

아이언맨의 JARVIS처럼 동작하는 LLM 기반 대화형 AI 어시스턴트입니다.
**음성 입력**, **채팅 입력**, 그리고 **능동적 대화(BDI 모델)** 를 지원합니다.

---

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
| 🎮 Unity 3D | 3D 캐릭터 감정 애니메이션 및 립싱크 연동 |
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

### MCU 디버그 인터페이스

```bash
python debug.py
```

### .exe 빌드

```bash
# 메인 프로그램
python build_exe.py

# 디버그 인터페이스
python build_exe.py debug
```

빌드 결과물은 `dist/` 폴더에 생성됩니다:
- `Javis.exe`: 메인 프로그램
- `Javis_Debug.exe`: 디버그 인터페이스

---

## 화면 구성

```
┌─────────────────────────────────────────────────────┐
│  JARVIS — Just A Rather Very Intelligent System  ● ONLINE  │
├─────────────────────────────────────────────────────┤
│  ▶ CONVERSATION                                     │
│                                                     │
│  [HH:MM:SS] <JARVIS> 안녕하세요. 무엇을 도와드릴까요?│
│  [HH:MM:SS] <USER>   오늘 날씨 어때?                │
│  [HH:MM:SS] <JARVIS> 오늘 서울은 맑고...            │
│                                                     │
├─────────────────────────────────────────────────────┤
│  [ 입력창                              ] [전송]      │
├─────────────────────────────────────────────────────┤
│ 🎤 음성 인식 시작  🔊 TTS ON  🔄 대화 초기화        │
│ 🔧 MCU 디버그  🧠 BDI 디버그  ⚙️ 설정               │
└─────────────────────────────────────────────────────┘
```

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
| `default.txt` | 기본 JARVIS 프롬프트 |
| `assistant.txt` | 비서 스타일 |
| `casual.txt` | 캐주얼한 말투 |
| `technical.txt` | 기술 특화 |
| `emouto.txt` | 감정 표현 강조 |
| `bdi_template.txt` | BDI 래핑 템플릿 (직접 수정 가능) |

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
├── run.py                          # 메인 진입점
├── debug.py                        # MCU 디버그 진입점
├── config.json                     # 설정 파일 (자동 생성)
├── jarvis.log                      # 실행 로그
├── jarvis_state.db                 # 대화 상태 SQLite DB
│
├── main/                           # 메인 애플리케이션
│   ├── app.py                      # 애플리케이션 코어 (초기화, 콜백 연결)
│   ├── gui.py                      # JARVIS 스타일 GUI (tkinter)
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
│   ├── default.txt
│   ├── assistant.txt
│   ├── casual.txt
│   ├── technical.txt
│   ├── emouto.txt
│   └── bdi_template.txt            # BDI 래핑 템플릿
│
├── debug_interface/                # MCU 디버그 인터페이스
│   ├── app.py
│   ├── gui.py
│   ├── interfaces.py
│   └── config.py
│
├── unity/                          # Unity 3D 캐릭터 통합
│   ├── python/                     # Python ↔ Unity 통신 모듈
│   │   ├── communicator.py         # TCP/IP 통신
│   │   ├── response_analyzer.py    # LLM 응답 감정 분석
│   │   └── lipsync.py              # 립싱크 처리
│   └── unity_project/              # Unity 프로젝트
│
├── GPT-SoVITS/                     # GPT-SoVITS TTS 서버
├── TTS_Models/                     # TTS 모델 파일 (직접 배치)
└── requirements.txt
```

---

## 능동적 대화 파이프라인

JARVIS는 사용자의 입력 없이도 스스로 발화를 결정하는 능동적 대화 구조를 가집니다.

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

## Unity 3D 캐릭터 연동

LLM 응답의 감정을 분석하여 Unity 3D 캐릭터가 반응하도록 연동합니다.

### 활성화

```json
{
    "unity": {
        "enabled": true,
        "host": "localhost",
        "port": 8765,
        "auto_connect": true
    }
}
```

### 기능

- **감정 기반 애니메이션**: 응답 내용에 따라 기쁨/슬픔/놀람 등 감정 표현
- **키워드 기반 애니메이션**: 특정 키워드 감지 시 지정된 모션 재생
- **립싱크**: TTS 재생과 동기화된 입 모양 제어

자세한 내용은 [Unity 통합 가이드](unity/README.md) 참조.

---

## 로그 및 디버그

| 파일/도구 | 용도 |
|----------|------|
| `jarvis.log` | 전체 실행 로그 (INFO 레벨) |
| `jarvis_state.db` | 대화 상태 SQLite DB (발화 이력, 세션 정보) |
| `🔧 MCU 디버그` 버튼 | MCU/블루투스 연결 상태 확인 |
| `🧠 BDI 디버그` 버튼 | BDI 프롬프트 래핑 상태 확인 |
