"""Fase de persistencia: valida DATABASE_URL sin imprimir credenciales."""

import sys
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import text

from app.core.config import Settings
from app.database.session import create_database_engine


def main() -> int:
    try:
        database_url = Settings().database_url.strip()
        if not database_url:
            print("DATABASE_URL no está configurada en backend/.env")
            return 2

        parsed = urlparse(database_url)
        if parsed.scheme not in {"postgres", "postgresql", "postgresql+psycopg"}:
            print("DATABASE_URL debe ser una conexión PostgreSQL/Neon")
            return 2

        engine = create_database_engine(database_url)
        try:
            with engine.connect() as connection:
                one = connection.execute(text("SELECT 1")).scalar_one()
            if one != 1:
                print("Neon respondió con un resultado inesperado")
                return 1
        finally:
            engine.dispose()

        print("Conexión: OK")
        print("Proveedor: PostgreSQL/Neon")
        print("Credenciales: no mostradas")
        print("Siguiente paso: ejecutar Alembic con upgrade head")
        return 0
    except Exception as exc:
        print(f"Conexión bloqueada: {type(exc).__name__}: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
