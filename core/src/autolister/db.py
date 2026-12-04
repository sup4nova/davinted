"""Engine, sessions and the SQL migration runner.

db/migrations/*.sql is the single source of truth for the schema, shared with the studio.
The runner applies each file once, in name order, and refuses a file changed after it ran.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import Session, sessionmaker

MIGRATIONS_DIR = Path(__file__).resolve().parents[3] / "db" / "migrations"

_engine: Engine | None = None
_factory: sessionmaker[Session] | None = None


def engine(url: str | None = None) -> Engine:
    global _engine, _factory
    if _engine is None or url:
        if not url:
            from .config import secrets

            url = secrets().database_url
        if not url:
            raise RuntimeError("DATABASE_URL is not set (see .env.example)")
        _engine = create_engine(url, pool_pre_ping=True)
        _factory = sessionmaker(_engine, expire_on_commit=False)
    return _engine


@contextmanager
def session() -> Iterator[Session]:
    """One unit of work: committed on success, rolled back on error."""
    engine()
    assert _factory is not None
    s = _factory()
    try:
        yield s
        s.commit()
    except BaseException:
        s.rollback()
        raise
    finally:
        s.close()


def migrate(eng: Engine | None = None, directory: Path = MIGRATIONS_DIR) -> list[str]:
    """Apply pending migrations. Returns the versions applied."""
    eng = eng or engine()
    applied: list[str] = []
    with eng.begin() as c:
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            " version text PRIMARY KEY, checksum text NOT NULL, applied_at timestamptz NOT NULL DEFAULT now())"
        ))
        c.execute(text("SELECT pg_advisory_xact_lock(424242)"))  # core and studio may start together
        done = dict(c.execute(text("SELECT version, checksum FROM schema_migrations")).all())
        for f in sorted(directory.glob("*.sql")):
            sql = f.read_text(encoding="utf-8")
            digest = hashlib.sha256(sql.encode()).hexdigest()
            if f.stem in done:
                if done[f.stem] != digest:
                    raise RuntimeError(f"migration {f.name} changed after it was applied; add a new file instead")
                continue
            c.exec_driver_sql(sql)
            c.execute(text("INSERT INTO schema_migrations (version, checksum) VALUES (:v, :c)"),
                      {"v": f.stem, "c": digest})
            applied.append(f.stem)
    return applied
