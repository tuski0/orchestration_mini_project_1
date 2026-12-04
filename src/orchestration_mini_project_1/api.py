# 화면을 제공하고, 비동기 실행 및 PostgreSQL 이력 조회를 연결하는 FastAPI 파일이다.
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from pydantic import BaseModel, Field

from .db import Base, engine
from .state import ModelResponseError, audio_file, build_graph

logger = logging.getLogger(__name__)
# Jinja2가 같은 패키지의 templates 폴더에서 HTML 파일을 읽는다.
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


# 서버가 시작될 때 초기화하고, 종료될 때 체크포인터 연결을 닫는다.
@asynccontextmanager
async def lifespan(app: FastAPI):
    # 주소록 테이블 생성은 동기 작업이므로 이벤트 루프 밖에서 실행한다.
    await run_in_threadpool(Base.metadata.create_all, engine)
    # SQLAlchemy URL의 +psycopg 표기는 SQLAlchemy 전용이므로 제거한다.
    dsn = engine.url.set(drivername="postgresql").render_as_string(hide_password=False)
    async with AsyncPostgresSaver.from_conn_string(dsn) as checkpointer:
        # 체크포인트용 테이블을 준비한 뒤 그래프와 저장소를 연결한다.
        await checkpointer.setup()
        app.state.graph = build_graph(checkpointer=checkpointer)
        yield


app = FastAPI(title="음성 비즈니스 메일", lifespan=lifespan)


# TypedDict는 그래프 상태, 이 Pydantic 모델은 HTTP 요청의 입력만 검사한다.
class ProcessRequest(BaseModel):
    audio_path: str = Field(min_length=1, max_length=4096)
    thread_id: str = Field(min_length=1, max_length=128)


# 같은 thread_id를 사용하면 PostgreSQL에서 그 실행의 체크포인트를 찾을 수 있다.
def graph_config(thread_id: str) -> dict:
    return {"configurable": {"thread_id": thread_id}}


# 브라우저에서 음성 경로를 입력하는 Jinja2 폼을 보여준다.
@app.get("/", response_class=HTMLResponse)
async def home(request: Request):
    return templates.TemplateResponse(request=request, name="index.html")


# 음성 경로와 thread_id를 받아 그래프를 실행하고 최종 상태를 돌려준다.
@app.post("/v1/voice-mail/process")
async def process_voice_mail(payload: ProcessRequest, request: Request):
    try:
        path, _ = await run_in_threadpool(audio_file, payload.audio_path)
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="유효한 로컬 음성 파일 경로를 입력해 주세요.") from exc

    # 같은 thread_id를 다시 써도 이전 초안이나 발송 상태가 새 실행에 섞이지 않게 한다.
    initial_state = {
        "audio_path": str(path), "iteration_count": 0,
        "transcript": "", "recipient_name": None, "mentioned_email": None,
        "update_contact": False, "recipient_email": None, "contact_status": "pending",
        "subject": "", "body": "", "deadline": None,
        "quality_score": 0, "feedback": "", "send_status": "pending",
    }
    try:
        # ainvoke()가 전체 그래프를 비동기로 실행한다.
        result = await request.app.state.graph.ainvoke(initial_state, graph_config(payload.thread_id))
    except ModelResponseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except Exception as exc:
        logger.error("Voice mail processing failed: %s", type(exc).__name__)
        raise HTTPException(status_code=502, detail="음성 메일 처리에 실패했습니다.") from exc
    return {"thread_id": payload.thread_id, "state": result}


# 새로 Gemini를 호출하지 않고, 저장된 PostgreSQL 체크포인트를 읽는다.
@app.get("/v1/voice-mail/{thread_id}/history")
async def voice_mail_history(thread_id: str, request: Request):
    graph = request.app.state.graph
    # 스냅샷마다 그 시점의 상태와 다음에 실행될 노드가 들어 있다.
    history = [
        {
            "checkpoint_id": snapshot.config["configurable"].get("checkpoint_id"),
            "created_at": snapshot.created_at,
            "next": list(snapshot.next),
            "state": snapshot.values,
        }
        async for snapshot in graph.aget_state_history(graph_config(thread_id))
    ]
    if not history:
        raise HTTPException(status_code=404, detail="해당 thread_id의 실행 이력이 없습니다.")
    # 저장소는 최신 스냅샷부터 반환하므로 첫 항목이 최신 상태다.
    return {"thread_id": thread_id, "latest_state": history[0]["state"], "history": history}
