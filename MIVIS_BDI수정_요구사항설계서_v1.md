
# MIVIS BDI 기반 지속 의도 및 에이전트 오케스트레이션

## 요구사항 설계서

**문서 버전:** v1.0
**작성일:** 2026-08-09
**대상 시스템:** MIVIS
**상태:** 설계 단계

---

# 1. 개요

## 1.1 목적

본 설계서는 MIVIS의 기존 BDI(Belief-Desire-Intention) 시스템을 기반으로 사용자의 **지속적인 목표와 의도(Intention)를 관리**하고, 향후 전문 에이전트(Agent)를 오케스트레이션할 수 있는 구조를 정의한다.

본 단계에서는 BDI를 즉시 전체 오케스트레이터로 전환하지 않는다.

대신 다음 구조를 우선 확보한다.

> **BDI는 지속적인 의도를 관리하고, Agent는 목표를 수행하며, LLM Tool Calling은 실제 도구를 실행한다.**

이를 통해 현재의 단일 LLM + Tool Calling 구조를 유지하면서도 향후 멀티턴 작업, 백그라운드 작업, 전문 에이전트 및 선제적 행동으로 확장할 수 있도록 한다.

---

# 2. 설계 목표

## 2.1 핵심 목표

1. BDI 상태를 대화 간 지속적으로 유지한다.
2. 일반적인 단발성 질의에는 불필요한 BDI 오케스트레이션을 수행하지 않는다.
3. 사용자의 지속적인 목표가 발생하면 이를 Intention으로 등록한다.
4. 활성화된 Intention은 여러 턴에 걸쳐 유지한다.
5. Intention의 상태를 `active`, `suspended`, `completed`, `failed`, `dropped` 등으로 관리한다.
6. Agent와 Tool의 책임을 분리한다.
7. 기존 LLM Tool Calling 구조를 최대한 활용한다.
8. BDI 도입으로 일반 대화의 응답 지연시간이 증가하지 않도록 한다.
9. 향후 전문 Agent를 추가해도 MIVIS 핵심 애플리케이션을 대규모로 수정하지 않도록 한다.
10. 기존 BDI 추출 실패가 일반 대화 자체의 실패로 이어지지 않도록 한다.

---

# 3. 비목표

본 단계에서는 다음을 구현 목표로 포함하지 않는다.

* 모든 요청을 BDI Planner가 사전에 계획하는 구조
* 모든 Tool Call을 BDI가 직접 결정하는 구조
* 모든 Agent가 독립적인 LLM을 가지는 구조
* 모든 턴에서 별도의 Intent Classifier를 호출하는 구조
* 완전 자율형 Agent 시스템
* 복잡한 다중 Agent 협업 프로토콜
* 기존 LLM Tool Calling의 제거

즉, 본 단계는 **BDI 오케스트레이터의 기반을 만드는 단계**이다.

---

# 4. 전체 아키텍처

## 4.1 목표 아키텍처

```text
┌─────────────────────────────────────────────┐
│                  MIVIS                      │
│                                             │
│  User                                       │
│   │                                         │
│   ▼                                         │
│  Conversation / LLM                        │
│   │                                         │
│   ├───────────────┐                         │
│   │               │                         │
│   ▼               ▼                         │
│ Tool Calling   start_intention              │
│   │               │                         │
│   ▼               ▼                         │
│ Tools         BDI Core                      │
│                   │                         │
│             ┌─────┴─────┐                   │
│             │           │                   │
│          Belief      Intention              │
│                         │                   │
│                         ▼                   │
│                     Agent Layer             │
│                         │                   │
│                         ▼                   │
│                    Tool Calling             │
│                         │                   │
│                         ▼                   │
│                       Tools                 │
└─────────────────────────────────────────────┘
```

---

# 5. 책임 분리

## 5.1 LLM

LLM은 현재 대화에서 필요한 즉각적인 추론을 담당한다.

주요 책임:

* 사용자 발화 이해
* 일반적인 응답 생성
* 단발성 Tool 선택
* 지속적인 작업이 필요하다고 판단할 경우 `start_intention` 호출
* Agent 내부에서 필요한 작업 계획 수립

LLM은 BDI의 모든 의사결정을 직접 수행하지 않는다.

---

## 5.2 BDI Core

BDI Core는 MIVIS의 지속적인 상태와 목표를 관리한다.

### Belief

MIVIS가 사용자 및 현재 환경에 대해 알고 있는 상태.

예:

```json
{
  "key": "user_year",
  "value": "3rd_year"
}
```

### Desire

사용자 또는 MIVIS가 달성하려는 목표.

예:

```text
논문 3편을 비교한다.
```

### Intention

실제로 지속적으로 수행하기로 결정된 목표.

예:

```text
I-1042
목표: 논문 3편을 찾아 비교 분석
상태: active
```

---

# 6. Intention 모델

## 6.1 기본 데이터 구조

Intention은 최소 다음 정보를 가진다.

```json
{
  "id": "I-1042",
  "goal": "논문 3편을 찾아 비교 분석한다",
  "capability": "research",
  "args": {},
  "reason": "사용자가 여러 논문의 차이점을 요청함",
  "done_when": "3편의 논문을 비교한 결과가 생성됨",
  "status": "active",
  "proactive": false
}
```

## 6.2 필드 정의

| 필드           | 필수 | 설명                     |
| -------------- | ---- | ------------------------ |
| `id`         | O    | Intention 고유 식별자    |
| `goal`       | O    | 달성해야 하는 목표       |
| `capability` | △   | 담당 Agent의 능력        |
| `args`       | △   | Agent 실행에 필요한 인자 |
| `reason`     | △   | Intention 생성 이유      |
| `done_when`  | △   | 완료 조건                |
| `status`     | O    | 현재 상태                |
| `proactive`  | O    | 선제적 행동 허용 여부    |

---

# 7. Intention 상태

## 7.1 상태 종류

```text
active
suspended
completed
failed
dropped
```

### active

현재 수행 중인 Intention.

### suspended

사용자가 다른 주제로 이동했거나 일시적으로 작업을 중단한 상태.

### completed

목표를 달성한 상태.

### failed

시스템 또는 Agent의 실행 실패로 목표를 달성하지 못한 상태.

### dropped

사용자 또는 시스템 정책에 의해 더 이상 수행하지 않는 상태.

---

# 8. 상태 전이

```text
                 ┌────────────┐
                 │   active   │
                 └─────┬──────┘
                       │
          ┌────────────┼────────────┐
          │            │            │
          ▼            ▼            ▼
     suspended     completed      failed
          │
          ▼
       active

active ───────────────► dropped
```

시스템은 상태를 임의로 삭제하지 않는다.

특히 `suspended` 상태는 기존 작업의 문맥을 보존해야 한다.

---

# 9. 지속 작업 생성 인터페이스

## 9.1 `start_intention`

LLM이 지속적인 작업을 생성해야 한다고 판단할 경우 `start_intention` Tool을 호출한다.

예:

```text
사용자:
논문 세 편 찾아서 비교하고 정리해줘.
```

LLM:

```text
start_intention(
    goal="논문 세 편을 찾아 비교하고 정리한다",
    capability="research"
)
```

시스템:

```text
Intention 생성
    ↓
I-1042
    ↓
status = active
```

---

# 10. 일반 Tool과 Intention의 구분

## 10.1 단발성 작업

```text
"지금 몇 시야?"

        ↓

get_time()
        ↓
응답
```

BDI 지속 작업을 생성하지 않는다.

## 10.2 지속 작업

```text
"논문 세 편 찾아서 비교해줘."

        ↓

start_intention()
        ↓

Intention 생성
        ↓

ResearchAgent
        ↓

Tool Calling
```

따라서 `start_intention`은 단순한 Tool이 아니라 **지속적인 작업 영역으로 진입하는 인터페이스**로 취급한다.

---

# 11. Sticky Intention

## 11.1 목적

활성화된 Intention이 존재하는 동안 매 턴마다 새로운 BDI 진입 여부를 판단하지 않는다.

```text
active intention 존재?
        │
   ┌────┴────┐
   │         │
  NO        YES
   │         │
일반 경로   BDI context
             │
             ▼
          Agent 수행
```

## 11.2 원칙

Intention이 `active` 상태인 동안 해당 Intention은 지속된다.

다음 조건 중 하나가 발생할 때까지 자동으로 제거하지 않는다.

* `completed`
* `failed`
* `dropped`
* 명시적인 사용자 중단

---

# 12. Agent Layer

## 12.1 Agent의 역할

Agent는 특정 capability를 전문적으로 수행하는 실행 주체다.

예:

```text
ResearchAgent
CalendarAgent
KnowledgeAgent
SystemAgent
```

Agent는 공통 인터페이스를 제공한다.

```python
class Agent:

    name: str
    capabilities: list[str]

    def run(self, goal, context):
        ...
```

---

# 13. Agent와 Tool의 관계

Agent는 Tool을 직접 대체하지 않는다.

```text
BDI
 ↓
ResearchAgent
 ↓
LLM
 ├── search()
 ├── download()
 ├── extract_pdf()
 └── analyze()
```

즉:

> BDI → Agent → LLM → Tool

구조를 기본으로 한다.

---

# 14. BDI와 Tool Calling의 책임 경계

| 구성요소     | 판단 대상                                  |
| ------------ | ------------------------------------------ |
| BDI          | 이 목표를 계속 수행해야 하는가             |
| Agent        | 이 목표를 어떤 전문 능력으로 수행할 것인가 |
| LLM          | 현재 목표를 어떻게 해결할 것인가           |
| Tool Calling | 실제로 어떤 도구를 호출할 것인가           |
| Tool         | 실제 외부 작업 수행                        |

BDI는 `search()`나 `get_weather()`와 같은 세부 Tool을 직접 선택하지 않는다.

---

# 15. Belief 업데이트 요구사항

## 15.1 기본 원칙

Belief 읽기는 모든 대화에서 허용한다.

Belief 데이터는 DB에서 읽어 현재 대화 컨텍스트에 제공할 수 있다.

## 15.2 Belief 추출

현재 구조의 사후 BDI 업데이트를 유지할 수 있다.

단, 추출 결과가 없을 경우:

```text
변화 없음
```

으로 처리한다.

기존 Belief를 삭제하거나 초기화해서는 안 된다.

## 15.3 예외 처리

Belief 추출 실패는 일반적인 대화 응답 실패로 취급하지 않는다.

```text
BDI extraction failure
        ↓
기존 상태 유지
        ↓
일반 대화 정상 진행
```

---

# 16. Desire / Intention 업데이트

Desire와 Intention은 지속적인 목표가 존재하는 경우 중심으로 관리한다.

일반적인 단발성 질의에 대해 매번 새로운 Intention을 생성하지 않는다.

예:

```text
"안녕"
→ Intention 생성 없음

"파이썬에서 리스트가 뭐야?"
→ Intention 생성 없음

"논문 3편 분석해서 비교해줘."
→ Intention 생성
```

---

# 17. 기존 BDI 추출 시스템과의 호환성

현재의 사후 BDI 업데이트 시스템은 즉시 제거하지 않는다.

초기 단계에서는:

```text
사용자 입력
 ↓
LLM
 ↓
응답
 ↓
기존 BDI extraction
```

구조를 유지한다.

이 구조는 다음 용도로 사용한다.

1. Belief 업데이트
2. 생성된 Intention 보완
3. `proactive` 상태 갱신
4. 기존 기능과의 호환성 유지

---

# 18. Proactive Action

현재 MIVIS의 `proactive` 기능은 유지한다.

Intention:

```json
{
  "proactive": true
}
```

인 경우 기존 proactive 발화 시스템과 연계할 수 있다.

향후에는 다음과 같이 확장한다.

```text
Intention
 ↓
상태 변화 감지
 ↓
BDI 재평가
 ↓
proactive condition
 ↓
UtteranceDecisionEngine
 ↓
사용자에게 선제적 발화
```

---

# 19. BDI 진입 비용 관리

## 19.1 원칙

별도의 Intent Classifier를 추가하지 않는다.

BDI 진입 여부는 기존 LLM Tool Calling에 통합한다.

```text
LLM
 ├── 일반 Tool
 ├── start_intention
 └── 일반 응답
```

따라서 일반적인 질의에서 별도의 분류 모델 호출을 추가하지 않는다.

---

# 20. 지연시간 요구사항

일반적인 단발성 요청에 대해 BDI 오케스트레이션으로 인한 추가적인 **동기식 LLM 호출을 발생시키지 않는다.**

특히 다음 요청에서 별도의 Planner 호출이 없어야 한다.

```text
"안녕"
"오늘 몇 시야?"
"파이썬이 뭐야?"
```

`start_intention`이 호출된 경우에만 지속 작업 경로로 진입한다.

---

# 21. 실패 처리

## 21.1 BDI 실패

BDI 처리 실패가 일반 대화의 실패로 전파되어서는 안 된다.

```text
BDI 실패
 ↓
기존 상태 유지
 ↓
기존 LLM 경로로 fallback
```

## 21.2 Agent 실패

Agent 실행 실패 시 Intention을:

```text
active → failed
```

로 변경할 수 있어야 한다.

단, 자동 재시도 정책은 별도 정책으로 관리한다.

---

# 22. Agent Registry

MIVIS는 Agent를 중앙에서 등록하고 검색할 수 있는 Registry를 제공한다.

예:

```python
agent_registry.register(ResearchAgent())
agent_registry.register(CalendarAgent())
agent_registry.register(KnowledgeAgent())
```

검색:

```python
agent = agent_registry.get("research")
```

이를 통해 Agent 등록 로직을 `MivisApp` 내부에서 분리한다.

---

# 23. Tool Registry와의 관계

향후 구조는 다음과 같이 분리한다.

```text
MivisApp
 ├── AgentRegistry
 ├── ToolRegistry
 ├── BDIState
 └── ConversationManager
```

MivisApp이 모든 Agent와 Tool의 구현 세부사항을 직접 관리하지 않는다.

---

# 24. MivisApp 리팩토링 요구사항

현재 대형 `MivisApp` 클래스에 집중되어 있는 기능을 점진적으로 분리한다.

우선순위:

### 1순위

Agent 등록 및 실행

### 2순위

BDI 상태 관리

### 3순위

Tool 등록 및 관리

### 4순위

Conversation / LLM 처리

리팩토링 과정에서도 기존 기능을 유지해야 한다.

---

# 25. 관찰 및 로깅

초기 단계에서는 BDI가 실제 오케스트레이션을 직접 수행하지 않더라도 예측 정보를 기록한다.

예:

```json
{
  "intention_id": "I-1042",
  "predicted_capability": "research",
  "actual_tool_calls": [
    "search",
    "download_pdf"
  ]
}
```

이를 통해 다음을 측정한다.

* BDI capability 예측 정확도
* 실제 Tool 사용과의 일치율
* Intention 생성 빈도
* Intention 완료율
* Intention 실패율
* proactive 발화 발생률

---

# 26. 단계별 구현 계획

## Phase 1 — 구조적 기반

* Agent 인터페이스 정의
* Agent Registry 추가
* 기존 Tool/클로저를 Agent 단위로 점진적 분리
* 기존 동작 유지

**목표:** MivisApp의 책임 분리

---

## Phase 2 — Intention Schema

* Intention ID 추가
* `capability` 추가
* `status` 추가
* `done_when` 추가
* 기존 Intention과의 호환성 확보

**목표:** 사람이 읽는 산문형 Intention을 실행 가능한 상태 객체로 발전

---

## Phase 3 — `start_intention`

* LLM Tool로 등록
* 지속 작업 생성
* Intention을 DB에 저장
* `active` 상태 관리

**목표:** BDI 진입점을 Tool Calling에 통합

---

## Phase 4 — Sticky Intention

* active Intention 조회
* 활성 Intention의 컨텍스트 유지
* suspend/resume 지원
* 완료/실패/중단 처리

**목표:** 멀티턴 작업 지원

---

## Phase 5 — 첫 번째 Agent 오케스트레이션

첫 번째 대상으로 ResearchAgent를 권장한다.

```text
BDI
 ↓
ResearchAgent
 ↓
LLM
 ↓
Tools
```

**목표:** 실제 BDI → Agent → Tool 경로 검증

---

## Phase 6 — Proactive Integration

* Intention 상태 변화 감지
* 완료/변화 이벤트 처리
* 기존 UtteranceDecisionEngine과 연결

**목표:** 지속적인 작업과 선제적 상호작용 연결

---

## Phase 7 — 전문 Agent 확장

필요에 따라 다음 Agent를 추가한다.

```text
ResearchAgent
CalendarAgent
KnowledgeAgent
SystemAgent
...
```

Agent가 증가하더라도 BDI Core의 인터페이스는 유지한다.

---

# 27. 기능 요구사항 요약

| ID      | 요구사항                                                      | 우선순위 |
| ------- | ------------------------------------------------------------- | -------- |
| BDI-001 | Belief를 지속적으로 저장/조회해야 한다                        | 높음     |
| BDI-002 | Intention을 식별할 수 있는 ID를 제공해야 한다                 | 높음     |
| BDI-003 | Intention 상태를 관리해야 한다                                | 높음     |
| BDI-004 | 지속 작업 생성 인터페이스를 제공해야 한다                     | 높음     |
| BDI-005 | Active Intention을 여러 턴 동안 유지해야 한다                 | 높음     |
| BDI-006 | Intention suspend/resume을 지원해야 한다                      | 중간     |
| BDI-007 | Agent capability를 Intention에 기록할 수 있어야 한다          | 높음     |
| BDI-008 | Agent Registry를 제공해야 한다                                | 높음     |
| BDI-009 | Agent와 Tool을 분리해야 한다                                  | 높음     |
| BDI-010 | 기존 Tool Calling을 유지해야 한다                             | 높음     |
| BDI-011 | BDI 실패 시 기존 경로로 fallback해야 한다                     | 높음     |
| BDI-012 | proactive 기능과 연계할 수 있어야 한다                        | 중간     |
| BDI-013 | BDI 관련 주요 상태를 로깅해야 한다                            | 중간     |
| BDI-014 | 일반 질의에서 추가적인 동기식 Planner 호출을 하지 않아야 한다 | 높음     |

---

# 28. 비기능 요구사항

## 성능

* 일반 대화에 추가적인 동기식 BDI LLM 호출을 발생시키지 않는다.
* 지속 작업 생성 시에만 추가적인 오케스트레이션 경로를 활성화한다.
* 기존 스트리밍 응답 구조를 최대한 유지한다.

## 안정성

* BDI 실패가 일반 응답 실패로 전파되지 않아야 한다.
* Agent 실패를 Intention 상태로 표현할 수 있어야 한다.
* 기존 상태가 BDI 추출 실패로 손상되어서는 안 된다.

## 확장성

* 새로운 Agent 추가 시 MivisApp 핵심 로직의 수정량을 최소화한다.
* 새로운 Tool 추가와 Agent 추가를 독립적으로 수행할 수 있어야 한다.
* 향후 멀티 Agent 구조로 확장할 수 있어야 한다.

## 유지보수성

* MivisApp의 Agent 구현 의존도를 낮춘다.
* BDI 상태 관리와 LLM 대화 처리를 분리한다.
* Tool 등록과 Agent 등록을 중앙 Registry에서 관리한다.

---

# 29. 성공 기준

본 설계의 1차 성공 기준은 **"BDI가 실제 오케스트레이터가 되었는가"가 아니다.**

다음 조건을 만족하면 1차 목표를 달성한 것으로 본다.

1. 일반 대화가 기존과 동일하게 동작한다.
2. `start_intention`을 통해 지속 작업을 생성할 수 있다.
3. 생성된 Intention이 여러 턴 동안 유지된다.
4. Intention 상태를 확인할 수 있다.
5. Agent를 독립적인 객체로 등록할 수 있다.
6. BDI와 Tool Calling의 책임이 분리되어 있다.
7. BDI 처리 실패가 일반 대화를 중단시키지 않는다.
8. 기존 proactive 기능이 유지된다.
9. 향후 Agent orchestration을 추가할 명확한 seam이 존재한다.

---

# 30. 최종 설계 원칙

MIVIS의 BDI 시스템은 단순한 Intent Router가 아니다.

핵심 역할은 다음과 같다.

> **"MIVIS가 지금 무엇을 알고 있으며(Belief), 무엇을 달성하려 하고(Desire), 무엇을 실제로 계속 수행하기로 했는가(Intention)를 관리한다."**

그리고 실행 계층은 다음과 같이 분리한다.

```text
                    ┌──────────────┐
                    │     BDI      │
                    │              │
                    │ 지속 목표 관리 │
                    └──────┬───────┘
                           │
                           ▼
                    ┌──────────────┐
                    │    Agent     │
                    │              │
                    │ 전문 능력 수행 │
                    └──────┬───────┘
                           │
                           ▼
                    ┌──────────────┐
                    │     LLM      │
                    │              │
                    │ 작업 추론     │
                    └──────┬───────┘
                           │
                           ▼
                    ┌──────────────┐
                    │    Tools     │
                    │              │
                    │ 실제 실행     │
                    └──────────────┘
```

따라서 MIVIS의 장기적인 아키텍처 방향은 다음으로 정의한다.

> **BDI는 지속성을 담당하고, Agent는 전문성을 담당하며, LLM은 추론을 담당하고, Tool은 실행을 담당한다.**

이 책임 경계를 유지하는 것을 본 설계의 최우선 원칙으로 한다.
