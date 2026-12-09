from __future__ import annotations

import os
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import pytest
from PIL import Image

from autolister.config import Settings

GPS_IFD = 0x8825
EXIF_IFD = 0x8769


def make_photo(path: Path, *, size=(2400, 1800), color=(200, 30, 30), taken_at: datetime | None = None,
               gps: bool = True, orientation: int | None = None, mark: int = 0) -> Path:
    """A JPEG with the kind of EXIF a phone writes (GPS, model, capture time)."""
    im = Image.new("RGB", size, color)
    # a corner pixel block makes every photo's bytes unique
    for x in range(mark % 50):
        im.putpixel((x, 0), (mark % 255, 0, 0))
    exif = Image.Exif()
    exif[0x0110] = "TestPhone 12"  # Model
    if orientation:
        exif[0x0112] = orientation
    if taken_at:
        exif.get_ifd(EXIF_IFD)[36867] = taken_at.strftime("%Y:%m:%d %H:%M:%S")
    if gps:
        exif.get_ifd(GPS_IFD).update({1: "N", 2: (48.0, 51.0, 24.0), 3: "E", 4: (2.0, 21.0, 3.0)})
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path, "JPEG", quality=85, exif=exif.tobytes())
    return path


class FakeSession:
    """Collects add() calls; enough for pipeline functions that only log events."""

    def __init__(self) -> None:
        self.added: list = []

    def add(self, obj) -> None:
        self.added.append(obj)


@pytest.fixture
def fake_session() -> FakeSession:
    return FakeSession()


@pytest.fixture
def cfg(tmp_path: Path) -> Settings:
    s = Settings()
    s.paths.inbox = tmp_path / "inbox"
    s.paths.done = tmp_path / "done"
    s.paths.data = tmp_path / "data"
    s.intake.stable_seconds = 0
    return s


# --- database (integration tests) --------------------------------------------------------

ADMIN_URL = os.environ.get("TEST_DATABASE_URL", "postgresql+psycopg://autolister:devpass@127.0.0.1:5433/autolister")


def _db_available() -> bool:
    from sqlalchemy import create_engine, text

    try:
        with create_engine(ADMIN_URL).connect() as c:
            c.execute(text("SELECT 1"))
        return True
    except Exception:  # noqa: BLE001
        return False


@pytest.fixture(scope="session")
def db_engine():
    """A throw-away database with every migration applied."""
    if not _db_available():
        pytest.skip("PostgreSQL not reachable (docker compose -f deploy/compose.dev.yml up -d)")
    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url

    from autolister.db import migrate

    name = f"autolister_test_{uuid.uuid4().hex[:8]}"
    admin = create_engine(ADMIN_URL, isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text(f'CREATE DATABASE "{name}"'))
    eng = create_engine(make_url(ADMIN_URL).set(database=name))
    migrate(eng)
    yield eng
    eng.dispose()
    with admin.connect() as c:
        c.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))


@pytest.fixture
def db(db_engine):
    """Session factory on a clean database (every table emptied before the test)."""
    from sqlalchemy import text
    from sqlalchemy.orm import sessionmaker

    with db_engine.begin() as c:
        c.execute(text("TRUNCATE like_messages, jobs, schedule_state, purchases, price_watches, sourcing_seen, seller_lists, monitors, booster_actions, expenses, item_snapshots, publish_attempts, market_price_history, market_listings, market_queries, keywords, experiments, decision_trace, llm_usage, events, photos, items, intake_batches RESTART IDENTITY"))
    factory = sessionmaker(db_engine, expire_on_commit=False)

    @contextmanager
    def session():
        s = factory()
        try:
            yield s
            s.commit()
        except BaseException:
            s.rollback()
            raise
        finally:
            s.close()

    return session
