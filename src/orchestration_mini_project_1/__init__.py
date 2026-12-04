# pyproject.toml에 등록한 실행 명령이 호출하는 함수다.
def main() -> None:
    import uvicorn

    # 과제용 서버는 외부에 열지 않고 이 컴퓨터의 127.0.0.1에서만 실행한다.
    uvicorn.run("orchestration_mini_project_1.api:app", host="127.0.0.1", port=8000)
