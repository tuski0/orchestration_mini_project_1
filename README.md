# 음성 비즈니스 메일 자동화

[KANT 미니 프로젝트 #1](https://app.notion.com/p/42c1769337a18091af30ea3a485c5044). 녹음 파일을 Gemini 3.6 Flash에 직접 전달해 내용을 전사하고 메일 초안을 작성한다. 주소록을 조회하거나 갱신한 뒤, 품질 평가와 초안 보완을 거친 결과를 콘솔에 출력한다. **실제로 메일을 전송하지 않는다.**

## 실행

1. 프로젝트 루트에 `.env`가 없다면 `.env.example`을 복사한다. `GOOGLE_API_KEY`, `POSTGRES_PASSWORD`, `DATABASE_URL`에 로컬 값을 넣는다. 기존 `.env`가 있으면 덮어쓰지 않는다. DB 비밀번호는 Compose와 연결 URL에 같은 값을 쓰고, URL에 예약 문자가 들어가면 인코딩한다.
2. PostgreSQL과 API를 시작한다.

```bash
uv sync --locked
docker compose up -d
uv run orchestration-mini-project-1
```

3. [로컬 화면](http://127.0.0.1:8000) 또는 [Swagger 문서](http://127.0.0.1:8000/docs)를 연다. 이 앱은 수업용 로컬 실행을 전제로 한다. 실제 개인정보가 들어 있는 녹음 대신 가짜 음성을 사용한다. 입력한 음성은 Gemini에 전달된다.

## API

```bash
curl -X POST http://127.0.0.1:8000/v1/voice-mail/process \
  -H 'Content-Type: application/json' \
  -d '{"audio_path":"/absolute/path/test.wav","thread_id":"demo-1"}'

curl http://127.0.0.1:8000/v1/voice-mail/demo-1/history
```

음성 파일 경로는 API 프로세스 기준이다. WAV·MP3·M4A(최대 10 MiB)를 받는다. 이력 API는 최신 상태와 체크포인트를 최신순으로 반환한다.

## 발제 흐름

`process_audio → sync_contacts → critique_draft → (refine_draft → critique_draft) → send_email`

- 상태는 `VoiceMailState(TypedDict)`로 관리한다. 오디오를 분석해 전사문, 수신자, 제목, 본문, 마감일을 추출한다.
- 명시된 이메일은 주소록에서 먼저 조회하고, 없으면 이름과 함께 등록한다. 명시적으로 주소 변경을 요청했고 기존 이름이 한 명과 일치할 때만 갱신한다. 이름만 주어지면 결과가 한 명일 때만 이메일을 선택한다. 동명이인이나 주소 미확정 시 주소를 임의로 만들지 않는다.
- 4점 이상이거나 이미 두 번 수정했으면 모의 발송 노드로 넘어간다. 수신자가 미확정이면 `missing_recipient`로 끝난다.
- FastAPI의 `lifespan`에서 `AsyncPostgresSaver`를 초기화한다. 주소록 테이블과 그래프 체크포인트 테이블은 별개다.

## 테스트

```bash
uv run --locked python -m unittest discover -s tests -v
RUN_POSTGRES_TESTS=1 uv run --locked python -m unittest discover -s tests -v
```

통합 테스트는 Gemini 대신 가짜 응답을 사용하며, 로컬 PostgreSQL에 임시 스키마를 만들어 실행한다. 4점 통과, 최대 2회 제한, 연락처 중복 방지, 서버 재시작 후 이력 조회를 확인한다.

## 코드를 읽는 순서

1. `state.py`: 공유 상태, 5개 노드, 점수에 따른 분기. 어떤 값이 어디에서 만들어지는지 먼저 본다.
2. `db.py`: 주소록 모델과 DB 세션. 주소록은 실행 이력과 다른 테이블에 저장된다.
3. `api.py`: FastAPI 시작·종료, 그래프 실행, PostgreSQL 이력 조회.
4. `templates/index.html`: Jinja2가 보여주는 화면과 API에 요청을 보내는 JavaScript.
5. `__init__.py`: 실행 명령의 시작점. `tests/test_workflow.py`: 분기와 이력을 검증하는 테스트.
6. 환경 설정: `docker-compose.yaml`은 PostgreSQL, `pyproject.toml`은 패키지, `.python-version`은 기본 Python 버전을 지정한다. `uv.lock`은 uv가 자동 관리한다.
