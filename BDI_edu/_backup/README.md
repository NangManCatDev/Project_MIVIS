# _backup — 아카이브 폴더

현재 BDI_edu 실행에는 사용되지 않는 레거시/백업 파일 보관소.

| 파일 | 원위치 | 비고 |
|---|---|---|
| chat_ui_backup.py | interface/ | interface/chat_ui.py 이전 버전 |
| chat_ui_prompt.py | interface/ | 프롬프트 전용 FastAPI 변형 (Dockerfile.prompt가 사용) |
| chat_ui_prompt.txt | interface/ | 프롬프트 샘플 텍스트 |
| Dockerfile.chat | / | 메인 Dockerfile과 내용 동일한 중복 |
| Dockerfile.prompt | / | 레거시 chat_ui_prompt 전용 Docker |

공식 진입점은 [../start_local.bat](../start_local.bat) / [../start_local.sh](../start_local.sh)이며
`uvicorn interface.chat_ui:app`을 실행한다.
