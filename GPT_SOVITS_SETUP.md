# GPT-SoVITS API 서버 실행 가이드

## 1. GPT-SoVITS 프로젝트 설치

### 방법 1: GitHub에서 클론

```bash
# RVC-Boss 버전 (권장)
git clone https://github.com/RVC-Boss/GPT-SoVITS.git
cd GPT-SoVITS

# 또는 ZaVang 버전
git clone https://github.com/ZaVang/GPT-SoVits.git
cd GPT-SoVits
```

### 방법 2: 이미 설치되어 있는 경우

GPT-SoVITS 프로젝트가 다른 위치에 있다면, 그 경로를 기억해두세요.

## 2. 의존성 설치

```bash
# 가상 환경 생성 (선택사항)
conda create -n GPTSoVits python=3.10.13
conda activate GPTSoVits

# 또는 venv 사용
python -m venv venv
venv\Scripts\activate  # Windows

# 의존성 설치
cd GPT-SoVITS
pip install -r requirements.txt
```

## 3. 사전 학습된 모델 준비

GPT-SoVITS 프로젝트의 `pretrained_models` 디렉토리에 다음 모델들이 필요합니다:

- BERT 모델
- HuBERT 모델
- GPT 사전 학습 모델
- SoVITS 사전 학습 모델

자세한 내용은 GPT-SoVITS 프로젝트의 README를 참고하세요.

## 4. API 서버 실행

### 방법 1: 자동 실행 스크립트 사용 (권장)

이 프로젝트 루트에서:

```bash
python start_gpt_sovits_server.py
```

이 스크립트가 자동으로 GPT-SoVITS 프로젝트를 찾아서 실행합니다.

### 방법 2: 수동 실행

GPT-SoVITS 프로젝트 디렉토리로 이동:

```bash
cd GPT-SoVITS
```

API 서버 실행:

```bash
# api.py가 있는 경우
python api.py

# 또는 server/app.py가 있는 경우
python server/app.py
```

### 방법 3: 직접 경로 지정

GPT-SoVITS 프로젝트가 특정 위치에 있다면:

```bash
cd C:\path\to\GPT-SoVITS
python api.py
```

## 5. 서버 확인

서버가 성공적으로 실행되면:

- 기본 포트: `http://localhost:9880`
- API 엔드포인트: `http://localhost:9880/tts`

브라우저에서 `http://localhost:9880`에 접속하여 서버 상태를 확인할 수 있습니다.

## 6. Mivis 프로젝트와 연동

1. GPT-SoVITS API 서버를 실행합니다 (위 단계 참조)
2. `config.json`에서 TTS 설정 확인:
   ```json
   "tts": {
       "type": "gpt-sovits",
       "model_path": "TTS_Models/frieren",
       "api_url": "http://localhost:9880/tts"
   }
   ```
3. Mivis 프로젝트 실행:
   ```bash
   python run.py
   ```

## 문제 해결

### 서버가 시작되지 않는 경우

1. Python 버전 확인 (3.10 이상 권장)
2. 모든 의존성이 설치되었는지 확인
3. 포트 9880이 사용 중인지 확인
4. 모델 파일 경로가 올바른지 확인

### 연결 오류가 발생하는 경우

1. API 서버가 실행 중인지 확인
2. 포트 번호가 일치하는지 확인 (`config.json`의 `api_url`)
3. 방화벽 설정 확인

### 모델 로드 오류

1. `TTS_Models/frieren` 경로가 올바른지 확인
2. 모델 파일이 존재하는지 확인:
   - `logs_s2_v2Pro/G_*.pth` (GPT 모델)
   - `5-wav32k/*.wav` (참조 오디오)

## 참고 자료

- GPT-SoVITS GitHub: https://github.com/RVC-Boss/GPT-SoVITS
- GPT-SoVITS 문서: 프로젝트의 README.md 참고
