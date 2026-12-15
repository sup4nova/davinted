from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select

from autolister.models import IntakeBatch, Item, LikeMessage
from autolister.vinted.api import UncertainOutcome
from autolister.workers.engage import preview_like_messages, send_like_messages

TZ = ZoneInfo("Europe/Paris")
NOON = datetime(2026, 6, 3, 12, 0, tzinfo=TZ)


class FakeApi:
    def __init__(self, likers, raises=None):
        self.likers, self.sent, self.raises = likers, [], raises

    def item_likers(self):
        return self.likers

    def message_liker(self, vinted_id, user_id, text):
        if self.raises:
            raise self.raises
        self.sent.append((vinted_id, user_id, text))


def published(db, vid=900, state="PUBLISHED"):
    with db() as s:
        b = IntakeBatch(source_path="x", mode="folder", signature="s")
        s.add(b)
        s.flush()
        s.add(Item(label="jean", batch_id=b.id, state=state, title="Jean droit", vinted_item_id=vid))


def like(item=900, user=1, hours_ago=1, login="Zoe"):
    return {"item_id": item, "user_id": user, "login": login, "at": (NOON - timedelta(hours=hours_ago)).isoformat()}


def test_messages_a_new_liker_once(db, cfg):
    published(db)
    api = FakeApi([like()])
    assert send_like_messages(api, cfg, session=db, now=NOON)["sent"] == 1
    assert api.sent == [(900, 1, "Bonjour Zoe, merci pour ton like ! N'hésite pas si tu as une question sur « Jean droit ».")]
    assert send_like_messages(api, cfg, session=db, now=NOON + timedelta(minutes=10))["sent"] == 0   # same person: never again
    assert len(api.sent) == 1


def test_one_message_per_run_and_daily_limit(db, cfg):
    cfg.engage.max_per_day = 2
    published(db)
    api = FakeApi([like(user=1), like(user=2), like(user=3)])
    assert [send_like_messages(api, cfg, session=db, now=NOON + timedelta(minutes=5 * i))["sent"] for i in range(4)] == [1, 1, 0, 0]
    assert [m[1] for m in api.sent] == [1, 2]


def test_skips_drafts_old_likes_and_quiet_hours(db, cfg):
    published(db, state="DRAFTED")
    assert send_like_messages(FakeApi([like()]), cfg, session=db, now=NOON)["why"] == "no published listing"
    with db() as s:
        s.execute(Item.__table__.update().values(state="PUBLISHED"))
    assert send_like_messages(FakeApi([like(hours_ago=24 * 10)]), cfg, session=db, now=NOON)["sent"] == 0
    assert send_like_messages(FakeApi([like()]), cfg, session=db, now=NOON.replace(hour=23))["why"] == "outside active hours"
    assert send_like_messages(FakeApi([like(item=123)]), cfg, session=db, now=NOON)["sent"] == 0   # not one of ours


def test_unclear_outcome_is_recorded_and_never_retried(db, cfg):
    published(db)
    api = FakeApi([like()], raises=UncertainOutcome("timeout"))
    assert send_like_messages(api, cfg, session=db, now=NOON)["status"] == "uncertain"
    api.raises = None
    assert send_like_messages(api, cfg, session=db, now=NOON + timedelta(minutes=10))["sent"] == 0
    with db() as s:
        assert s.scalars(select(LikeMessage.status)).all() == ["uncertain"]


def test_preview_lists_what_would_be_sent_without_sending_or_writing(db, cfg):
    cfg.engage.enabled = False
    published(db)
    published(db, vid=901, state="DRAFTED")
    api = FakeApi([like(user=1), like(user=1), like(user=2, hours_ago=24 * 10), like(item=901, user=3)])
    out = preview_like_messages(api, cfg, session=db, now=NOON)
    assert out["count"] == 1 and out["enabled"] is False
    assert out["messages"][0]["text"].startswith("Bonjour Zoe") and out["messages"][0]["vinted_item_id"] == 900
    assert api.sent == []
    with db() as s:
        assert s.scalars(select(LikeMessage)).all() == []
