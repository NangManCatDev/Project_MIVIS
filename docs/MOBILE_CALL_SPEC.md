# MIVIS 전화 채널 — 모바일 게이트웨이 계약서 v1

안드로이드 앱(별도 레포)이 읽는 계약서. 구현은 `main/mobile_gateway.py` ·
`main/call_session.py`, 검증은 `tests/test_mobile_gateway.py`.

---

## 0. 전제

- **PC 가 본체다.** PC 가 꺼져 있으면 이 입구도 없다. 그건 고장이 아니라 설계다 —
  앱은 "MIVIS 자는 중"을 보여주면 되고, 오프라인 큐는 이 버전의 범위가 아니다.
- **Tailscale.** 폰과 PC 가 같은 tailnet 에 있어야 한다. 포트포워딩도 공개 URL 도 없다.
  기기 인증은 Tailscale 이 하고, 아래 토큰은 같은 tailnet 안의 다른 기기에 대한
  두 번째 자물쇠다.
- **PTT(무전기).** 버튼을 누르는 동안 녹음하고, 떼면 한 turn 이 끝난다. 전이중 통화·VAD·
  에코 제거는 이 버전에 없다.
- **STT 는 폰이 한다.** 안드로이드 내장 인식기가 말하는 **동안** 이미 돌기 때문에,
  발화가 끝난 뒤에야 시작하는 서버 인식보다 빠르다. 원본 WAV 는 보험으로 함께 올린다.
- **음성 답변은 일본어다.** 엔진(Style-Bert-VITS2)이 일본어 전용이라 한국어 음성은
  물리적으로 나오지 않는다. 그래서 앱은 **한국어 텍스트를 항상 함께 보여준다** —
  화면을 안 보는 완전 핸즈프리가 아니라는 것을 전제로 UI 를 짠다.

## 1. 설정 (PC 쪽, `config.json`)

게이트웨이는 **기본적으로 뜨지 않는다.** 아래를 넣어야 열린다.

```json
"mobile": {
  "enabled": true,
  "bind": "tailscale",
  "port": 8138,
  "token": "<32자 이상 랜덤 문자열>"
}
```

| 키 | 뜻 |
|---|---|
| `enabled` | 꺼져 있으면 아무 문도 열리지 않는다 |
| `bind` | `"tailscale"` 이면 이 PC 의 tailnet IPv4 를 기동 때 **스스로 찾아** 쓴다(재인증으로 IP 가 바뀌어도 따라간다). `100.x.x.x` 를 직접 적어도 된다. `127.0.0.1`(기본)이면 폰에서 못 닿는다. `0.0.0.0` 은 권하지 않는다 |
| `tailscale_exe` | `tailscale.exe` 를 자동으로 못 찾을 때만 지정 |
| `port` | 기본 8138. 렌더러용 8137 과 **다른 포트여야 한다** |
| `token` | 24자 미만이면 게이트웨이가 기동을 거부한다 |

> ⚠ **8137 은 절대 노출하지 마라.** 그 소켓의 `settings_get_config` 는 config 전체
> (= 평문 LLM API 키)를 돌려준다. 이 게이트웨이는 그 목록을 한 줄도 재사용하지 않는다.

토큰 만들기: `python -c "import secrets;print(secrets.token_urlsafe(32))"`

### 폰에서 안 닿을 때 — 막히는 곳은 둘뿐이다

1. **게이트웨이가 loopback 만 듣고 있다.** `netstat -ano | findstr 8138` 이
   `127.0.0.1:8138` 이면 이것이다. USB(`adb reverse`)로는 되는데 tailnet 으로는
   안 되는 증상이 정확히 이 모양이다. `bind` 를 `"tailscale"` 로 두고 MIVIS 를 다시 켠다.
   기동 로그에 어떤 주소로 열었는지, 못 열었으면 왜인지 한 줄로 적힌다.
2. **Windows 방화벽.** Tailscale 어댑터는 보통 **개인(Private)** 프로필이다. 방화벽
   팝업에서 한 번 '취소'를 누르면 그 python 실행 파일에 대한 Block 규칙이 생기고,
   Block 은 Allow 보다 우선해서 이후 무엇을 허용해도 소용이 없다. 확인·해제:

   ```powershell
   # 팝업에서 '차단'을 눌러 생긴 규칙이 있는지
   Get-NetFirewallRule -Enabled True -Direction Inbound -Action Block |
     Where-Object DisplayName -eq 'python.exe'

   # 최소 범위로 열기 — Tailscale 어댑터 + tailnet 대역 + 8138 만
   New-NetFirewallRule -DisplayName "MIVIS mobile gateway (Tailscale 8138)" `
     -Direction Inbound -Action Allow -Protocol TCP -LocalPort 8138 `
     -Program "<백엔드 python.exe 경로>" -InterfaceAlias "Tailscale" `
     -RemoteAddress 100.64.0.0/10 -Profile Private
   ```

   실행 파일 경로는 실제로 듣고 있는 프로세스의 것이어야 한다 —
   개발 실행은 시스템 python, 배포본은 `MivisBackend.exe` 다.

확인: 폰 브라우저로 `http://<PC tailnet IP>:8138/v1/health` 를 연다. **401 이 뜨면 성공**이다
(길은 뚫렸고 토큰만 없는 것). 연결 거부·시간 초과면 위 둘 중 하나가 아직 남아 있다.

## 2. 인증

모든 요청에 `Authorization: Bearer <token>`. 실패는 전부 동일한 `401`
(`{"ok":false,"error":"unauthorized"}`) — 어디서 틀렸는지 알려주지 않는다.
비교는 상수 시간(`hmac.compare_digest`)이다.

## 3. 통화 상태 기계

```
        POST /v1/call/start
   없음 ──────────────────────▶ 통화중 ──┐
                                  │      │ POST /{id}/say   (여러 번)
                                  │      │ POST /{id}/audio (say 마다 뒤따라)
                                  │      │ GET  /{id}/stream (한 번, 계속 열어둠)
                                  │◀─────┘
                                  │
        POST /v1/call/{id}/end    ▼
                                끝남 ── say 거절(400), stream 은 end 이벤트로 닫힘
```

앱이 죽거나 끊겨도 PC 쪽 통화는 살아 있다. 다시 붙으려면 `GET /v1/health` 의
`active_calls` 에서 `call_id` 를 찾아 `stream` 을 다시 열면 된다. 다만 **끊긴 동안
쌓인 스트림 이벤트는 큐에 남아 있다가 흘러나온다**(상한 512건). 넘치면 **새 이벤트가
버려진다** — 이미 줄 서 있는 것을 밀어내면 `seq` 연속성이 깨져 재생이 어긋나기 때문이다.
폐기는 로그에 남는다. 앱이 스트림을 오래 안 읽으면 음성 조각을 놓칠 수 있으니, 통화 중에는
스트림을 계속 열어 두는 것이 앱의 책임이다.

## 4. API

### `GET /v1/health`

```json
{"ok": true, "character": "Elaina", "llm": true, "tts": true, "active_calls": [ {...} ]}
```

`llm:false` 는 "MIVIS 는 켜졌지만 아직 준비 중" — 앱은 이걸 "꺼짐"과 구분해서 보여줘야
한다. 사용자가 전화를 걸었는데 아무 답이 없는 것과, 아직 부팅 중인 것은 다른 사건이다.

### `POST /v1/call/start`

요청 본문 없음.

```json
{"ok": true, "call_id": "31c68fba16e6", "cid": "cb95...", "title": "통화 14:32",
 "character": "Elaina",
 "started_at": "2026-08-19T14:32:05", "ended_at": null, "turns": 0, "alive": true}
```

`character` 는 지금 말하는 캐릭터 이름이다. 앱은 답변 말풍선 머리에 이 이름을 적는다 —
PC 화면과 같은 문법이라, 답변이 '누가 한 말'로 읽힌다.

부작용: PC 화면에 통화 탭이 뜬다. **포커스는 뺏지 않는다** — 탭과 미읽음 배지로만 알린다.

### `POST /v1/call/{call_id}/say`

```json
{"text": "우유 사두라고 적어줘", "turn_id": "t1", "sent_at_ms": 1755652800123}
```
→ `{"ok": true, "turn_id": "t1", "turn": 1}`

**즉시 202 성격으로 돌아온다.** 답변은 이 응답이 아니라 `stream` 으로 온다.
빈 텍스트는 400, 없는/끝난 통화는 404/400.

`sent_at_ms` 는 선택이다 — 폰이 이 요청을 **보낸 순간**의 epoch(ms). 서버가 자기 수신
시각과의 차로 턴 예산의 `tx` 구간을 잰다(설계서 §8.1).
⚠ 안 보내면 `tx` 는 `null` 이다. 보내더라도 **기기 시계가 어긋나면** 음수나 비상식적인
값이 나오는데, 그건 서버가 걸러 `null` 로 떨어뜨린다 — 지어낸 수치보다 `—` 가 낫다.

### `POST /v1/call/{call_id}/audio` (multipart)

| 필드 | 값 |
|---|---|
| `turn_id` | `say` 에 쓴 것과 같은 값 |
| `file` | WAV. 상한 8MB(초과 시 413) |

→ `{"ok": true, "bytes": 41234}`

**`say` 와 순서를 묶지 마라.** 텍스트를 먼저 보내 LLM 을 출발시키고, 오디오는 뒤따라
백그라운드로 올린다. 업로드를 기다렸다 말하면 폰 STT 가 빠른 이유가 사라진다.
업로드 실패는 통화를 막지 않는다 — 조용히 재시도하거나 포기해도 된다(보험이다).

### `GET /v1/call/{call_id}/stream` (SSE)

`text/event-stream`. 조용하면 15초마다 `: keepalive` 주석이 온다(모바일 NAT 유휴 차단 방지).

| event | data |
|---|---|
| `call_started` | `{call_id, cid, title}` |
| `turn_budget` | `{turn_id, tx, stt, llm, tts, play}` — 이 턴의 구간별 실소요(ms). **못 잰 구간은 `null` 이다** — 0 은 "빨랐다"로 읽히므로 절대 0 을 넣지 않는다. 합계 데드라인 800ms(설계서 §8.1) |
| `bdi_rail` | `{path:[{stage,loops,kind}], op, ms}` — BDI 단계·재계획 횟수·실행 중인 작업(설계서 §6.4) |
| `user_said` | `{text, turn_id}` — 내가 한 말이 접수됐다. 앱이 보낸 turn 이면 이미 그려 뒀으므로 무시하고, **아니면**(재접속 등) 화면에 추가한다 |
| `answer_start` | `{}` — 답변 시작 |
| `answer_delta` | `{text}` — **한국어** 텍스트 조각. 이어 붙여 화면에. 감정 태그는 서버가 제거한 뒤 보낸다 |
| `answer_end` | `{text, jp}` — 완성된 한국어 답변 전문과 **실제로 발화된 일본어 원문**. 일본어를 한 문장도 말하지 않은 턴(일본어 모드 꺼짐·에이전트 실패·즉시 barge-in)은 `jp: null` 이다 — 빈 문자열이나 한국어를 넣지 않는다. 폰은 값이 있으면 그것이 발화된 문장이라 믿고 일본어 폰트로 그린다 |
| `audio` | `{seq, bytes, url}` — **일본어** 음성 조각이 준비됨 |
| `error` | `{text}` — 이번 turn 의 답을 만들지 못했다. 통화는 계속된다 |
| `call_ended` | `{seconds}` |
| `end` | `{}` — 스트림 종료. 여기서 연결을 닫는다 |

`error` 는 통화를 끝내지 않는다 — 다시 말하면 된다. 앱은 이걸 사용자에게 **들리게**
알려야 한다(짧은 톤이나 화면 배너). 화면에는 오류가 떴는데 전화만 조용하면 사용자는
통화가 끊긴 줄 안다.

### `GET /v1/call/{call_id}/audio/{seq}`

`audio` 이벤트의 `url` 이 이것이다. `audio/wav` 를 돌려준다. 토큰 필요.

**왜 바이트를 스트림에 안 싣는가**: 폰은 지하철에서 끊긴다. 파일로 두면 조각마다 따로
받고 실패한 것만 다시 받을 수 있다. 덤으로 통화 녹음이 PC 에 남는다.

### `POST /v1/call/{call_id}/end`

→ 종료된 세션 정보. PC 쪽 출구가 떨어지고 탭의 맥동이 멈추며 통화 길이가 라벨에 붙는다.
**대화 탭은 자동 보관되지 않는다** — 끊자마자 사라지면 "방금 뭐라 했더라"를 확인할 수 없다.

> **통화는 PC 쪽에서도 끊길 수 있다.** 통화 탭에 '끊기' 버튼이 있어서, 폰이 사라졌을 때
> (배터리·지하철) 사람이 정리할 수 있다. 앱은 자기가 요청하지 않아도 `call_ended`/`end`
> 가 올 수 있다고 보고, 그때 통화 UI 를 닫아야 한다.

## 5. 오디오 재생 규칙

1. `seq` 는 1부터 **연속**이다. 순서대로 이어 붙여 gapless 로 재생한다.
2. `seq` N 을 받기 전에 N+1 이 오면 N 을 기다린다(스트림 순서는 보장되지만 다운로드는 병렬).
3. 다운로드 실패는 그 `url` 만 재시도한다. 조각 하나를 끝내 못 받으면 건너뛴다 —
   말 한 조각이 빠지는 게 통화가 멈추는 것보다 낫다.
4. 사용자가 다음 PTT 를 누르면 **재생 중인 조각을 즉시 버린다**(barge-in). PC 쪽에서도
   그 대화의 세대가 올라가 남은 조각이 더는 생성되지 않는다.

## 6. 화면 (앱)

- **한국어 텍스트와 일본어 음성을 같이 낸다.** `answer_delta` 를 실시간으로 흘리고
  동시에 오디오를 재생한다. 둘은 같은 답변의 두 표현이지 번역 쌍이 아니다.
- 사용자 발화 버블에 **원본 재생 버튼**을 둔다. STT 가 "커피 사와"를 "코피 사와"로
  적었을 때 귀로 확인할 수 있어야 한다. 이게 WAV 를 올리는 진짜 이유다.
- 폰 STT 언어는 **한국어**로 고정한다. PC 의 `voice.language` 는 지금 `ja-JP` 이고
  그건 다른 축이다 — 절대 공유하지 마라.

## 7. 에러

| 코드 | 뜻 | 앱이 할 일 |
|---|---|---|
| 401 | 토큰 문제 | 설정으로 보낸다. 재시도 금지 |
| 404 | 없는 통화/조각 | 통화를 새로 시작 |
| 400 | 빈 발화·끝난 통화 | 상태 재동기화(`/v1/health`) |
| 413 | 오디오 초과 | 보험 업로드만 포기(통화는 계속) |
| 503 | 통화를 열 수 없음 | 잠시 뒤 재시도 |
| 연결 실패 | PC 꺼짐 또는 Tailscale 미연결 | "MIVIS 자는 중" |

## 8. 이 버전의 범위 밖

전이중 통화 · VAD · 에코 제거 · FCM 푸시(= MIVIS 가 거는 전화) · 오프라인 큐 ·
Health Connect 직결 · 위치 스트림 · 통화 파형 UI.
