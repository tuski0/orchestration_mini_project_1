# 발송 분기와 FastAPI·PostgreSQL 전체 흐름을 확인하는 테스트 모음이다.
import json
import os
import tempfile
import unittest
import uuid
import wave
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from langchain_core.messages import HumanMessage
from langchain_core.runnables import RunnableLambda
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import sessionmaker

from orchestration_mini_project_1 import api, state
from orchestration_mini_project_1.db import Contact, engine


# 단위 테스트: Gemini와 PostgreSQL 없이 분기 조건만 확인한다.
class RoutingTests(unittest.TestCase):
    def test_score_and_revision_limit(self):
        for score, count, next_node in (
            (3, 0, "refine_draft"),
            (4, 0, "send_email"),
            (3, 2, "send_email"),
        ):
            with self.subTest(score=score, count=count):
                self.assertEqual(state.route_after_critique({
                    "quality_score": score, "iteration_count": count,
                }), next_node)

    def test_missing_recipient_skips_simulation(self):
        self.assertEqual(state.send_email({"recipient_email": None}),
                         {"send_status": "missing_recipient"})


# 통합 테스트는 로컬 PostgreSQL이 준비되어 있을 때만 명시적으로 켠다.
@unittest.skipUnless(os.getenv("RUN_POSTGRES_TESTS") == "1", "PostgreSQL integration is opt-in")
class WorkflowTests(unittest.TestCase):
    def test_post_and_persisted_history(self):
        self.assertIn(engine.url.host, ("127.0.0.1", "localhost"))
        # 사용자 주소록 대신 이 테스트만 쓰는 임시 스키마를 만든다.
        schema = "kant_test_" + uuid.uuid4().hex
        with engine.begin() as conn:
            conn.execute(text(f"CREATE SCHEMA {schema}"))
        isolated = create_engine(engine.url.update_query_dict({"options": f"-csearch_path={schema}"}))
        session_factory = sessionmaker(bind=isolated)
        # 첫 실행은 2점 → 4점, 두 번째는 계속 2점인 상황을 재현한다.
        evaluations = iter((2, 4, 2, 2, 2))

        # 실제 Gemini 대신 입력 종류에 따라 예측 가능한 JSON을 돌려준다.
        def fake_model(value):
            messages = value if isinstance(value, list) else [HumanMessage(content=value)]
            if isinstance(messages[0], HumanMessage) and isinstance(messages[0].content, list):
                self.assertEqual(messages[0].content[1]["mime_type"], "audio/wav")
                result = {
                    "transcript": "금요일까지 견적서를 요청해 줘.",
                    "recipient_name": "김테스트", "mentioned_email": "contact@example.com",
                    "subject": "견적서", "body": "견적서를 보내 주세요.", "deadline": "금요일",
                }
            elif "기존 제목" in messages[0].content:
                result = {"subject": "견적서 요청", "body": "안녕하세요. 금요일까지 견적서를 부탁드립니다."}
            else:
                result = {"quality_score": next(evaluations), "feedback": "마감일을 본문에 적어 주세요."}
            return json.dumps(result, ensure_ascii=False)

        try:
            with tempfile.TemporaryDirectory() as directory:
                audio = Path(directory) / "fixture.wav"
                # API에 넘길 최소 WAV 파일을 만들어 경로 검사를 통과시킨다.
                with wave.open(str(audio), "wb") as wav:
                    wav.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
                    wav.writeframes(bytes(1600))

                with (
                    patch.object(api, "engine", isolated),
                    patch.object(state, "SessionLocal", session_factory),
                    patch.object(state, "model", RunnableLambda(fake_model)),
                ):
                    # 같은 ID로 두 번 실행해 통과와 수정 상한, 중복 등록 방지를 확인한다.
                    with TestClient(api.app) as client:
                        self.assertIn("음성 비즈니스 메일", client.get("/").text)
                        self.assertEqual(client.get("/v1/voice-mail/new/history").status_code, 404)
                        self.assertEqual(client.post("/v1/voice-mail/process", json={
                            "thread_id": "demo", "audio_path": str(audio.with_name("missing.wav")),
                        }).status_code, 422)
                        payload = {"thread_id": "demo", "audio_path": str(audio)}
                        first = client.post("/v1/voice-mail/process", json=payload)
                        self.assertEqual(first.status_code, 200, first.text)
                        self.assertEqual(first.json()["state"]["iteration_count"], 1)
                        self.assertEqual(first.json()["state"]["quality_score"], 4)
                        self.assertEqual(first.json()["state"]["contact_status"], "created")

                        second = client.post("/v1/voice-mail/process", json=payload)
                        self.assertEqual(second.status_code, 200, second.text)
                        latest = second.json()["state"]
                        self.assertEqual(latest["quality_score"], 2)
                        self.assertEqual(latest["iteration_count"], 2)
                        self.assertEqual(latest["contact_status"], "matched_email")
                        self.assertEqual(latest["send_status"], "simulated_sent")
                        self.assertEqual(latest["recipient_email"], "contact@example.com")

                    # FastAPI 수명주기를 새로 시작한 뒤에도 DB에 이력이 남는지 확인한다.
                    with TestClient(api.app) as restarted:
                        response = restarted.get("/v1/voice-mail/demo/history")
                        self.assertEqual(response.status_code, 200)
                        data = response.json()
                        self.assertEqual(data["latest_state"], latest)
                        self.assertGreater(len(data["history"]), 2)
                        self.assertEqual(data["history"][0]["next"], [])

                    # 기존 연락처의 주소 갱신 결과와 행 수를 확인한다.
                    changed = state.sync_contacts({
                        "recipient_name": "김테스트", "mentioned_email": "new@example.com",
                        "update_contact": True,
                    })
                    self.assertEqual(changed["contact_status"], "updated")
                    with session_factory() as db:
                        self.assertEqual(db.scalar(select(func.count()).select_from(Contact)), 1)
                        self.assertEqual(db.scalar(select(Contact.email)), "new@example.com")
        # 테스트가 실패해도 이 테스트에서 만든 스키마만 정리한다.
        finally:
            isolated.dispose()
            with engine.begin() as conn:
                conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))


if __name__ == "__main__":
    unittest.main()
