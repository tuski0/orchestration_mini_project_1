# 상태 정의와 음성 → 주소록 → 검수 → 보완 → 모의 발송 그래프를 묶는 파일이다.
import base64
import json
from pathlib import Path
from typing import Literal, NotRequired, TypedDict

from dotenv import load_dotenv
from langchain.chat_models import init_chat_model
from langchain_core.messages import HumanMessage
from langchain_core.output_parsers import StrOutputParser
from langgraph.graph import END, START, StateGraph
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from .db import Contact, SessionLocal

# .env의 Gemini API 키를 환경 변수로 읽는다. 키 자체를 코드에 적지 않는다.
load_dotenv()
# 사용할 모델을 설정한다. 실제 요청은 각 노드가 model_json()을 부를 때 보낸다.
model = init_chat_model(
    model_provider="google_genai",
    model="gemini-3.6-flash",
    timeout=45,
    max_retries=1,
)

# 파일 확장자를 Gemini에 넘길 MIME 유형으로 바꾼다. 입력 크기도 제한한다.
AUDIO_TYPES = {".wav": "audio/wav", ".mp3": "audio/mpeg", ".m4a": "audio/mp4"}
MAX_AUDIO_BYTES = 10 * 1024 * 1024


# LangGraph는 여기에 선언된 키만 공유 상태에 보관한다. NotRequired 값은 뒤의 노드가 채운다.
class VoiceMailState(TypedDict):
    # 그래프를 시작할 때 받는 두 값: 음성 위치와 수정 횟수(처음에는 0).
    audio_path: str
    iteration_count: int
    # 음성 분석의 결과. mentioned_email은 음성에서 직접 언급된 주소다.
    transcript: NotRequired[str]
    recipient_name: NotRequired[str | None]
    mentioned_email: NotRequired[str | None]
    update_contact: NotRequired[bool]
    # 주소록에서 확인한 최종 주소와 조회·등록 결과.
    recipient_email: NotRequired[str | None]
    contact_status: NotRequired[str]
    # 초안 제목과 본문은 초안 보완 노드에서 새 값으로 덮어쓸 수 있다.
    subject: NotRequired[str]
    body: NotRequired[str]
    deadline: NotRequired[str | None]
    # 평가 결과와 마지막 모의 발송 상태.
    quality_score: NotRequired[int]
    feedback: NotRequired[str]
    send_status: NotRequired[str]


# 모델 응답의 형식이 틀렸을 때 API에서 구분할 수 있도록 만든 오류다.
class ModelResponseError(ValueError):
    pass


# 파일을 읽기 전 이름, 존재 여부, 크기를 검사한다. 반환값은 절대 경로와 MIME 유형이다.
def audio_file(value: str) -> tuple[Path, str]:
    path = Path(value).expanduser()
    mime_type = AUDIO_TYPES.get(path.suffix.lower())
    if not mime_type:
        raise ValueError("WAV, MP3, M4A 파일을 지정해 주세요.")
    if not path.is_file():
        raise ValueError("지정한 음성 파일을 찾을 수 없습니다.")
    if not 0 < path.stat().st_size <= MAX_AUDIO_BYTES:
        raise ValueError("음성 파일 크기는 0보다 크고 10 MiB 이하여야 합니다.")
    return path.resolve(), mime_type


def model_json(value) -> dict:
    # JSON 글자만 꺼낸 뒤, 모델이 붙인 Markdown 코드 울타리는 제거한다.
    response = (model | StrOutputParser()).invoke(value).strip()
    if response.startswith("```") and response.endswith("```"):
        response = response.partition("\n")[2][:-3].strip()
    try:
        parsed = json.loads(response)
    except json.JSONDecodeError as exc:
        raise ModelResponseError("Gemini가 올바른 JSON 객체를 반환하지 않았습니다.") from exc
    if not isinstance(parsed, dict):
        raise ModelResponseError("Gemini 응답이 JSON 객체가 아닙니다.")
    return parsed


# 반드시 필요한 텍스트가 비어 있으면 잘못된 응답으로 처리한다.
def required_text(result: dict, key: str) -> str:
    value = result.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ModelResponseError(f"Gemini 응답에 {key} 값이 없습니다.")
    return value.strip()


# 음성에 없던 이름·이메일·마감일은 억지로 채우지 않고 None으로 둔다.
def optional_text(result: dict, key: str) -> str | None:
    value = result.get(key)
    return (value.strip() or None) if isinstance(value, str) else None


# 노드 1: 파일 경로를 읽어 전사문과 초안만 상태에 돌려준다.
def process_audio(state: VoiceMailState):
    path, mime_type = audio_file(state["audio_path"])
    # 파일 내용을 Base64로 바꿔 지시문과 함께 Gemini에 전달한다.
    audio_base64 = base64.b64encode(path.read_bytes()).decode("ascii")
    message = HumanMessage(content=[
        {
            "type": "text",
            "text": (
                "첨부 음성에서 전사 원문과 비즈니스 메일 초안을 추출해. 코드 블록 없이 "
                "다음 키를 가진 JSON 객체만 반환해.\n"
                '{"transcript":"전사 원문","recipient_name":null,"mentioned_email":null,'
                '"subject":"메일 제목","body":"메일 본문","deadline":null,"update_contact":false}\n'
                "수신자 이름, 이메일, 마감일은 말하지 않았으면 null로 둬. "
                "이메일이나 날짜를 추측하지 마. 주소록의 이메일을 바꿔 달라고 명시적으로 "
                "요청한 경우에만 update_contact를 true로 둬."
            ),
        },
        {"type": "audio", "base64": audio_base64, "mime_type": mime_type},
    ])
    # 모델이 만든 결과를 딕셔너리로 받아, 이번 노드가 담당한 값만 반환한다.
    result = model_json([message])
    return {
        "transcript": required_text(result, "transcript"),
        "recipient_name": optional_text(result, "recipient_name"),
        "mentioned_email": optional_text(result, "mentioned_email"),
        "subject": required_text(result, "subject"),
        "body": required_text(result, "body"),
        "deadline": optional_text(result, "deadline"),
        "update_contact": result.get("update_contact") is True,
    }


# 노드 2: 이름과 음성에서 나온 메일 주소를 받아 주소록을 정리한다.
def sync_contacts(state: VoiceMailState):
    name, email = state.get("recipient_name"), state.get("mentioned_email")
    with SessionLocal() as db:
        matches = db.scalars(select(Contact).where(Contact.name == name)).all() if name else []

        # 이메일을 알고 있다면 동명이인도 이메일로 구분할 수 있다.
        if email:
            existing = db.scalar(select(Contact).where(Contact.email == email))
            if existing is not None:
                # 이미 다른 연락처가 이 주소를 쓰면 기존 행은 덮어쓰지 않는다.
                if state.get("update_contact") and len(matches) == 1 and matches[0].id != existing.id:
                    return {"recipient_email": None, "contact_status": "email_conflict"}
                return {"recipient_email": existing.email, "contact_status": "matched_email"}
            if not name:
                return {"recipient_email": None, "contact_status": "missing_name"}

            # 주소 변경을 명시했고 대상이 한 명일 때만 기존 주소를 바꾼다.
            if state.get("update_contact"):
                if len(matches) != 1:
                    return {"recipient_email": None, "contact_status": "update_target_unclear"}
                matches[0].email = email
                status = "updated"
            else:
                # 새 연락처는 add()로 추가하고 commit()에서 DB에 반영한다.
                db.add(Contact(name=name, email=email))
                status = "created"
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
                # 동시에 같은 주소가 등록된 경우 중복 데이터를 만들지 않는다.
                existing = db.scalar(select(Contact).where(Contact.email == email))
                if existing is not None and existing.name == name and status == "created":
                    return {"recipient_email": existing.email, "contact_status": "matched_email"}
                return {"recipient_email": None, "contact_status": "email_conflict"}
            return {"recipient_email": email, "contact_status": status}

        # 이메일이 언급되지 않으면 이름으로 찾는다. 동명이인 중 한 명을 임의로 고르지 않는다.
        if len(matches) == 1:
            return {"recipient_email": matches[0].email, "contact_status": "matched_name"}
        return {
            "recipient_email": None,
            "contact_status": "ambiguous_name" if len(matches) > 1 else "not_found",
        }


# 노드 3: 제목·본문·마감일을 보고 점수와 피드백만 반환한다.
def critique_draft(state: VoiceMailState):
    prompt = (
        "아래 메일을 공손한 어조와 요청의 명확성, 간결성, 마감 일정 기준으로 1~5점으로 평가해.\n"
        "마감일이 원문에 없으면 없는 날짜를 새로 만들라고 요구하지 마.\n"
        "코드 블록이나 설명 없이 JSON 객체 하나만 반환해.\n"
        '{"quality_score": 3, "feedback": "요청을 명확히 적어 주세요."}\n'
        f"원문에서 확인된 마감일: {state.get('deadline')}\n"
        f"제목: {state['subject']}\n본문: {state['body']}"
    )
    result = model_json(prompt)
    score = result.get("quality_score")
    # 조건부 분기 전에 점수가 약속한 범위의 정수인지 확인한다.
    if type(score) is not int or not 1 <= score <= 5:
        raise ModelResponseError("quality_score는 1에서 5 사이의 정수여야 합니다.")
    return {"quality_score": score, "feedback": required_text(result, "feedback")}


# 노드 4: 피드백과 전사문을 참고해 제목과 본문을 고치고 횟수를 1 올린다.
def refine_draft(state: VoiceMailState):
    prompt = (
        "아래 초안을 피드백에 맞게 수정해. 전사문이나 초안에 없는 사실은 지어내지 마.\n"
        "코드 블록이나 설명 없이 JSON 객체 하나만 반환해.\n"
        '{"subject":"수정한 제목","body":"수정한 본문"}\n'
        f"전사문: {state.get('transcript', '')}\n"
        f"마감일: {state.get('deadline')}\n"
        f"기존 제목: {state['subject']}\n기존 본문: {state['body']}\n"
        f"피드백: {state['feedback']}"
    )
    result = model_json(prompt)
    return {
        "subject": required_text(result, "subject"),
        "body": required_text(result, "body"),
        "iteration_count": state["iteration_count"] + 1,
    }


# 노드 5: SMTP나 이메일 API를 쓰지 않는다. 콘솔 출력으로만 발송을 흉내 낸다.
def send_email(state: VoiceMailState):
    email = state.get("recipient_email")
    if not email:
        print("수신자가 확인되지 않아 모의 발송을 건너뜁니다.")
        return {"send_status": "missing_recipient"}
    print(f"[모의 발송] 받는 사람: {email}\n제목: {state['subject']}\n본문: {state['body']}")
    return {"send_status": "simulated_sent"}


# 이 함수는 DB나 Gemini를 호출하지 않고 점수와 횟수만으로 다음 노드를 고른다.
def route_after_critique(state: VoiceMailState) -> Literal["send_email", "refine_draft"]:
    if state["quality_score"] >= 4 or state["iteration_count"] >= 2:
        return "send_email"
    return "refine_draft"


# API는 체크포인터가 있는 그래프, 로컬 확인용 코드는 없는 그래프를 만든다.
def build_graph(checkpointer=None):
    builder = StateGraph(VoiceMailState)
    builder.add_node("process_audio", process_audio)
    builder.add_node("sync_contacts", sync_contacts)
    builder.add_node("critique_draft", critique_draft)
    builder.add_node("refine_draft", refine_draft)
    builder.add_node("send_email", send_email)
    # 처음 세 노드는 고정 순서대로 진행한다.
    builder.add_edge(START, "process_audio")
    builder.add_edge("process_audio", "sync_contacts")
    builder.add_edge("sync_contacts", "critique_draft")
    # 평가 뒤에는 조건부 분기, 수정 뒤에는 항상 다시 평가하도록 연결한다.
    builder.add_conditional_edges("critique_draft", route_after_critique)
    builder.add_edge("refine_draft", "critique_draft")
    builder.add_edge("send_email", END)
    return builder.compile(checkpointer=checkpointer)


# CLI에서 체크포인트 없이 노드 연결을 확인할 때 사용한다.
graph = build_graph()
# 기존에 state.app 이름으로 가져오던 코드도 계속 동작하도록 둔 별칭이다.
app = graph
