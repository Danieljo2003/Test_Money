from collections.abc import Iterator

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker


def create_database_engine(database_url: str) -> Engine:
    if not database_url.strip():
        raise ValueError("DATABASE_URL no está configurada")
    normalized_url = database_url.strip()
    if normalized_url.startswith("postgres://"):
        normalized_url = "postgresql+psycopg://" + normalized_url[len("postgres://") :]
    elif normalized_url.startswith("postgresql://"):
        normalized_url = "postgresql+psycopg://" + normalized_url[len("postgresql://") :]
    connect_args = {"check_same_thread": False} if normalized_url.startswith("sqlite:") else {}
    return create_engine(
        normalized_url,
        pool_pre_ping=True,
        connect_args=connect_args,
    )


def session_scope(engine: Engine) -> Iterator[Session]:
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with factory() as session:
        yield session
