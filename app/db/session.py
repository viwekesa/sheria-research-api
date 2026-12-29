from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker


def make_engine(url: str) -> Engine:
    return create_engine(url, pool_pre_ping=True)


def make_session_factory(engine: Engine) -> "sessionmaker[Session]":
    # Services commit explicitly; expire_on_commit=False keeps rows readable afterwards.
    return sessionmaker(engine, expire_on_commit=False)
