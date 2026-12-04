# 이 파일은 PostgreSQL 주소록 연결과 contacts 테이블을 정의한다.
import os
from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

# .env에서 DB 접속 주소를 읽는다. 접속 주소에 들어 있는 비밀번호는 코드에 쓰지 않는다.
load_dotenv()

# 엔진은 연결 설정을 가지고, SessionLocal()은 조회·등록에 쓸 세션을 연다.
engine = create_engine(os.environ["DATABASE_URL"])
SessionLocal = sessionmaker(bind=engine)

# SQLAlchemy가 테이블 모델의 정의를 한곳에서 관리할 수 있게 하는 공통 부모다.
class Base(DeclarativeBase):
    pass

# 파이썬의 Contact 객체 하나가 contacts 테이블의 행 하나에 대응한다.
class Contact(Base):
    __tablename__ = "contacts"

    # id로 행을 구분한다. 이름은 동명이인을 허용하고 이메일은 중복을 막는다.
    id:Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]
    email: Mapped[str] = mapped_column(unique=True)