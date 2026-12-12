"""Offline tests for explicit, ID-only Telegram profile links."""

import sqlite3
from contextlib import closing

import pytest

from guard.access import Access, Binding, Member

ADMIN, OWNER, PROFILE, OTHER = 1, 2, 3, 4


def approve(access, uid):
    assert access.request(uid)
    assert access.decide(ADMIN, uid, 1, "approved")


@pytest.fixture
def access(tmp_path):
    with closing(Access(tmp_path / "access.sqlite", ADMIN)) as store:
        for uid in (OWNER, PROFILE, OTHER):
            approve(store, uid)
        yield store


def test_existing_members_survive_upgrade_and_links_survive_restart(tmp_path):
    path = tmp_path / "access.sqlite"
    with closing(sqlite3.connect(path, isolation_level=None)) as old:
        old.execute(
            """CREATE TABLE members (
                user_id INTEGER PRIMARY KEY, state TEXT NOT NULL, revision INTEGER DEFAULT 1
            )"""
        )
        old.execute("INSERT INTO members VALUES (?, 'approved', 7)", (OWNER,))

    with closing(Access(path, ADMIN)) as store:
        assert store.page("approved", 0, 10) == [Member(OWNER, "approved", 7)]
        assert store.bindings(OWNER) == []
        links = [store.bind(OWNER, OWNER), store.bind(OWNER, ADMIN)]
        assert all(links)
        assert [row[1] for row in store.db.execute("PRAGMA table_info(bindings)")] == [
            "id",
            "owner_id",
            "profile_id",
        ]

    with closing(Access(path, ADMIN)) as reopened:
        assert reopened.bindings(OWNER) == links
        assert reopened.binding(OWNER) == links[0]
        assert reopened.binding(ADMIN) == links[1]
        assert reopened.bindings(ADMIN) == []
        assert not reopened.decide(OWNER, OTHER, 1, "approved")


def test_requires_separate_approval_for_both_ids(access):
    pending, denied, unknown = 8, 9, 10
    assert access.request(pending)
    assert access.request(denied)
    assert access.decide(ADMIN, denied, 1, "denied")
    for uid in (pending, denied, unknown, 0, -1, 2**63):
        assert access.bind(uid, ADMIN) is None
        assert access.bind(ADMIN, uid) is None
    assert access.state(unknown) is None
    assert access.state(pending) == "pending"
    assert access.state(denied) == "denied"
    assert access.bind(ADMIN, ADMIN)


def test_bootstrap_mode_cannot_bind_existing_members(access, tmp_path):
    with closing(Access(tmp_path / "access.sqlite", 0)) as disabled:
        assert disabled.bind(OWNER, PROFILE) is None
    assert access.bindings(OWNER) == []


@pytest.mark.parametrize("actor", [OWNER, PROFILE])
def test_exclusive_link_unlink_by_either_party_and_stale_button(access, actor):
    link = access.bind(OWNER, PROFILE)
    assert link == Binding(link.id, OWNER, PROFILE)
    assert access.bind(OWNER, PROFILE) is None
    assert access.bind(OTHER, PROFILE) is None
    for stranger in (ADMIN, OTHER):
        assert access.unbind(stranger, link.id) is None
    assert access.binding(PROFILE) == link
    assert access.unbind(actor, link.id) == link
    assert access.binding(PROFILE) is None
    new = access.bind(OWNER, PROFILE)
    assert new.id > link.id
    assert access.unbind(actor, link.id) is None
    assert access.bindings(OWNER) == [new]


def test_owner_limit_order_and_released_slot(access):
    profiles = list(range(150, 110, -1))
    for uid in profiles:
        approve(access, uid)
        assert access.bind(OWNER, uid)
    assert access.bind(OWNER, PROFILE) is None
    assert access.bind(ADMIN, OTHER)
    links = access.bindings(OWNER)
    assert [link.profile_id for link in links] == profiles
    assert access.unbind(OWNER, links[0].id) == links[0]
    last = access.bind(OWNER, PROFILE)
    assert last and access.bindings(OWNER) == [*links[1:], last]


def test_only_valid_denial_removes_links_in_both_roles(access):
    incoming = access.bind(OWNER, PROFILE)
    outgoing = access.bind(PROFILE, OTHER)
    unrelated = access.bind(ADMIN, ADMIN)
    assert not access.decide(ADMIN, PROFILE, 1, "denied")
    assert not access.decide(OTHER, PROFILE, 2, "denied")
    assert access.binding(PROFILE) == incoming
    assert access.binding(OTHER) == outgoing
    assert access.decide(ADMIN, PROFILE, 2, "denied")
    assert access.binding(PROFILE) is None
    assert access.bindings(PROFILE) == []
    assert access.binding(ADMIN) == unrelated
    assert access.decide(ADMIN, PROFILE, 3, "approved")
    assert access.binding(PROFILE) is None
    assert access.bindings(PROFILE) == []


def test_revocation_and_cleanup_are_atomic(access):
    link = access.bind(OWNER, PROFILE)
    access.db.execute(
        """CREATE TRIGGER fail_cleanup BEFORE DELETE ON bindings
           BEGIN SELECT RAISE(ABORT, 'test failure'); END"""
    )
    with pytest.raises(sqlite3.IntegrityError):
        access.decide(ADMIN, OWNER, 2, "denied")
    assert access.state(OWNER) == "approved"
    assert access.binding(PROFILE) == link
