"""The sessions service on Postgres: lifecycle, access, idempotency, recovery and packages."""

import json
from collections.abc import AsyncGenerator, Sequence
from contextlib import aclosing
from datetime import datetime
from pathlib import Path
from typing import Literal, get_args
from uuid import NAMESPACE_URL, UUID, uuid5

import pytest
from pydantic import JsonValue, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from review_sessions.modules.sessions.adapters.commands import Alternative
from review_sessions.modules.sessions.adapters.db import SqlSessions
from review_sessions.modules.sessions.application import service as service_module
from review_sessions.modules.sessions.application.decisions import manifest, sign
from review_sessions.modules.sessions.application.feedback import record
from review_sessions.modules.sessions.application.reviews import ReviewService
from review_sessions.modules.sessions.application.service import (
    Package,
    Service,
    apply_command,
    mark,
)
from review_sessions.modules.sessions.domain import backlog as backlog_module
from review_sessions.modules.sessions.domain.errors import DeniedError, InvalidError, UnknownError
from review_sessions.modules.sessions.domain.feedback import (
    Feedback,
    FeedbackInput,
    Response,
    SignInput,
)
from review_sessions.modules.sessions.domain.models import (
    Actor,
    Command,
    ConflictError,
    Content,
    CreateCollisionError,
    Data,
    IdCollisionError,
    NotesChangedError,
    RetryKeyReusedError,
    Session,
    StaleVersionError,
    Summary,
    unique_id,
)
from review_sessions.modules.sessions.ports.inbound import Target
from tests.conftest import NOW, FixedClock
from tests.modules.sessions.fakes import MemorySessions
from tests.modules.sessions.museum import (
    AGENT,
    EDITOR,
    OUTSIDER,
    OWNER,
    READER,
    REVIEWER,
    TickingClock,
    epic_items,
    museum,
    question,
)

pytestmark = [pytest.mark.anyio, pytest.mark.integration]
GOLDEN = Path(__file__).parent / "fixtures" / "museum_package.json"
SCHEMA = Path(__file__).parent / "fixtures" / "package.schema.json"


@pytest.fixture
def service(db_sessions: async_sessionmaker[AsyncSession]) -> Service:
    return Service(repo=SqlSessions(db_sessions), clock=TickingClock())


class Driver:
    """Runs commands with a fresh retry key each, at the session's latest version."""

    def __init__(self, service: Service, sid: str) -> None:
        self.service = service
        self.sid = sid
        self.keys = 0

    async def do(self, actor: Actor, action: str, data: Data | None = None) -> Session:
        current = await self.service.repo.read(self.sid)
        assert current
        self.keys += 1
        target = Target(sid=self.sid, version=current.version, retry_key=f"k{self.keys}")
        return await self.service.mutate(actor, target, Command(action=action, data=data or {}))


async def team(service: Service, key: str = "create-1") -> Driver:
    session = await service.create(OWNER, question(), key)
    driver = Driver(service, session.id)
    for actor, role in [(EDITOR, "editor"), (REVIEWER, "reviewer"), (READER, "reader")]:
        await driver.do(OWNER, "member", {"id": actor.id, "role": role})
    return driver


async def test_a_one_question_session_survives_its_whole_lifecycle_and_a_restart(
    service: Service, db_sessions: async_sessionmaker[AsyncSession]
) -> None:
    driver = await team(service)
    first = await driver.do(EDITOR, "publish")
    assert (first.state, [r.number for r in first.revisions]) == ("published", [1])
    revised = await driver.do(EDITOR, "revise")
    assert revised.state == "draft"
    edited = question()
    edited.references[0].version = "v4"
    edited.references[0].excerpt = "Three guides are free on Sundays."
    await driver.do(EDITOR, "replace", edited.model_dump(mode="json"))
    await driver.do(EDITOR, "publish")
    archived = await driver.do(OWNER, "archive")

    restarted = Service(repo=SqlSessions(db_sessions), clock=TickingClock())
    stored = await restarted.get(READER, driver.sid)
    assert stored == archived
    assert [r.content.references[0].version for r in stored.revisions] == ["v3", "v4"]
    assert stored.revisions[0].content == question()
    assert stored.revisions[0].actor == EDITOR
    page = await restarted.list_sessions(READER)
    assert [(row.id, row.state) for row in page.sessions] == [(driver.sid, "archived")]
    assert [event.action for event in stored.history] == [
        "create",
        "member",
        "member",
        "member",
        "publish",
        "revise",
        "replace",
        "publish",
        "archive",
    ]
    assert [event.version for event in stored.history] == list(range(1, 10))


async def test_every_version_stays_readable_exactly(service: Service) -> None:
    driver = await team(service)
    published = await driver.do(EDITOR, "publish")
    await driver.do(EDITOR, "revise")
    assert await service.at_version(READER, driver.sid, published.version) == published
    with pytest.raises(UnknownError):
        await service.at_version(READER, driver.sid, 99)
    with pytest.raises(DeniedError):
        await service.at_version(OUTSIDER, driver.sid, 1)


async def test_editing_a_published_session_forks_a_new_draft(service: Service) -> None:
    driver = await built_museum(service)
    published = await driver.do(EDITOR, "publish")
    forked = await driver.do(EDITOR, "toggle_task", {"id": "task-record", "index": 0})
    assert forked.state == "draft"
    assert forked.revisions == published.revisions
    assert forked.revisions[0].content.items[1].body.startswith("- [ ] Book")


async def test_an_archived_session_is_read_only_until_reopened(service: Service) -> None:
    driver = await team(service)
    await driver.do(EDITOR, "publish")
    archived = await driver.do(OWNER, "archive")
    for actor, action in [(EDITOR, "revise"), (EDITOR, "publish"), (OWNER, "replace")]:
        with pytest.raises(InvalidError, match="Archived session"):
            await driver.do(
                actor, action, question().model_dump(mode="json") if action == "replace" else None
            )
    reopened = await driver.do(OWNER, "reopen")
    assert reopened.state == "draft"
    assert reopened.revisions == archived.revisions
    assert reopened.history[:-1] == archived.history
    assert await service.at_version(READER, driver.sid, archived.version) == archived


@pytest.mark.parametrize(
    ("state", "action"),
    [("draft", "revise"), ("draft", "reopen"), ("published", "publish")],
)
async def test_invalid_transitions_are_rejected(service: Service, state: str, action: str) -> None:
    driver = await team(service)
    if state == "published":
        await driver.do(EDITOR, "publish")
    before = await service.repo.read(driver.sid)
    with pytest.raises(InvalidError, match="Invalid transition"):
        await driver.do(OWNER, action)
    assert await service.repo.read(driver.sid) == before


async def test_archiving_twice_is_invalid(service: Service) -> None:
    driver = await team(service)
    await driver.do(OWNER, "archive")
    with pytest.raises(InvalidError, match="Archived session"):
        await driver.do(OWNER, "archive")


async def test_lifecycle_commands_take_no_fields(service: Service) -> None:
    driver = await team(service)
    for action in ["publish", "archive"]:
        with pytest.raises(InvalidError, match="Unexpected fields"):
            await driver.do(OWNER, action, {"state": "published"})


async def test_invalid_content_is_rejected_atomically(service: Service) -> None:
    driver = await built_museum(service)
    before = await service.repo.read(driver.sid)
    duplicate = museum()
    duplicate.cards.append(duplicate.cards[0].model_copy())
    duplicate.items = []
    with pytest.raises(InvalidError, match="Duplicate ID"):
        await driver.do(EDITOR, "replace", duplicate.model_dump(mode="json"))
    with pytest.raises(InvalidError, match="Missing reference"):
        await driver.do(EDITOR, "patch_item", {"id": "task-kiosk", "evidence": ["ref-gone"]})
    with pytest.raises(InvalidError, match="Cycle in children"):
        await driver.do(EDITOR, "patch_item", {"id": "task-kiosk", "children": ["epic-guide"]})
    with pytest.raises(InvalidError, match="Use item commands"):
        await driver.do(
            EDITOR, "replace", Content(title="x", items=epic_items()).model_dump(mode="json")
        )
    assert await service.repo.read(driver.sid) == before


async def test_create_rejects_items_and_invalid_content(service: Service) -> None:
    with pytest.raises(InvalidError, match="add_item"):
        await service.create(OWNER, museum(), "k")
    broken = question()
    broken.cards[0].evidence = ["nowhere"]
    with pytest.raises(InvalidError, match="Missing reference"):
        await service.create(OWNER, broken, "k")
    with pytest.raises(InvalidError, match="Missing retry key"):
        await service.create(OWNER, question(), "  ")


async def test_create_is_idempotent_per_actor_and_retry_key(service: Service) -> None:
    first = await service.create(OWNER, question(), "same")
    assert await service.create(OWNER, question(), "same") == first
    other = await service.create(EDITOR, question(), "same")
    assert other.id != first.id
    assert other.members == {EDITOR.id: "owner"}
    changed = question()
    changed.title = "Something else"
    with pytest.raises(ConflictError, match="different input"):
        await service.create(OWNER, changed, "same")


async def test_a_retried_change_returns_the_same_result(service: Service) -> None:
    driver = await team(service)
    current = await service.get(EDITOR, driver.sid)
    target = Target(sid=driver.sid, version=current.version, retry_key="retry-publish")
    first = await service.mutate(EDITOR, target, Command(action="publish"))
    again = await service.mutate(EDITOR, target, Command(action="publish"))
    assert again == first
    assert (await service.get(EDITOR, driver.sid)).version == first.version
    with pytest.raises(RetryKeyReusedError, match="different input"):
        await service.mutate(EDITOR, target, Command(action="archive"))


async def test_a_stale_write_retried_after_a_refresh_leaves_no_recovery(service: Service) -> None:
    driver = await built_museum(service)
    base = await service.get(EDITOR, driver.sid)
    await driver.do(OWNER, "patch_item", {"id": "task-kiosk", "title": "Owner wins"})
    losing = Command(action="add_item", data={"title": "Editor's item"})
    with pytest.raises(StaleVersionError, match="kept for recovery"):
        await service.mutate(
            EDITOR, Target(sid=driver.sid, version=base.version, retry_key="late"), losing
        )
    assert len(await service.recoveries(EDITOR, driver.sid)) == 1
    fresh = await service.get(EDITOR, driver.sid)
    await service.mutate(
        EDITOR, Target(sid=driver.sid, version=fresh.version, retry_key="late"), losing
    )
    assert await service.recoveries(EDITOR, driver.sid) == []
    titles = [i.title for i in (await service.get(EDITOR, driver.sid)).content.items]
    assert titles.count("Editor's item") == 1


async def test_a_recovery_re_applied_under_a_new_key_is_dismissed(service: Service) -> None:
    driver = await built_museum(service)
    base = await service.get(EDITOR, driver.sid)
    await driver.do(OWNER, "patch_item", {"id": "task-kiosk", "title": "Owner wins"})
    losing = Command(action="patch_item", data={"id": "task-kiosk", "title": "Editor loses"})
    with pytest.raises(StaleVersionError):
        await service.mutate(
            EDITOR, Target(sid=driver.sid, version=base.version, retry_key="late"), losing
        )
    [kept] = await service.recoveries(EDITOR, driver.sid)
    with pytest.raises(UnknownError, match="Unknown recovery"):
        await service.dismiss_recovery(OWNER, driver.sid, kept.id)
    await service.dismiss_recovery(EDITOR, driver.sid, kept.id)
    assert await service.recoveries(EDITOR, driver.sid) == []
    with pytest.raises(UnknownError, match="Unknown recovery"):
        await service.dismiss_recovery(EDITOR, driver.sid, kept.id)


async def test_a_stale_write_is_refused_and_kept_for_its_author(service: Service) -> None:
    driver = await built_museum(service)
    base = await service.get(EDITOR, driver.sid)
    await driver.do(OWNER, "patch_item", {"id": "task-kiosk", "title": "Owner wins"})
    losing = Command(action="patch_item", data={"id": "task-kiosk", "title": "Editor loses"})
    with pytest.raises(StaleVersionError, match="kept for recovery"):
        await service.mutate(
            EDITOR, Target(sid=driver.sid, version=base.version, retry_key="late"), losing
        )
    kept = await service.recoveries(EDITOR, driver.sid)
    assert [(r.base_version, r.payload["data"]) for r in kept] == [
        (base.version, {"id": "task-kiosk", "title": "Editor loses"})
    ]
    assert await service.recoveries(OWNER, driver.sid) == []
    assert (await service.get(EDITOR, driver.sid)).content.items[2].title == "Owner wins"


ROLES = {"owner": OWNER, "editor": EDITOR, "reviewer": REVIEWER, "reader": READER}
WRITES: list[tuple[str, Data, set[str]]] = [
    ("replace", question().model_dump(mode="json"), {"owner", "editor"}),
    ("add_item", {"title": "Signage"}, {"owner", "editor"}),
    ("publish", {}, {"owner", "editor"}),
    ("archive", {}, {"owner"}),
    ("member", {"id": "fay.new", "role": "reader"}, {"owner"}),
]


@pytest.mark.parametrize(("action", "data", "allowed"), WRITES)
@pytest.mark.parametrize("role", sorted(ROLES))
async def test_the_access_matrix(
    service: Service, role: str, action: str, data: Data, allowed: set[str]
) -> None:
    driver = await team(service)
    before = await service.repo.read(driver.sid)
    assert before
    if role in allowed:
        assert (await driver.do(ROLES[role], action, data)).version == before.version + 1
    else:
        with pytest.raises(DeniedError):
            await driver.do(ROLES[role], action, data)
        assert await service.repo.read(driver.sid) == before
    assert (await service.get(ROLES[role], driver.sid)).id == driver.sid


LINK: Data = {"id": "task-kiosk", "relation": "related", "target": "epic-guide"}
WRITERS = {"owner", "editor"}
# Every other change action on the museum backlog, with what the owner does first to make it valid.
MORE: list[tuple[str, Data, set[str], list[tuple[str, Data]]]] = [
    ("revise", {}, WRITERS, [("publish", {})]),
    ("reopen", {}, {"owner"}, [("archive", {})]),
    ("patch_item", {"id": "task-kiosk", "title": "Kiosk, again"}, WRITERS, []),
    ("link", LINK, WRITERS, []),
    ("unlink", LINK, WRITERS, [("link", LINK)]),
    ("reorder_items", {}, WRITERS, []),
    ("archive_item", {"id": "task-kiosk"}, WRITERS, []),
    ("restore_item", {"id": "task-kiosk"}, WRITERS, [("archive_item", {"id": "task-kiosk"})]),
    ("toggle_task", {"id": "task-record", "index": 0}, WRITERS, []),
    ("discuss", {"id": "task-kiosk", "text": "Is the studio booked?"}, WRITERS, []),
]


@pytest.mark.parametrize(("action", "data", "allowed", "setup"), MORE, ids=[m[0] for m in MORE])
@pytest.mark.parametrize("role", sorted(ROLES))
async def test_the_access_matrix_for_every_other_action(
    service: Service,
    role: str,
    action: str,
    data: Data,
    allowed: set[str],
    setup: list[tuple[str, Data]],
) -> None:
    driver = await built_museum(service)
    for actor, member in [(EDITOR, "editor"), (REVIEWER, "reviewer"), (READER, "reader")]:
        await driver.do(OWNER, "member", {"id": actor.id, "role": member})
    for step, payload in setup:
        await driver.do(OWNER, step, payload)
    before = await service.repo.read(driver.sid)
    assert before
    if action == "reorder_items":
        data = {"order": [item.id for item in reversed(before.content.items)]}
    if role in allowed:
        assert (await driver.do(ROLES[role], action, data)).version == before.version + 1
    else:
        with pytest.raises(DeniedError):
            await driver.do(ROLES[role], action, data)
        assert await service.repo.read(driver.sid) == before


def test_the_access_matrix_lists_every_change_action() -> None:
    actions = {
        name
        for alternative in get_args(Alternative.__value__)
        for name in get_args(alternative.model_fields["action"].annotation)
    }
    listed = [action for action, *_ in WRITES] + [action for action, *_ in MORE]
    assert len(listed) == len(set(listed))
    assert set(listed) == actions


async def test_history_records_what_changed_on_the_session(service: Service) -> None:
    driver = await built_museum(service)
    granted = await driver.do(OWNER, "member", {"id": EDITOR.id, "role": "reader"})
    promoted = await driver.do(OWNER, "member", {"id": EDITOR.id, "role": "editor"})
    revoked = await driver.do(OWNER, "member", {"id": EDITOR.id, "role": None})
    content = revoked.content.model_dump(mode="json")
    titled = await driver.do(OWNER, "replace", {**content, "title": "Audio guide, spring"})
    order: list[JsonValue] = [item.id for item in reversed(titled.content.items)]
    reordered = await driver.do(OWNER, "reorder_items", {"order": order})
    patched = await driver.do(OWNER, "patch_item", {"id": "task-kiosk", "title": "Kiosk 2"})
    assert [event.session_changed for event in patched.history[-6:]] == [
        {"members": [f"{EDITOR.id}: reader"]},
        {"members": [f"{EDITOR.id}: editor"]},
        {"members": [f"{EDITOR.id}: removed"]},
        {"title": ["Audio guide, spring"]},
        {"order": ["items"]},
        {},
    ]
    assert (granted.version, reordered.version) == (patched.version - 5, patched.version - 1)
    assert "session_changed" not in patched.history[-1].model_dump(mode="json")
    assert promoted.history[-1].changed == {}


async def test_a_package_names_no_member_its_history_granted(service: Service) -> None:
    driver = await built_museum(service)
    await driver.do(OWNER, "member", {"id": READER.id, "role": "reader"})
    await driver.do(OWNER, "member", {"id": READER.id, "role": None})
    package = await service.export_package(OWNER, driver.sid)
    assert READER.id not in json.dumps(package)
    history = package["history"]
    assert isinstance(history, list)
    granted = history[-1]
    assert isinstance(granted, dict)
    listed: JsonValue = {"members": [f"{READER.id}: removed"]}
    tampered: list[JsonValue] = [*history[:-1], {**granted, "session_changed": listed}]
    with pytest.raises(InvalidError, match="carries no membership"):
        await service.import_package(OWNER, {**package, "id": "p", "history": tampered}, "p")


async def test_a_refused_import_names_at_most_five_fields_and_no_chosen_key(
    service: Service,
) -> None:
    driver = await built_museum(service)
    package = await service.export_package(OWNER, driver.sid)
    chosen: dict[str, JsonValue] = {f"token=hunter{n} <b>": n for n in range(8)}
    with pytest.raises(InvalidError) as refused:
        await service.import_package(READER, {**package, **chosen, "id": "p"}, "p")
    message = str(refused.value)
    assert "hunter" not in message
    assert message.count("<field>") == 5
    assert message.endswith("; and 3 more")


# The fork rule (exported bytes) beside the impact rule (JSON value, prose up to layout, presence
# counted): every row forks the published session; only a change of meaning asks again.
FORK_AND_IMPACT: list[tuple[str, Data | None, Data, str, str]] = [
    ("key-order", {"custom": {"a": 1, "b": 2}}, {"custom": {"b": 2, "a": 1}}, "custom", "current"),
    ("number-form", {"custom": {"n": 1}}, {"custom": {"n": 1.0}}, "custom", "current"),
    ("bool-for-number", {"custom": {"n": 1}}, {"custom": {"n": True}}, "custom", "needs_review"),
    ("missing-vs-empty", None, {"milestone": ""}, "milestone", "needs_review"),
    ("list-order", {"labels": ["a", "b"]}, {"labels": ["b", "a"]}, "labels", "needs_review"),
    ("value", {"title": "Kiosk"}, {"title": "Kiosk, moved"}, "title", "needs_review"),
]


@pytest.mark.parametrize(
    ("before", "after", "field", "status"),
    [row[1:] for row in FORK_AND_IMPACT],
    ids=[row[0] for row in FORK_AND_IMPACT],
)
async def test_what_forks_and_what_asks_again(
    service: Service, before: Data | None, after: Data, field: str, status: str
) -> None:
    driver = await built_museum(service)
    await driver.do(OWNER, "member", {"id": REVIEWER.id, "role": "reviewer"})
    await driver.do(OWNER, "add_item", {"id": "task-new", "title": "New"})
    if before is not None:
        await driver.do(OWNER, "patch_item", {"id": "task-new", **before})
    published = await driver.do(OWNER, "publish")
    first = published.revisions[-1].number
    reviews = ReviewService(service)
    answer = FeedbackInput(
        version=published.version,
        retry_key="a",
        revision=first,
        item_id="task-new",
        choice="accept",
    )
    await reviews.record_feedback(
        REVIEWER, Target(sid=driver.sid, version=published.version, retry_key="a"), answer
    )
    patched = await driver.do(OWNER, "patch_item", {"id": "task-new", **after})
    assert patched.state == "draft"  # the fork rule: anything an export shows differently
    assert set(patched.history[-1].changed) == {"task-new"}
    assert set(patched.history[-1].changed["task-new"]) - {"updated_at"} == {field}
    republished = await driver.do(OWNER, "publish")
    found = await reviews.impacts(OWNER, driver.sid, republished.revisions[-1].number, None)
    (impact,) = [i for i in found.items if i.item_id == "task-new"]
    assert impact.status == status
    assert [c.field for c in impact.changes] == ([field] if status == "needs_review" else [])


async def serialised_by_one_edit(items: int, monkeypatch: pytest.MonkeyPatch) -> tuple[int, int]:
    """Characters ``same`` serialises for one item edit on a published session of ``items``."""
    service = Service(repo=MemorySessions(), clock=TickingClock())
    driver = Driver(service, (await service.create(OWNER, question(), "big")).id)
    for n in range(items):
        body = f"Stop {n}: the long description a real backlog item carries. " * 8
        await driver.do(OWNER, "add_item", {"id": f"task-{n}", "title": f"Stop {n}", "body": body})
    published = await driver.do(OWNER, "publish")
    counted: list[int] = []

    def counting(value: object, *, ensure_ascii: bool) -> str:
        text = json.dumps(value, ensure_ascii=ensure_ascii)
        counted.append(len(text))
        return text

    monkeypatch.setattr(backlog_module, "dumps", counting)
    await driver.do(OWNER, "patch_item", {"id": "task-0", "title": "Stop 0, moved"})
    monkeypatch.undo()
    return sum(counted), len(published.content.model_dump_json())


async def test_comparing_as_exported_costs_a_bounded_multiple_of_the_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    small, small_size = await serialised_by_one_edit(100, monkeypatch)
    large, large_size = await serialised_by_one_edit(200, monkeypatch)
    # Linear in the content, not in its square: each write serialises it a few times at most.
    assert small <= 6 * small_size
    assert large <= 6 * large_size
    assert large / small < 2.2


async def test_a_package_is_measured_as_compact_utf8_json(
    either: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mostly non-ASCII text: under the bound as sent (compact UTF-8), over it escaped."""
    driver = Driver(either, (await either.create(OWNER, question(), "wide")).id)
    await driver.do(OWNER, "add_item", {"id": "task-wide", "title": "Wide", "body": "語" * 20_000})
    package = await either.export_package(OWNER, driver.sid)
    compact = service_module.package_bytes(package)
    assert len(json.dumps(package).encode()) > 1.9 * compact  # \uXXXX is 6 bytes, UTF-8 here 3
    first, second = {**package, "id": "wide-copy-1"}, {**package, "id": "wide-copy-2"}
    sent = service_module.package_bytes(first)
    assert service_module.package_bytes(second) == sent
    monkeypatch.setattr(service_module, "MAX_PACKAGE_BYTES", compact)  # just under: at the bound
    assert await either.export_package(OWNER, driver.sid) == package
    monkeypatch.setattr(service_module, "MAX_PACKAGE_BYTES", sent)
    imported = await either.import_package(READER, first, "w1")
    assert imported.content.items[-1].body == "語" * 20_000
    monkeypatch.setattr(service_module, "MAX_PACKAGE_BYTES", compact - 1)  # one byte over
    with pytest.raises(InvalidError, match="too large"):
        await either.export_package(OWNER, driver.sid)
    monkeypatch.setattr(service_module, "MAX_PACKAGE_BYTES", sent - 1)
    with pytest.raises(InvalidError, match="too large"):
        await either.import_package(READER, second, "w2")


async def test_reopen_is_for_owners(service: Service) -> None:
    driver = await team(service)
    await driver.do(OWNER, "archive")
    with pytest.raises(DeniedError):
        await driver.do(EDITOR, "reopen")


async def test_non_members_see_and_change_nothing(service: Service) -> None:
    driver = await team(service)
    with pytest.raises(DeniedError):
        await service.get(OUTSIDER, driver.sid)
    with pytest.raises(DeniedError):
        await driver.do(OUTSIDER, "publish")
    with pytest.raises(DeniedError):
        await service.recoveries(OUTSIDER, driver.sid)
    assert (await service.list_sessions(OUTSIDER)).sessions == []
    with pytest.raises(UnknownError):
        await service.get(OWNER, "no-such-session")


async def test_a_removed_member_loses_access(service: Service) -> None:
    driver = await team(service)
    await driver.do(OWNER, "member", {"id": READER.id, "role": None})
    with pytest.raises(DeniedError):
        await service.get(READER, driver.sid)


async def test_owners_cannot_change_their_own_membership(service: Service) -> None:
    driver = await team(service)
    with pytest.raises(InvalidError, match="own membership"):
        await driver.do(OWNER, "member", {"id": OWNER.id, "role": "reader"})


class People:
    """The trusted directory double: who is a configured human and who an agent."""

    def __init__(self, *actors: Actor) -> None:
        self.known = {actor.id: actor.kind for actor in actors}

    def kind(self, actor_id: str) -> Literal["human", "agent"] | None:
        return self.known.get(actor_id)


OTHER_AGENT = Actor(id="checking-agent", kind="agent")
PEOPLE = People(OWNER, EDITOR, REVIEWER, READER, AGENT, OTHER_AGENT)


@pytest.fixture
def directed(db_sessions: async_sessionmaker[AsyncSession]) -> Service:
    return Service(repo=SqlSessions(db_sessions), clock=TickingClock(), people=PEOPLE)


async def test_an_agent_opens_a_review_a_human_decides_and_signs(directed: Service) -> None:
    session = await directed.create(AGENT, question(), "agent")
    driver = Driver(directed, session.id)
    await driver.do(AGENT, "member", {"id": REVIEWER.id, "role": "reviewer"})
    published = await driver.do(AGENT, "publish")
    current = await directed.get(REVIEWER, driver.sid)
    choice = FeedbackInput(
        version=current.version,
        retry_key="decide",
        item_id="q-sunday",
        revision=published.revisions[-1].number,
        choice="accept",
    )

    def decide(target: Session, at: datetime) -> None:
        record(target, REVIEWER, choice, at, notes_seq=None)

    decided = await directed.write(
        REVIEWER,
        Target(sid=driver.sid, version=current.version, retry_key="decide"),
        "feedback",
        choice.payload(),
        decide,
    )
    request = SignInput(version=decided.version, retry_key="sign", revision=1)

    def signed(target: Session, at: datetime) -> None:
        sign(target, REVIEWER, request, at)

    final = await directed.write(
        REVIEWER,
        Target(sid=driver.sid, version=decided.version, retry_key="sign"),
        "sign",
        request.payload(),
        signed,
    )
    assert final.members == {AGENT.id: "owner", REVIEWER.id: "reviewer"}
    assert [event.action for event in final.history][-2:] == ["feedback", "sign"]


@pytest.mark.parametrize(
    ("grantee", "role"),
    [
        (OTHER_AGENT, "reviewer"),
        (OTHER_AGENT, "reader"),
        (OUTSIDER, "reviewer"),
        (AGENT, "reviewer"),
    ],
    ids=["agent-to-agent", "agent-reader", "unknown-actor", "self-promotion"],
)
async def test_an_agent_owner_grants_only_to_known_humans(
    directed: Service, grantee: Actor, role: str
) -> None:
    session = await directed.create(AGENT, question(), "agent")
    driver = Driver(directed, session.id)
    with pytest.raises((DeniedError, InvalidError)):
        await driver.do(AGENT, "member", {"id": grantee.id, "role": role})
    assert (await directed.get(AGENT, driver.sid)).members == {AGENT.id: "owner"}


async def test_an_agent_owner_can_hand_ownership_to_a_human(directed: Service) -> None:
    session = await directed.create(AGENT, question(), "agent")
    driver = Driver(directed, session.id)
    await driver.do(AGENT, "member", {"id": OWNER.id, "role": "owner"})
    await driver.do(OWNER, "member", {"id": AGENT.id, "role": None})
    assert (await directed.get(OWNER, driver.sid)).members == {OWNER.id: "owner"}


@pytest.mark.parametrize(
    ("start", "change"),
    [
        ("reviewer", None),
        ("editor", "reader"),
        ("reviewer", "reader"),
        ("owner", "editor"),
        ("owner", None),
        ("owner", "owner"),
        ("reviewer", "reviewer"),
        ("reviewer", "editor"),
        ("reviewer", "owner"),
        ("editor", "reviewer"),
    ],
    ids=[
        "removes-human",
        "demotes-editor",
        "demotes-reviewer",
        "demotes-human-owner",
        "removes-human-owner",
        "re-grants-human-owner",
        "same-role",
        "reviewer-loses-decide-and-sign-as-editor",
        "reviewer-loses-sign-as-owner",
        "editor-loses-write-as-reviewer",
    ],
)
async def test_an_agent_owner_never_lowers_or_removes_a_human(
    directed: Service, start: str, change: str | None
) -> None:
    session = await directed.create(AGENT, question(), "agent")
    driver = Driver(directed, session.id)
    await driver.do(AGENT, "member", {"id": REVIEWER.id, "role": start})
    with pytest.raises(DeniedError):
        await driver.do(AGENT, "member", {"id": REVIEWER.id, "role": change})
    assert (await directed.get(AGENT, driver.sid)).members[REVIEWER.id] == start


async def test_an_agent_owner_widens_a_human_and_a_human_owner_demotes(directed: Service) -> None:
    session = await directed.create(AGENT, question(), "agent")
    driver = Driver(directed, session.id)
    await driver.do(AGENT, "member", {"id": REVIEWER.id, "role": "reader"})
    await driver.do(AGENT, "member", {"id": REVIEWER.id, "role": "reviewer"})
    await driver.do(AGENT, "member", {"id": OWNER.id, "role": "editor"})
    await driver.do(AGENT, "member", {"id": OWNER.id, "role": "owner"})
    await driver.do(OWNER, "member", {"id": REVIEWER.id, "role": "reader"})
    await driver.do(OWNER, "member", {"id": AGENT.id, "role": None})
    assert (await directed.get(OWNER, driver.sid)).members == {
        OWNER.id: "owner",
        REVIEWER.id: "reader",
    }


@pytest.mark.parametrize("granter", [EDITOR, READER, REVIEWER])
async def test_only_owners_grant(directed: Service, granter: Actor) -> None:
    driver = await team(directed)
    with pytest.raises(DeniedError):
        await driver.do(granter, "member", {"id": OUTSIDER.id, "role": "reader"})


async def test_a_replayed_grant_has_one_effect(directed: Service) -> None:
    session = await directed.create(AGENT, question(), "agent")
    current = await directed.get(AGENT, session.id)
    target = Target(sid=session.id, version=current.version, retry_key="grant")
    command = Command(action="member", data={"id": REVIEWER.id, "role": "reviewer"})
    first = await directed.mutate(AGENT, target, command)
    assert await directed.mutate(AGENT, target, command) == first
    assert len((await directed.get(AGENT, session.id)).history) == 2


async def test_without_a_directory_an_agent_owner_grants_nothing(service: Service) -> None:
    session = await service.create(AGENT, question(), "agent")
    driver = Driver(service, session.id)
    with pytest.raises(DeniedError):
        await driver.do(AGENT, "member", {"id": REVIEWER.id, "role": "reviewer"})
    assert (await driver.do(AGENT, "add_item", {"title": "Suggested task"})).content.items[
        0
    ].author == AGENT.id


@pytest.mark.parametrize(
    "command",
    [
        {"action": "add_item", "data": {"title": "Nul\x00here"}},
        {"action": "add_item", "data": {"title": "x", "custom": {"note": "a\x00b"}}},
        {"action": "discuss", "data": {"id": "task-x", "text": "\x00"}},
    ],
    ids=["title", "custom-field", "discussion"],
)
async def test_nul_characters_are_refused_before_storage(service: Service, command: Data) -> None:
    driver = await team(service)
    await driver.do(OWNER, "add_item", {"id": "task-x"})
    before = await service.get(OWNER, driver.sid)
    data = command["data"]
    assert isinstance(data, dict)
    with pytest.raises(InvalidError, match="NUL"):
        await driver.do(OWNER, str(command["action"]), data)
    assert (await service.get(OWNER, driver.sid)).version == before.version


@pytest.mark.parametrize(
    "command",
    [
        {"action": "add_item", "data": {"title": "x", "custom": {"note": "a\ud800b"}}},
        {"action": "add_item", "data": {"title": "x", "custom": {"a\udfffb": 1}}},
        {"action": "patch_item", "data": {"id": "task-x", "custom": {"deep": ["\ud83d"]}}},
    ],
    ids=["custom-value", "custom-key", "nested"],
)
async def test_lone_surrogates_are_refused_before_storage(service: Service, command: Data) -> None:
    driver = await team(service)
    await driver.do(OWNER, "add_item", {"id": "task-x"})
    before = await service.get(OWNER, driver.sid)
    data = command["data"]
    assert isinstance(data, dict)
    with pytest.raises(InvalidError, match="unpaired surrogates"):
        await driver.do(OWNER, str(command["action"]), data)
    assert (await service.get(OWNER, driver.sid)).version == before.version


async def test_a_lone_surrogate_in_a_package_is_refused(service: Service) -> None:
    driver = await built_museum(service)
    package = await service.export_package(OWNER, driver.sid)
    with pytest.raises(InvalidError, match="unpaired surrogates"):
        await service.import_package(READER, {**package, "id": "s", "title": "a\ud800"}, "s")
    items = package["content"]
    assert isinstance(items, dict)
    rows = items["items"]
    assert isinstance(rows, list)
    assert isinstance(rows[0], dict)
    custom: JsonValue = {"k\udfff": 1}
    first: JsonValue = {**rows[0], "custom": custom}
    keyed: JsonValue = {**items, "items": [first, *rows[1:]]}
    with pytest.raises(InvalidError, match="unpaired surrogates"):
        await service.import_package(READER, {**package, "id": "t", "content": keyed}, "t")


async def test_a_stale_write_with_a_lone_surrogate_is_refused_not_kept(service: Service) -> None:
    driver = await built_museum(service)
    base = await service.get(EDITOR, driver.sid)
    await driver.do(OWNER, "patch_item", {"id": "task-kiosk", "title": "Owner wins"})
    losing = Command(action="patch_item", data={"id": "task-kiosk", "custom": {"k": "\ud800"}})
    with pytest.raises(InvalidError, match="unpaired surrogates"):
        await service.mutate(
            EDITOR, Target(sid=driver.sid, version=base.version, retry_key="late"), losing
        )
    assert await service.recoveries(EDITOR, driver.sid) == []


@pytest.mark.parametrize(
    "number",
    [json.loads("1e400"), float("-inf"), float("nan")],
    ids=["1e400", "-inf", "nan"],
)
async def test_non_finite_numbers_are_refused_as_input(service: Service, number: float) -> None:
    driver = await built_museum(service)
    before = await service.get(OWNER, driver.sid)
    with pytest.raises(ValidationError, match="finite number"):
        Command(action="add_item", data={"title": "x", "custom": {"x": number}})
    package = await service.export_package(OWNER, driver.sid)
    content = package["content"]
    assert isinstance(content, dict)
    rows = content["items"]
    assert isinstance(rows, list)
    assert isinstance(rows[0], dict)
    custom: JsonValue = {"x": number}
    first: JsonValue = {**rows[0], "custom": custom}
    inf_content: JsonValue = {**content, "items": [first, *rows[1:]]}
    with pytest.raises(InvalidError, match="finite"):
        await service.import_package(READER, {**package, "id": "n", "content": inf_content}, "n")
    await driver.do(OWNER, "patch_item", {"id": "task-kiosk", "title": "Owner wins"})

    def apply(session: Session, at: datetime) -> None:
        del session, at

    stale = Target(sid=driver.sid, version=before.version, retry_key="late")
    with pytest.raises(InvalidError, match="Numbers must be finite"):
        await service.write(EDITOR, stale, "change", {"x": {"y": [number]}}, apply)
    assert await service.recoveries(EDITOR, driver.sid) == []


async def test_a_literal_backslash_u0000_is_ordinary_text(service: Service) -> None:
    driver = await team(service)
    added = await driver.do(OWNER, "add_item", {"title": "escape \\u0000 shown"})
    assert added.content.items[0].title == "escape \\u0000 shown"


@pytest.mark.parametrize(
    "bad",
    ["a/b", "a?b", "a#b", "a%2F", "a b", "a\\b", "a\x00", ".", "..", "a\x01", "a\x1b", "a\x7f"],
)
async def test_identifiers_are_addressable_path_segments(service: Service, bad: str) -> None:
    driver = await team(service)
    with pytest.raises(InvalidError):
        await driver.do(OWNER, "add_item", {"id": bad})


@pytest.mark.parametrize("dots", [".", ".."])
async def test_a_dot_segment_is_no_imported_id(service: Service, dots: str) -> None:
    driver = await built_museum(service)
    package = await service.export_package(OWNER, driver.sid)
    with pytest.raises(InvalidError):
        await service.import_package(READER, {**package, "id": dots}, "dots-session")
    items = package["content"]
    assert isinstance(items, dict)
    rows = items["items"]
    assert isinstance(rows, list)
    assert isinstance(rows[0], dict)
    renamed = {**rows[0], "id": dots}
    content = {**items, "items": [renamed, *rows[1:]]}
    with pytest.raises(InvalidError):
        await service.import_package(READER, {**package, "id": "copy", "content": content}, "d")


async def test_replace_refuses_items_differing_only_by_json_type(service: Service) -> None:
    driver = await built_museum(service)
    await driver.do(OWNER, "patch_item", {"id": "task-kiosk", "custom": {"flag": 1}})
    current = (await service.get(OWNER, driver.sid)).content.model_copy(deep=True)
    kiosk = next(item for item in current.items if item.id == "task-kiosk")
    kiosk.custom = {"flag": True}
    with pytest.raises(InvalidError, match="Use item commands"):
        await driver.do(OWNER, "replace", current.model_dump(mode="json"))


async def test_a_boolean_for_a_number_survives_export_and_import_with_an_unchanged_clock() -> None:
    fixed = Service(repo=MemorySessions(), clock=FixedClock(NOW))
    created = await fixed.create(OWNER, question(), "typed")
    driver = Driver(fixed, created.id)
    await driver.do(OWNER, "add_item", {"id": "flagged", "custom": {"flag": 1}})
    await driver.do(OWNER, "patch_item", {"id": "flagged", "custom": {"flag": True}})
    package = await fixed.export_package(OWNER, driver.sid)
    parsed = Package.model_validate(package)
    assert parsed.past[-1].content.items[0].custom["flag"] is True
    assert [p.content.items[0].custom["flag"] for p in parsed.past if p.content.items] == [1, True]
    copy = await fixed.import_package(READER, {**package, "id": "typed-copy"}, "c")
    assert copy.content.items[0].custom["flag"] is True
    for version in [p.version for p in parsed.past]:
        stored = await fixed.at_version(READER, "typed-copy", version)
        original = await fixed.at_version(OWNER, driver.sid, version)
        assert stored.content.model_dump(mode="json") == original.content.model_dump(mode="json")
        assert [i.custom for i in stored.content.items] == [
            i.custom for i in original.content.items
        ]
        assert all(
            type(a.custom.get("flag")) is type(b.custom.get("flag"))
            for a, b in zip(stored.content.items, original.content.items, strict=True)
        )
    parsed.past[-1].content.items[0].custom = {"flag": 1}
    mismatched = {**parsed.model_dump(mode="json"), "id": "bad-copy"}
    with pytest.raises(InvalidError, match="Invalid earlier versions"):
        await fixed.import_package(READER, mismatched, "m")


@pytest.mark.parametrize("position", [-1, 10**30])
async def test_a_huge_or_negative_link_position_is_invalid_input(
    service: Service, position: int
) -> None:
    driver = await built_museum(service)
    link = {"id": "task-kiosk", "relation": "related", "target": "epic-guide"}
    with pytest.raises(InvalidError):
        await driver.do(OWNER, "link", {**link, "position": position})


async def test_discussion_text_must_be_a_string(service: Service) -> None:
    driver = await team(service)
    await driver.do(OWNER, "add_item", {"id": "task-x"})
    texts: list[JsonValue] = [None, 3, ["x"]]
    for text in texts:
        with pytest.raises(InvalidError, match="Expected discussion text"):
            await driver.do(OWNER, "discuss", {"id": "task-x", "text": text})


async def test_spoofed_authors_are_rejected(service: Service) -> None:
    driver = await team(service)
    with pytest.raises(InvalidError, match="Protected field"):
        await driver.do(EDITOR, "add_item", {"title": "x", "author": OWNER.id})
    await driver.do(EDITOR, "add_item", {"id": "task-x"})
    with pytest.raises(InvalidError, match="Expected discussion text"):
        await driver.do(
            EDITOR, "discuss", {"id": "task-x", "text": "t", "actor": OWNER.model_dump()}
        )


async def test_list_pages_through_visible_sessions(service: Service) -> None:
    sids = sorted([(await service.create(READER, question(), f"s{n}")).id for n in range(3)])
    first = await service.list_sessions(READER, limit=2)
    assert [row.id for row in first.sessions] == sids[:2]
    assert first.next_cursor == 2
    second = await service.list_sessions(READER, cursor=2, limit=2)
    assert ([row.id for row in second.sessions], second.next_cursor) == (sids[2:], None)
    with pytest.raises(InvalidError, match="Invalid page"):
        await service.list_sessions(READER, limit=0)


async def test_an_external_apply_runs_under_the_same_checks(service: Service) -> None:
    driver = await team(service)
    current = await service.get(REVIEWER, driver.sid)
    seen: list[datetime] = []

    def note(session: Session, at: datetime) -> None:
        seen.append(at)
        session.feedback = {"events": [], "signatures": []}

    target = Target(sid=driver.sid, version=current.version, retry_key="note")
    updated = await service.write(REVIEWER, target, "feedback", {"n": 1}, note)
    assert updated.history[-1].action == "feedback"
    assert updated.history[-1].at == seen[0]
    await driver.do(OWNER, "archive")
    archived = await service.get(REVIEWER, driver.sid)
    late = Target(sid=driver.sid, version=archived.version, retry_key="late-note")
    with pytest.raises(InvalidError, match="Archived session"):
        await service.write(REVIEWER, late, "feedback", {"n": 2}, note)


async def test_an_oversized_session_is_refused(service: Service) -> None:
    driver = await team(service)
    current = await service.get(OWNER, driver.sid)

    def bloat(session: Session, _at: datetime) -> None:
        session.feedback = {"blob": "x" * 16_000_001}

    with pytest.raises(InvalidError, match="Session too large"):
        await service.write(
            OWNER,
            Target(sid=driver.sid, version=current.version, retry_key="b"),
            "feedback",
            {},
            bloat,
        )


async def built_museum(service: Service) -> Driver:
    """The museum backlog drafted through commands, published once, then edited again."""
    session = await service.create(OWNER, question(), "museum")
    driver = Driver(service, session.id)
    await driver.do(OWNER, "member", {"id": EDITOR.id, "role": "editor"})
    content = museum()
    await driver.do(
        OWNER,
        "replace",
        Content(title=content.title, cards=content.cards, references=content.references).model_dump(
            mode="json"
        ),
    )
    for item in content.items:
        data = {
            "id": item.id,
            **item.model_dump(mode="json", include=set(item.provided) - {"children"}),
        }
        await driver.do(OWNER, "add_item", data)
    await driver.do(
        OWNER, "patch_item", {"id": "epic-guide", "children": ["task-record", "task-kiosk"]}
    )
    await driver.do(OWNER, "publish")
    await driver.do(OWNER, "discuss", {"id": "task-kiosk", "text": "Vendor confirmed the kiosk."})
    await driver.do(OWNER, "revise")
    await driver.do(OWNER, "member", {"id": REVIEWER.id, "role": "reviewer"})
    return driver


async def respond(service: Service, driver: Driver, actor: Actor, **fields: JsonValue) -> Session:
    """One feedback write by ``actor``, its history action decided on the stored snapshot."""
    current = await service.get(actor, driver.sid)
    request = FeedbackInput.model_validate(
        {
            "version": current.version,
            "retry_key": unique_id(),
            "revision": current.revisions[-1].number,
            **fields,
        }
    )

    def apply(session: Session, at: datetime) -> None:
        record(session, actor, request, at, notes_seq=None)

    target = Target(sid=driver.sid, version=current.version, retry_key=request.retry_key)
    return await service.write(
        actor,
        target,
        "feedback",
        request.payload(),
        apply,
    )


async def reviewed_museum(service: Service) -> Driver:
    """The museum with a round of feedback: an anchored comment, edited, a choice, a private
    note and the comment archived."""
    driver = await built_museum(service)
    await driver.do(OWNER, "publish")
    anchor: JsonValue = {"field": "title", "start": 8, "end": 15, "quote": "Sundays"}
    added = await respond(
        service, driver, REVIEWER, item_id="q-sunday", comment="Which Sundays?", anchor=anchor
    )
    comment = Feedback.model_validate(added.feedback).events[-1].id
    await respond(
        service,
        driver,
        REVIEWER,
        item_id="q-sunday",
        action="edit",
        comment_id=comment,
        comment="Which Sundays exactly?",
    )
    await respond(service, driver, REVIEWER, item_id="q-sunday", choice="accept")
    await respond(
        service, driver, REVIEWER, item_id="q-sunday", comment="PRIVATE-MARK", private=True
    )
    await respond(
        service, driver, REVIEWER, item_id="q-sunday", action="archive", comment_id=comment
    )
    return driver


async def test_the_museum_backlog_restarts_exactly(
    service: Service, db_sessions: async_sessionmaker[AsyncSession]
) -> None:
    driver = await built_museum(service)
    stored = await service.get(OWNER, driver.sid)
    restarted = await Service(repo=SqlSessions(db_sessions), clock=TickingClock()).get(
        OWNER, driver.sid
    )
    assert restarted.model_dump(mode="json") == stored.model_dump(mode="json")
    epic = restarted.content.items[0]
    expected = museum().items[0]
    for field in [
        "body",
        "form",
        "custom",
        "projects",
        "attachments",
        "labels",
        "children",
        "evidence",
    ]:
        assert getattr(epic, field) == getattr(expected, field)
    assert [item.id for item in restarted.content.items] == [
        "epic-guide",
        "task-record",
        "task-kiosk",
    ]


async def test_reparenting_leaves_older_snapshots_unchanged(service: Service) -> None:
    driver = await built_museum(service)
    await driver.do(OWNER, "add_item", {"id": "epic-shop", "kind": "epic"})
    before = await service.get(OWNER, driver.sid)
    after = await driver.do(OWNER, "patch_item", {"id": "epic-shop", "children": ["task-kiosk"]})
    assert after.history[-1].changed == {
        "epic-guide": ["children", "updated_at"],
        "epic-shop": ["children", "updated_at"],
        "task-kiosk": ["parent"],
    }
    assert await service.at_version(OWNER, driver.sid, before.version) == before
    assert before.content.items[0].children == ["task-record", "task-kiosk"]
    assert after.revisions == before.revisions


async def test_the_package_round_trips_against_the_golden_fixture(
    service: Service, db_sessions: async_sessionmaker[AsyncSession]
) -> None:
    driver = await reviewed_museum(service)
    package = await service.export_package(OWNER, driver.sid)
    golden = json.loads(GOLDEN.read_text())
    assert stable(package) == {**golden, "id": driver.sid}
    clean = Service(repo=SqlSessions(db_sessions), clock=TickingClock())
    fresh = {**package, "id": "imported-museum"}
    imported = await clean.import_package(READER, fresh, "import-1")
    assert imported.members == {READER.id: "owner"}
    assert imported.history[-1].actor == READER
    assert imported.history[-1].action == "import"
    original = await service.get(OWNER, driver.sid)
    # The owner's view already hides the reviewer's private note: renumbered, it is the package's.
    assert imported.history[:-1] == [
        service_module.unlisted(event).model_copy(update={"imported": True, "version": number})
        for number, event in enumerate(original.history, 1)
    ]
    assert not imported.history[-1].imported
    shared = Feedback.model_validate(original.feedback).events
    restored = Feedback.model_validate(imported.feedback).events
    assert [e.model_copy(update={"imported": True}) for e in shared] == restored
    assert [e.action for e in restored] == ["add", "edit", "add", "archive"]
    assert restored[0].anchor
    assert restored[0].anchor.quote == "Sundays"
    assert "PRIVATE-MARK" not in json.dumps(package)
    assert Feedback.model_validate(imported.feedback).private == {}
    assert all(revision.imported for revision in imported.revisions)
    assert imported.content.items[2].discussion[0].imported
    again = await clean.export_package(READER, "imported-museum")
    history = again["history"]
    assert isinstance(history, list)
    assert native({**again, "history": history[:-1], "version": package["version"]}) == fresh


def stable(package: Data) -> Data:
    """``package`` with each feedback event's random ID (and references to it) made positional."""
    feedback = package["feedback"]
    assert isinstance(feedback, dict)
    events = feedback["events"]
    assert isinstance(events, list)
    names: dict[JsonValue, JsonValue] = {}
    renamed: list[JsonValue] = []
    for number, event in enumerate(events, 1):
        assert isinstance(event, dict)
        names[event["id"]] = f"event-{number}"
        reference = event.get("comment_id")
        renamed.append(
            {**event, "id": names[event["id"]], "comment_id": names.get(reference, reference)}
        )
    return {**package, "feedback": {**feedback, "events": renamed}}


def native(data: JsonValue) -> JsonValue:
    """``data`` with every provenance flag reset, to compare an import with its source."""
    if isinstance(data, dict):
        return {key: False if key == "imported" else native(value) for key, value in data.items()}
    if isinstance(data, list):
        return [native(value) for value in data]
    return data


async def test_imports_are_idempotent_and_reject_collisions(service: Service) -> None:
    driver = await built_museum(service)
    package = await service.export_package(OWNER, driver.sid)
    with pytest.raises(IdCollisionError, match="already exists"):
        await service.import_package(READER, package, "import-1")  # the original still exists
    moved = {**package, "id": "copy-1"}
    first = await service.import_package(READER, moved, "import-2")
    assert await service.import_package(READER, moved, "import-2") == first
    with pytest.raises(IdCollisionError, match="already exists"):
        await service.import_package(READER, moved, "import-1")
    history = moved["history"]
    assert isinstance(history, list)
    first = history[0]
    assert isinstance(first, dict)
    altered: list[JsonValue] = [{**first, "changed": {"q-sunday": ["title"]}}, *history[1:]]
    with pytest.raises(ConflictError, match="different input"):
        await service.import_package(READER, {**moved, "history": altered}, "import-2")


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"schema_version": 2}, InvalidError),
        ({"members": {"eve.outsider": "owner"}}, InvalidError),
        ({"role": "administrator"}, InvalidError),
        ({"version": 2}, InvalidError),
        ({"state": "published", "revisions": []}, InvalidError),
    ],
)
async def test_unsupported_or_privileged_packages_change_nothing(
    service: Service, change: Data, error: type[Exception]
) -> None:
    driver = await built_museum(service)
    package = {**await service.export_package(OWNER, driver.sid), "id": "attempt", **change}
    with pytest.raises(error):
        await service.import_package(OUTSIDER, package, "attempt")
    assert await service.repo.read("attempt") is None
    with pytest.raises(DeniedError):
        await service.get(OUTSIDER, driver.sid)


async def test_an_import_retry_with_minimal_items_is_idempotent(service: Service) -> None:
    """Items may omit every optional field; a retry of the same input has one effect.

    Their ID and times are required: defaults made by factories would differ on each parse.
    """
    driver = await team(service)
    package = await service.export_package(OWNER, driver.sid)
    content = question().model_dump(mode="json")
    stamp = NOW.isoformat()
    content["items"] = [
        {"id": "task-min", "created_at": stamp, "updated_at": stamp, "title": "Minimal task"}
    ]
    past: list[JsonValue] = [{"version": 1, "state": "draft", "content": content}]
    minimal: Data = {**package, "id": "minimal", "content": content, "past": past}
    first = await service.import_package(READER, minimal, "minimal")
    assert await service.import_package(READER, minimal, "minimal") == first
    assert first.content.items[0].title == "Minimal task"
    content["items"] = [{"title": "No identity"}]
    with pytest.raises(InvalidError, match="must carry their id"):
        await service.import_package(READER, {**minimal, "id": "anonymous"}, "anonymous")


async def test_a_package_with_bad_revision_order_is_rejected(service: Service) -> None:
    driver = await built_museum(service)
    package = await service.export_package(OWNER, driver.sid)
    revisions = package["revisions"]
    assert isinstance(revisions, list)
    broken = {**package, "id": "attempt", "revisions": [*revisions, *revisions]}
    with pytest.raises(InvalidError, match="revision order"):
        await service.import_package(OWNER, broken, "attempt")


async def test_only_owners_export(service: Service) -> None:
    driver = await built_museum(service)
    with pytest.raises(DeniedError):
        await service.export_package(REVIEWER, driver.sid)


async def test_readers_cannot_store_recoveries(service: Service) -> None:
    driver = await team(service)
    with pytest.raises(DeniedError):
        await service.mutate(
            READER, Target(sid=driver.sid, version=1, retry_key="r"), Command(action="publish")
        )
    assert await service.recoveries(READER, driver.sid) == []


async def test_recoveries_are_bounded_per_author(service: Service) -> None:
    driver = await team(service)
    for n in range(52):
        with pytest.raises(StaleVersionError):
            await service.mutate(
                EDITOR,
                Target(sid=driver.sid, version=1, retry_key=f"r{n}"),
                Command(action="publish"),
            )
    kept = await service.recoveries(EDITOR, driver.sid)
    assert len(kept) == 50
    assert [recovery.at for recovery in kept] == sorted(recovery.at for recovery in kept)
    first = kept[0].at
    with pytest.raises(StaleVersionError, match="kept for recovery"):
        await service.mutate(
            EDITOR, Target(sid=driver.sid, version=1, retry_key="r60"), Command(action="publish")
        )
    newest = await service.recoveries(EDITOR, driver.sid)
    assert len(newest) == 50
    assert newest[0].at > first

    def touch(session: Session, _at: datetime) -> None:
        session.title = session.title

    big = Target(sid=driver.sid, version=1, retry_key="big")
    with pytest.raises(StaleVersionError, match="too large to keep"):
        await service.write(OWNER, big, "change", {"blob": "x" * 2_100_000}, touch)
    assert await service.recoveries(OWNER, driver.sid) == []


async def test_a_retried_stale_write_is_kept_once(service: Service) -> None:
    driver = await team(service)
    target = Target(sid=driver.sid, version=1, retry_key="again")
    for _ in range(3):
        with pytest.raises(StaleVersionError):
            await service.mutate(EDITOR, target, Command(action="publish"))
    assert len(await service.recoveries(EDITOR, driver.sid)) == 1
    changed = Command(action="replace", data=question().model_dump(mode="json"))
    with pytest.raises(StaleVersionError, match="kept for recovery"):
        await service.mutate(EDITOR, target, changed)
    [latest] = await service.recoveries(EDITOR, driver.sid)
    assert latest.operation == "change"
    assert latest.payload == changed.model_dump(mode="json")


async def test_private_feedback_is_redacted_for_other_members(service: Service) -> None:
    driver = await team(service)
    published = await driver.do(EDITOR, "publish")

    async def respond(text: str, *, private: bool) -> Session:
        current = await service.get(REVIEWER, driver.sid)
        request = FeedbackInput(
            version=current.version,
            retry_key=text,
            item_id="q-sunday",
            revision=published.revisions[-1].number,
            comment=text,
            private=private,
        )

        def apply(session: Session, at: datetime) -> None:
            record(session, REVIEWER, request, at, notes_seq=None)

        target = Target(sid=driver.sid, version=current.version, retry_key=text)
        return await service.write(REVIEWER, target, "feedback", request.payload(), apply)

    await respond("shared remark", private=False)
    mine = await respond("my own note", private=True)
    assert Feedback.model_validate(mine.feedback).private[REVIEWER.id][0].comment == "my own note"
    for seen in [
        await service.get(READER, driver.sid),
        await service.at_version(EDITOR, driver.sid, mine.version),
    ]:
        feedback = Feedback.model_validate(seen.feedback)
        assert feedback.private == {}
        assert [event.comment for event in feedback.events] == ["shared remark"]


async def test_oversized_imports_write_nothing(service: Service) -> None:
    driver = await team(service)
    await driver.do(EDITOR, "publish")
    package = await service.export_package(OWNER, driver.sid)
    content = question()
    content.references[0].excerpt = "x" * 190_000
    content.references.extend(
        content.references[0].model_copy(update={"id": f"ref-{n}"}) for n in range(9)
    )
    revisions, history = package["revisions"], package["history"]
    assert isinstance(revisions, list)
    assert isinstance(history, list)
    first, publish = revisions[0], history[-1]
    assert isinstance(first, dict)
    assert isinstance(publish, dict)
    big = content.model_dump(mode="json")
    more: list[JsonValue] = [{**publish, "version": len(history) + n} for n in range(1, 9)]
    bloated: Data = {
        **package,
        "id": "too-big",
        "state": "draft",
        "version": len(history) + 8,
        "content": big,
        "history": [*history, *more],
        "past": [{"version": 1, "state": "draft", "content": big}],
        "revisions": [{**first, "number": n, "content": big} for n in range(1, 10)],
    }
    with pytest.raises(InvalidError, match=r"(Session|Package) too large"):
        await service.import_package(OWNER, bloated, "big")
    assert await service.repo.read("too-big") is None
    past: list[JsonValue] = [{"version": 1, "state": "draft", "content": big}] * 18
    with pytest.raises(InvalidError, match="Package too large"):
        await service.import_package(OWNER, {**bloated, "past": past}, "huge")
    assert await service.repo.read("too-big") is None


async def test_a_long_history_cannot_amplify_an_import(service: Service) -> None:
    """Each restored version is stored whole, so their total size is bounded while building."""
    driver = await team(service)
    package = await service.export_package(OWNER, driver.sid)
    content = question()
    content.references[0].excerpt = "x" * 190_000
    history = package["history"]
    assert isinstance(history, list)
    last = history[-1]
    assert isinstance(last, dict)
    more: list[JsonValue] = [{**last, "version": len(history) + n} for n in range(1, 400)]
    big = content.model_dump(mode="json")
    amplified: Data = {
        **package,
        "id": "amplified",
        "version": len(history) + 399,
        "content": big,
        "history": [*history, *more],
        "past": [{"version": 1, "state": "draft", "content": big}],
    }
    assert len(json.dumps(amplified)) < 1_000_000
    with pytest.raises(InvalidError, match="Package too large"):
        await service.import_package(OWNER, amplified, "amplified")
    assert await service.repo.read("amplified") is None


async def test_absurd_package_versions_are_rejected_cheaply(service: Service) -> None:
    driver = await built_museum(service)
    package = await service.export_package(OWNER, driver.sid)
    with pytest.raises(InvalidError):
        await service.import_package(OWNER, {**package, "id": "v", "version": 10**18}, "v")
    with pytest.raises(InvalidError, match="Invalid history"):
        await service.import_package(OWNER, {**package, "id": "v", "version": 999_999}, "v2")


async def test_change_commands_check_the_role_themselves(service: Service) -> None:
    """Defence in depth: the command layer refuses a reader even if called directly."""
    driver = await team(service)
    session = await service.load(OWNER, driver.sid)
    with pytest.raises(DeniedError):
        apply_command(session, READER, Command(action="publish"), NOW)


async def note(service: Service, driver: Driver, actor: Actor) -> None:
    """A private note, written the way the feedback use case writes one: only its stream grows."""
    current = await service.get(actor, driver.sid)
    target = Target(sid=driver.sid, version=current.version, retry_key=unique_id())

    def add(session: Session, at: datetime) -> None:
        whole = Feedback.model_validate(session.feedback)
        stream = whole.private.setdefault(actor.id, [])
        stream.append(
            Response(
                seq=len(stream) + 1,
                at=at,
                actor=actor,
                item_id="q-sunday",
                revision=1,
                comment="Only mine.",
                private=True,
            )
        )
        session.feedback = whole.model_dump(mode="json")

    await service.write(actor, target, "feedback", {"note": target.retry_key}, add)


async def twin(db_sessions: async_sessionmaker[AsyncSession], *, notes: bool) -> Data:
    """The same public edits, with or without private notes between them, exported."""
    service = Service(repo=SqlSessions(db_sessions), clock=FixedClock(NOW))
    driver = await team(service, f"twin-{notes}")
    if notes:
        await note(service, driver, REVIEWER)
    await driver.do(EDITOR, "publish")
    if notes:
        await note(service, driver, REVIEWER)
        await note(service, driver, EDITOR)
    later = question().model_copy(update={"title": "A later draft"})
    await driver.do(EDITOR, "replace", later.model_dump(mode="json"))
    if notes:
        await note(service, driver, REVIEWER)
    package = await service.export_package(OWNER, driver.sid)
    return {key: value for key, value in package.items() if key != "id"}


async def test_packages_carry_no_trace_of_private_notes(
    db_sessions: async_sessionmaker[AsyncSession],
) -> None:
    with_notes = await twin(db_sessions, notes=True)
    assert with_notes == await twin(db_sessions, notes=False)
    history = with_notes["history"]
    assert isinstance(history, list)
    assert [e["version"] for e in history if isinstance(e, dict)] == list(
        range(1, len(history) + 1)
    )
    assert with_notes["version"] == len(history)
    assert '"note"' not in json.dumps(with_notes)


async def everything(service: Service, actor: Actor, sid: str) -> list[object]:
    """Every service read of ``sid`` that ``actor`` can make, whole."""
    latest = await service.get(actor, sid)
    versions = [await service.at_version(actor, sid, n) for n in range(1, latest.version + 1)]
    listing = await service.list_sessions(actor)
    return [latest, versions, listing, await service.recoveries(actor, sid)]


async def test_a_note_changes_nothing_another_member_reads(service: Service) -> None:
    driver = await team(service)
    others = [OWNER, EDITOR, READER]
    before = [await everything(service, other, driver.sid) for other in others]
    await note(service, driver, REVIEWER)
    await note(service, driver, REVIEWER)
    assert [await everything(service, other, driver.sid) for other in others] == before
    mine = await service.get(REVIEWER, driver.sid)
    notes = Feedback.model_validate(mine.feedback).private[REVIEWER.id]
    assert [e.comment for e in notes] == ["Only mine."] * 2
    assert mine.version == (await service.get(OWNER, driver.sid)).version


async def test_a_note_never_conflicts_with_a_shared_write(service: Service) -> None:
    driver = await team(service)
    seen = await service.get(REVIEWER, driver.sid)
    await driver.do(EDITOR, "publish")
    stale = Target(sid=driver.sid, version=seen.version, retry_key="late-note")

    def add(session: Session, at: datetime) -> None:
        whole = Feedback.model_validate(session.feedback)
        stream = whole.private.setdefault(REVIEWER.id, [])
        stream.append(
            Response(
                seq=len(stream) + 1,
                at=at,
                actor=REVIEWER,
                item_id="q-sunday",
                revision=1,
                comment="n",
            )
        )
        session.feedback = whole.model_dump(mode="json")

    written = await service.write(REVIEWER, stale, "feedback", {"n": 1}, add)
    assert len(Feedback.model_validate(written.feedback).private[REVIEWER.id]) == 1
    assert await service.write(REVIEWER, stale, "feedback", {"n": 1}, add) == written
    with pytest.raises(ConflictError, match="different input"):
        await service.write(REVIEWER, stale, "feedback", {"n": 2}, add)
    with pytest.raises(NotesChangedError):
        await service.write(
            REVIEWER,
            stale.model_copy(update={"retry_key": "k", "notes_seq": 0}),
            "feedback",
            {},
            add,
        )
    await driver.do(EDITOR, "replace", question().model_dump(mode="json"))


async def test_notes_are_bounded_per_author_and_session(
    service: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service_module, "MAX_NOTES", 2)
    driver = await team(service)
    await note(service, driver, REVIEWER)
    await note(service, driver, REVIEWER)
    with pytest.raises(InvalidError, match="Too many private notes"):
        await note(service, driver, REVIEWER)
    await note(service, driver, EDITOR)


class Busy(MemorySessions):
    """The author's other tab adds a note just before this write's first attempt commits."""

    def __init__(self) -> None:
        super().__init__()
        self.raced = False

    async def append_notes(
        self,
        sid: str,
        author_id: str,
        base: int,
        events: Sequence[Response],
        retry: str,
        digest: str,
    ) -> None:
        if not self.raced:
            self.raced = True
            other = events[0].model_copy(update={"comment": "From the other tab."})
            await super().append_notes(sid, author_id, base, [other], "other-tab", "o")
        await super().append_notes(sid, author_id, base, events, retry, digest)


async def test_a_new_note_that_loses_to_the_authors_other_tab_is_reapplied() -> None:
    repo = Busy()
    service = Service(repo=repo, clock=TickingClock())
    driver = await team(service)
    await note(service, driver, REVIEWER)
    notes = await repo.notes(driver.sid, REVIEWER.id)
    assert [(e.seq, e.comment) for e in notes] == [(1, "From the other tab."), (2, "Only mine.")]


async def test_a_stale_command_the_actor_may_not_make_is_denied_not_kept(service: Service) -> None:
    driver = await team(service)
    stale = await service.get(EDITOR, driver.sid)
    await driver.do(EDITOR, "publish")
    grant = Command(action="member", data={"id": READER.id, "role": "editor"})
    with pytest.raises(DeniedError):
        await service.mutate(
            EDITOR, Target(sid=driver.sid, version=stale.version, retry_key="g"), grant
        )
    assert await service.recoveries(EDITOR, driver.sid) == []


class Counting(MemorySessions):
    def __init__(self) -> None:
        super().__init__()
        self.reads: list[str] = []
        self.listed: list[int] = []
        self.streamed = 0

    async def read(self, sid: str) -> Session | None:
        self.reads.append(sid)
        return await super().read(sid)

    async def at_version(self, sid: str, version: int) -> Session | None:
        self.reads.append(f"{sid}@{version}")
        return await super().at_version(sid, version)

    async def versions(self, sid: str) -> AsyncGenerator[Session]:
        self.reads.append(f"{sid}@*")
        async with aclosing(super().versions(sid)) as stream:
            async for stored in stream:
                self.streamed += 1
                yield stored

    async def visible(self, actor_id: str, offset: int, limit: int) -> list[Summary]:
        self.listed.append(offset)
        return await super().visible(actor_id, offset, limit)


@pytest.mark.parametrize("sid", ["a\x00b", "a/b", "", "x" * 129, ".", ".."])
async def test_an_unaddressable_session_id_never_reaches_storage(sid: str) -> None:
    repo = Counting()
    service = Service(repo=repo, clock=TickingClock())
    for read in (service.get(OWNER, sid), service.recoveries(OWNER, sid)):
        with pytest.raises(UnknownError, match="Unknown session"):
            await read
    assert repo.reads == []


@pytest.mark.parametrize("cursor", [-1, 1_000_000_001, 2**63, 10**30])
async def test_an_impossible_list_cursor_never_reaches_storage(cursor: int) -> None:
    repo = Counting()
    service = Service(repo=repo, clock=TickingClock())
    with pytest.raises(InvalidError, match="Invalid page"):
        await service.list_sessions(OWNER, cursor=cursor)
    assert repo.listed == []


async def test_an_impossible_version_never_reaches_storage() -> None:
    repo = Counting()
    service = Service(repo=repo, clock=TickingClock())
    driver = await team(service)
    for version in (0, 10**12):
        with pytest.raises(UnknownError, match="Unknown version"):
            await service.at_version(OWNER, driver.sid, version)
    assert all("@" not in read for read in repo.reads)


async def test_an_export_reads_its_versions_once() -> None:
    repo = Counting()
    service = Service(repo=repo, clock=TickingClock())
    driver = await built_museum(service)
    repo.reads.clear()
    await service.export_package(OWNER, driver.sid)
    assert [read for read in repo.reads if "@" in read] == [f"{driver.sid}@*"]


async def test_an_export_stops_reading_at_its_size_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = Counting()
    service = Service(repo=repo, clock=TickingClock())
    driver = await built_museum(service)
    versions = (await service.get(OWNER, driver.sid)).version
    monkeypatch.setattr(service_module, "MAX_PACKAGE_BYTES", 1)
    with pytest.raises(InvalidError) as refused:
        await service.export_package(OWNER, driver.sid)
    assert (
        str(refused.value) == "Session too large to export as one package: it would exceed 1 bytes"
        " of compact UTF-8 JSON"
    )
    assert "archive" not in str(refused.value).lower()
    assert repo.streamed == 1 < versions


async def long_history(service: Service, edits: int) -> Driver:
    driver = await built_museum(service)
    for n in range(edits):
        await driver.do(OWNER, "patch_item", {"id": "task-kiosk", "title": f"Kiosk, take {n}"})
    return driver


async def test_a_long_real_history_round_trips(
    service: Service, db_sessions: async_sessionmaker[AsyncSession]
) -> None:
    driver = await long_history(service, 150)
    package = await service.export_package(OWNER, driver.sid)
    clean = Service(repo=SqlSessions(db_sessions), clock=TickingClock())
    imported = await clean.import_package(READER, {**package, "id": "long"}, "long")
    original = await service.get(OWNER, driver.sid)
    assert imported.version == original.version + 1
    assert imported.content == mark(original.content)


async def test_what_could_not_import_is_refused_at_export(
    service: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    driver = await long_history(service, 40)
    package = await service.export_package(OWNER, driver.sid)
    size = len(json.dumps(package).encode())
    monkeypatch.setattr(service_module, "MAX_IMPORT_BYTES", size)
    with pytest.raises(
        InvalidError, match=r"^Session too large to export as one package: an import"
    ):
        await service.export_package(OWNER, driver.sid)
    with pytest.raises(InvalidError, match="Package too large"):
        await service.import_package(READER, {**package, "id": "big"}, "big")


async def test_discussing_a_published_session_keeps_it_published(service: Service) -> None:
    driver = await built_museum(service)
    await driver.do(OWNER, "publish")
    published = await service.get(OWNER, driver.sid)
    await driver.do(EDITOR, "discuss", {"id": "task-kiosk", "text": "Which floor?"})
    discussed = await service.get(OWNER, driver.sid)
    assert (discussed.state, len(discussed.revisions)) == ("published", len(published.revisions))
    package = await service.export_package(OWNER, driver.sid)
    copy = await service.import_package(READER, {**package, "id": "discussed"}, "discussed")
    assert copy.state == "published"
    await driver.do(EDITOR, "patch_item", {"id": "task-kiosk", "title": "Kiosk, second floor"})
    assert (await service.get(OWNER, driver.sid)).state == "draft"


async def test_a_discussion_entry_is_stamped_with_the_live_revision(service: Service) -> None:
    driver = await built_museum(service)

    async def stamps() -> list[int | None]:
        session = await service.get(OWNER, driver.sid)
        [kiosk] = [i for i in session.content.items if i.id == "task-kiosk"]
        return [entry.revision for entry in kiosk.discussion]

    n = len((await service.get(OWNER, driver.sid)).revisions)
    await driver.do(EDITOR, "discuss", {"id": "task-kiosk", "text": "On the draft"})
    await driver.do(OWNER, "publish")
    await driver.do(EDITOR, "discuss", {"id": "task-kiosk", "text": "On revision 1"})
    await driver.do(EDITOR, "patch_item", {"id": "task-kiosk", "title": "Kiosk, second floor"})
    await driver.do(EDITOR, "discuss", {"id": "task-kiosk", "text": "On the next draft"})
    await driver.do(OWNER, "publish")
    await driver.do(EDITOR, "discuss", {"id": "task-kiosk", "text": "On revision 2"})
    assert (await stamps())[-4:] == [None, n + 1, None, n + 2]


def unstamped(value: JsonValue) -> JsonValue:
    """``value`` as written before discussion entries carried a ``revision``."""
    if isinstance(value, dict):
        entry = {"actor", "at", "text"} <= value.keys()
        return {k: unstamped(v) for k, v in value.items() if not (entry and k == "revision")}
    if isinstance(value, list):
        return [unstamped(v) for v in value]
    return value


async def test_content_written_before_the_stamp_reads_and_digests_unchanged(
    service: Service,
) -> None:
    driver = await reviewed_museum(service)
    stored = await service.repo.read(driver.sid)
    assert stored
    before: JsonValue = unstamped(stored.model_dump(mode="json"))
    assert isinstance(before, dict)
    old = Session.model_validate(before)  # a stored snapshot from before the stamp still loads
    written_revisions = before["revisions"]
    assert isinstance(written_revisions, list)
    for revision, written in zip(old.revisions, written_revisions, strict=True):
        assert isinstance(written, dict)
        # The content dumps exactly as it was written: no "revision": null appears, so the
        # content digest and every record digest of a manifest over it are what they were.
        assert revision.content.model_dump(mode="json") == written["content"]
        scope = manifest(old, revision.number, revision.content, [])
        assert unstamped(scope) == scope
    entries = [e for i in old.content.items for e in i.discussion]
    assert entries
    assert all(e.revision is None for e in entries)  # unstamped: no revision, today's rule


async def test_a_package_written_before_the_stamp_imports(service: Service) -> None:
    golden = unstamped(json.loads(GOLDEN.read_text()))
    assert isinstance(golden, dict)
    assert '"revision": 1' not in json.dumps(golden)
    imported = await service.import_package(READER, {**golden, "id": "pre-stamp"}, "pre")
    entries = [e for i in imported.content.items for e in i.discussion]
    assert entries
    assert all(e.revision is None for e in entries)


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ({"a": 1, "b": 2}, {"b": 2, "a": 1}),
        ({"x": {"a": 1, "b": 2}}, {"x": {"b": 2, "a": 1}}),
        ({"n": 1}, {"n": 1.0}),
        ({"n": [1, 2]}, {"n": [2, 1]}),
        ({"a": 1}, {"a": 1, "b": ""}),
    ],
    ids=["key-order", "nested-key-order", "number-form", "list-order", "missing-vs-empty"],
)
async def test_any_change_an_export_shows_forks_a_published_session(
    service: Service, before: Data, after: Data
) -> None:
    """While published, the content is exactly its live revision's, as exported."""
    driver = await built_museum(service)
    await driver.do(OWNER, "patch_item", {"id": "task-kiosk", "custom": before})
    await driver.do(OWNER, "publish")
    changed = await driver.do(OWNER, "patch_item", {"id": "task-kiosk", "custom": after})
    assert changed.state == "draft"
    republished = await driver.do(OWNER, "publish")
    live = republished.revisions[-1].content
    assert json.dumps(live.model_dump(mode="json")) == json.dumps(
        republished.content.model_dump(mode="json")
    )
    [kiosk] = [i for i in live.items if i.id == "task-kiosk"]
    assert json.dumps(kiosk.custom) == json.dumps(after)


@pytest.mark.parametrize(
    ("provided", "cleared", "message"),
    [
        (["title", "nonsense"], [], "Unknown field in the presence of .*: nonsense"),
        ([], ["discussion"], "Unknown field in the presence of .*: discussion"),
        (["title", "title"], [], "Duplicate provided field"),
        (["owner"], ["owner"], "Field both provided and cleared in .*: owner"),
    ],
    ids=["unknown-provided", "protected-cleared", "duplicate", "both"],
)
async def test_an_import_refuses_presence_that_names_no_field(
    service: Service, provided: list[str], cleared: list[str], message: str
) -> None:
    driver = await built_museum(service)
    package = await service.export_package(OWNER, driver.sid)
    content = package["content"]
    assert isinstance(content, dict)
    rows = content["items"]
    assert isinstance(rows, list)
    assert isinstance(rows[0], dict)
    bad_provided: JsonValue = list(provided)
    bad_cleared: JsonValue = list(cleared)
    first: JsonValue = {**rows[0], "provided": bad_provided, "cleared": bad_cleared}
    changed: JsonValue = {**content, "items": [first, *rows[1:]]}
    with pytest.raises(InvalidError, match=message):
        await service.import_package(READER, {**package, "id": "p", "content": changed}, "p")


@pytest.fixture(params=["memory", pytest.param("postgres", marks=pytest.mark.integration)])
def either(request: pytest.FixtureRequest) -> Service:
    """The service over each store."""
    if request.param == "memory":
        return Service(repo=MemorySessions(), clock=TickingClock())
    return Service(repo=SqlSessions(request.getfixturevalue("db_sessions")), clock=TickingClock())


def old_derivation(actor: Actor, key: str) -> str:
    """The session ID a create by ``actor`` under ``key`` took before IDs were random."""
    return str(uuid5(NAMESPACE_URL, "review-session:" + service_module.scoped(actor, key)))


async def test_a_session_at_the_id_a_create_once_derived_does_not_block_it(either: Service) -> None:
    taken = old_derivation(OWNER, "k-taken")
    lone = (await either.create(OWNER, question(), "k-seed")).model_copy(update={"id": taken})
    await either.repo.append(lone, "elsewhere", "d", create=True)
    made = await either.create(OWNER, question(), "k-taken")
    assert made.id != taken
    assert made.members == {OWNER.id: "owner"}


async def test_a_create_whose_random_id_is_taken_is_its_own_conflict(
    either: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed = await either.create(OWNER, question(), "k-seed")
    monkeypatch.setattr(service_module, "uuid4", lambda: UUID(seed.id))
    with pytest.raises(CreateCollisionError, match="already taken"):
        await either.create(OWNER, question(), "k-unlucky")
    assert not isinstance(CreateCollisionError("x"), StaleVersionError)  # no reload advice
    monkeypatch.undo()
    made = await either.create(OWNER, question(), "k-unlucky")  # nothing was kept
    assert made.id != seed.id


async def test_an_import_at_a_create_s_old_derived_id_does_not_block_the_create(
    either: Service,
) -> None:
    driver = await built_museum(either)
    package = await either.export_package(OWNER, driver.sid)
    taken = old_derivation(EDITOR, "their-next-create")
    await either.import_package(READER, {**package, "id": taken}, "p")
    made = await either.create(EDITOR, question(), "their-next-create")
    assert made.id != taken
    assert made.members == {EDITOR.id: "owner"}


async def test_a_boolean_for_a_number_forks_a_published_session(service: Service) -> None:
    driver = await built_museum(service)
    await driver.do(OWNER, "patch_item", {"id": "task-kiosk", "custom": {"flag": 1}})
    await driver.do(OWNER, "publish")
    changed_type = await driver.do(
        OWNER, "patch_item", {"id": "task-kiosk", "custom": {"flag": True}}
    )
    assert changed_type.state == "draft"
    assert "custom" in changed_type.history[-1].changed["task-kiosk"]


async def test_a_create_retry_after_losing_access_reads_nothing(service: Service) -> None:
    created = await service.create(OWNER, question(), "mine")
    driver = Driver(service, created.id)
    await driver.do(OWNER, "member", {"id": EDITOR.id, "role": "owner"})
    await driver.do(EDITOR, "member", {"id": OWNER.id, "role": None})
    with pytest.raises(DeniedError):
        await service.create(OWNER, question(), "mine")


async def test_an_import_retry_after_losing_access_reads_nothing(service: Service) -> None:
    driver = await built_museum(service)
    package = await service.export_package(OWNER, driver.sid)
    copy = {**package, "id": "imported"}
    await service.import_package(READER, copy, "copy")
    imported = Driver(service, "imported")
    await imported.do(READER, "member", {"id": EDITOR.id, "role": "owner"})
    await imported.do(EDITOR, "member", {"id": READER.id, "role": None})
    with pytest.raises(DeniedError):
        await service.import_package(READER, copy, "copy")


async def test_blank_change_bullets_block_sign_off(service: Service) -> None:
    driver = await built_museum(service)
    await driver.do(OWNER, "patch_item", {"id": "task-record", "changes": [" ", ""]})
    published = await driver.do(OWNER, "publish")
    ready = await ReviewService(service).readiness(OWNER, driver.sid, len(published.revisions))
    assert any(b.kind == "quality" and b.item_id == "task-record" for b in ready.blockers)


async def test_earlier_versions_survive_a_round_trip(
    service: Service, db_sessions: async_sessionmaker[AsyncSession]
) -> None:
    driver = await built_museum(service)
    await note(service, driver, REVIEWER)
    await driver.do(OWNER, "patch_item", {"id": "task-kiosk", "title": "Kiosk, revised"})
    original = await service.get(OWNER, driver.sid)
    shared = original.history
    package = await service.export_package(OWNER, driver.sid)
    clean = Service(repo=SqlSessions(db_sessions), clock=TickingClock())
    imported = await clean.import_package(READER, {**package, "id": "copy"}, "copy")
    assert imported.version == len(shared) + 1
    for number, event in enumerate(shared, 1):
        source = await service.at_version(OWNER, driver.sid, event.version)
        restored = await clean.at_version(READER, "copy", number)
        assert restored.content == mark(source.content)
        assert (restored.state, restored.version) == (source.state, number)
        assert restored.members == {READER.id: "owner"}
        assert restored.feedback["events"] == []
        assert all(revision.imported for revision in restored.revisions)
        assert len(restored.revisions) == len(source.revisions)


@pytest.mark.parametrize(
    "past",
    [
        [],
        [{"version": 2}],
        [{"version": 1}, {"version": 1}],
        [{"version": 1, "state": "archived"}],
        [{"version": 1}, {"version": 99}],
    ],
)
async def test_packages_with_inconsistent_earlier_versions_are_rejected(
    service: Service, past: list[Data]
) -> None:
    driver = await team(service)
    package = await service.export_package(OWNER, driver.sid)
    kept = package["past"]
    assert isinstance(kept, list)
    base = kept[-1]
    assert isinstance(base, dict)
    broken: list[JsonValue] = [{**base, **entry} for entry in past]
    with pytest.raises(InvalidError, match="Invalid earlier versions"):
        await service.import_package(OWNER, {**package, "id": "bad", "past": broken}, "bad")
    assert await service.repo.read("bad") is None


def test_the_published_package_schema_is_current() -> None:
    """The committed JSON Schema is the importer's: regenerate it when ``Package`` changes."""
    schema = Package.model_json_schema()
    assert json.loads(SCHEMA.read_text()) == schema
