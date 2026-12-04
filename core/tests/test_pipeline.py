import itertools

import pytest

from autolister.models import Event, Item
from autolister.pipeline import (
    ALLOWED,
    TERMINAL,
    Remote,
    RemoteCheck,
    State,
    TransitionError,
    can_transition,
    needs_review,
    recover_target,
    resume,
    transition,
)

S = State


def test_happy_path_is_allowed():
    path = [S.DETECTED, S.GROUPED, S.ENRICHING, S.DESCRIBING, S.READY, S.APPROVED, S.PUBLISHING, S.DRAFTED]
    for a, b in itertools.pairwise(path):
        assert can_transition(a, b), (a, b)
    assert can_transition(S.DESCRIBING, S.NEEDS_REVIEW)
    assert can_transition(S.PUBLISHING, S.PUBLISHED)


@pytest.mark.parametrize("src,dst", [
    (S.DETECTED, S.APPROVED),       # nothing skips preparation and review
    (S.READY, S.PUBLISHING),        # nothing is published without approval
    (S.NEEDS_REVIEW, S.PUBLISHING),
    (S.PUBLISHED, S.APPROVED),      # published is final
    (S.FAILED, S.PUBLISHING),       # a failure goes back through APPROVED (one retry, by a human)
])
def test_forbidden_shortcuts(src, dst):
    assert not can_transition(src, dst)


def test_every_state_has_rules():
    assert set(ALLOWED) == set(State)


def test_pause_and_resume(fake_session):
    it = Item(id=1, state="READY")
    transition(fake_session, it, S.PAUSED)
    assert it.state == "PAUSED" and it.prev_state == "READY"
    resume(fake_session, it)
    assert it.state == "READY" and it.prev_state is None
    assert all(isinstance(e, Event) for e in fake_session.added) and len(fake_session.added) == 2


def test_terminal_items_cannot_be_paused():
    for t in TERMINAL:
        assert not can_transition(t, S.PAUSED)


def test_failed_needs_reason_and_reason_is_cleared(fake_session):
    it = Item(id=1, state="PUBLISHING")
    with pytest.raises(TransitionError):
        transition(fake_session, it, S.FAILED)
    transition(fake_session, it, S.FAILED, reason="Vinted: titre trop long")
    assert it.fail_reason == "Vinted: titre trop long"
    transition(fake_session, it, S.APPROVED)
    assert it.fail_reason is None


def test_refused_transition_changes_nothing(fake_session):
    it = Item(id=1, state="READY")
    with pytest.raises(TransitionError):
        transition(fake_session, it, S.PUBLISHED)
    assert it.state == "READY" and fake_session.added == []


def test_needs_review_merges_reasons(fake_session):
    it = Item(id=1, state="DESCRIBING", review_reasons=["taille inconnue"], questions=[])
    needs_review(fake_session, it, ["taille inconnue", "marque à confirmer"], ["Quelle taille ?"])
    assert it.review_reasons == ["taille inconnue", "marque à confirmer"]
    assert it.questions == ["Quelle taille ?"] and it.state == "NEEDS_REVIEW"


@pytest.mark.parametrize("state", [S.ENRICHING, S.DESCRIBING])
def test_recover_preparation_restarts_from_grouped(state):
    assert recover_target(state)[0] is S.GROUPED


def test_recover_publishing_only_retries_when_vinted_confirms_absence():
    assert recover_target(S.PUBLISHING, RemoteCheck(Remote.ABSENT))[0] is S.APPROVED
    assert recover_target(S.PUBLISHING, RemoteCheck(Remote.FOUND, 9, is_draft=True))[0] is S.DRAFTED
    assert recover_target(S.PUBLISHING, RemoteCheck(Remote.FOUND, 9))[0] is S.PUBLISHED
    assert recover_target(S.PUBLISHING, RemoteCheck(Remote.UNKNOWN))[0] is S.PAUSED
    assert recover_target(S.PUBLISHING, None)[0] is S.PAUSED


def test_recover_targets_are_legal_transitions():
    cases = [(S.ENRICHING, None), (S.DESCRIBING, None)] + [
        (S.PUBLISHING, RemoteCheck(r, 1, d)) for r in Remote for d in (False, True)]
    for state, check in cases:
        assert can_transition(state, recover_target(state, check)[0])


def test_recover_refuses_non_transient():
    with pytest.raises(ValueError):
        recover_target(S.READY)
