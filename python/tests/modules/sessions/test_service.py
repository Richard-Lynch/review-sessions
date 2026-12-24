"""Feedback, decision impact and sign-off, through the use-case port on a memory store.

One fictional trace runs through it: the east-wing audio guide, answered in round one, revised,
re-reviewed only where it changed, signed, and exported.
"""

import hashlib
import html
import json
import re
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path

import pytest
from pydantic import JsonValue, ValidationError

from review_sessions.modules.sessions.adapters.auth import TokenActors, UnauthenticatedError
from review_sessions.modules.sessions.adapters.gateway import (
    Gateway,
    problems,
    recovery_text,
)
from review_sessions.modules.sessions.application import decisions as decisions_module
from review_sessions.modules.sessions.application.decisions import (
    SignedCopy,
    compare,
    handover,
    history_page,
    impacts,
    layout,
    link_blockers,
    prose_layout,
    readiness,
    render_html,
    session_view,
)
from review_sessions.modules.sessions.application.feedback import (
    imported_feedback,
    load,
    page,
    public_feedback,
    store,
)
from review_sessions.modules.sessions.application.reviews import ReviewService
from review_sessions.modules.sessions.application.service import Service, scoped
from review_sessions.modules.sessions.domain.backlog import presence
from review_sessions.modules.sessions.domain.decisions import (
    MAX_VALUE,
    Change,
    Impacts,
    Readiness,
    Status,
    canonical,
    sha256,
)
from review_sessions.modules.sessions.domain.errors import DeniedError, InvalidError, UnknownError
from review_sessions.modules.sessions.domain.feedback import (
    ApprovedException,
    ExceptionRecord,
    Feedback,
    FeedbackInput,
    SignInput,
)
from review_sessions.modules.sessions.domain.links import followable_url
from review_sessions.modules.sessions.domain.models import (
    Actor,
    Card,
    Command,
    ConflictError,
    Content,
    CreateCollisionError,
    Data,
    Entry,
    Event,
    Item,
    RetryKeyReusedError,
    Role,
    Session,
)
from review_sessions.modules.sessions.ports.inbound import Target
from review_sessions.problem import ProblemError
from tests.conftest import NOW, SCHEME, authorization
from tests.modules.sessions.conftest import (
    AGENT,
    EDITOR,
    OUTSIDER,
    OWNER,
    READER,
    REVIEWER,
    TOKEN,
    guide,
)
from tests.modules.sessions.fakes import MemorySessions


class Flow:
    """Drives one session through the port, tracking its version."""

    def __init__(self, service: Service, session: Session) -> None:
        self.service = service
        self.session = session
        self.keys = 0

    def key(self) -> str:
        self.keys += 1
        return f"k{self.keys}"

    def target(self, key: str | None = None) -> Target:
        return Target(
            sid=self.session.id, version=self.session.version, retry_key=key or self.key()
        )

    async def change(self, action: str, data: dict[str, object] | None = None) -> Session:
        command = Command.model_validate({"action": action, "data": data or {}})
        self.session = await self.service.mutate(OWNER, self.target(), command)
        return self.session

    async def feedback(self, actor: Actor, key: str | None = None, **fields: object) -> Session:
        return await self.send(actor, fields, key)

    async def send(
        self, actor: Actor, fields: dict[str, object], key: str | None = None
    ) -> Session:
        request = FeedbackInput.model_validate(
            {
                "version": self.session.version,
                "retry_key": key or self.key(),
                "revision": len(self.session.revisions),
                **fields,
            }
        )

        target = Target(
            sid=self.session.id,
            version=request.version,
            retry_key=request.retry_key,
            notes_seq=request.notes_seq,
        )
        self.session = await ReviewService(self.service).record_feedback(actor, target, request)
        return self.session

    async def sign(self, actor: Actor, key: str | None = None, **fields: object) -> Session:
        request = SignInput.model_validate(
            {
                "version": self.session.version,
                "retry_key": key or self.key(),
                "revision": len(self.session.revisions),
                **fields,
            }
        )

        target = Target(sid=self.session.id, version=request.version, retry_key=request.retry_key)
        self.session = await ReviewService(self.service).sign(actor, target, request)
        return self.session

    async def revise(self, content: Content) -> Session:
        await self.change("revise")
        await self.change("replace", content.model_dump(mode="json"))
        return await self.change("publish")


@pytest.fixture
async def flow(service: Service) -> Flow:
    session = await service.create(OWNER, guide(), "create")
    driver = Flow(service, session)
    for member, role in ((REVIEWER, "reviewer"), (READER, "reader"), (AGENT, "editor")):
        await driver.change("member", {"id": member.id, "role": role})
    await driver.change("publish")
    return driver


def revised(**cards: dict[str, object]) -> Content:
    data = guide().model_dump(mode="json")
    for card in data["cards"]:
        card.update(cards.get(card["id"], {}))
    return Content.model_validate(data)


# Issue 5 · answers and anchored comments -------------------------------------------------------


@pytest.mark.anyio
async def test_choice_and_comment_are_one_write(flow: Flow) -> None:
    before = flow.session.version
    await flow.feedback(REVIEWER, item_id="Q2", choice="change", comment="Add the lift.")
    events = load(flow.session).events
    assert flow.session.version == before + 1
    assert [(e.seq, e.choice, e.comment) for e in events] == [
        (1, "change", None),
        (2, None, "Add the lift."),
    ]


@pytest.mark.anyio
async def test_a_failing_comment_saves_no_choice_either(flow: Flow) -> None:
    version = flow.session.version
    bad = {"start": 0, "end": 6, "quote": "stairs"}
    with pytest.raises(ConflictError, match="code points"):
        await flow.feedback(REVIEWER, item_id="Q2", choice="change", comment="x", anchor=bad)
    stored = await flow.service.get(OWNER, flow.session.id)
    assert (stored.version, load(stored).events) == (version, [])


@pytest.mark.anyio
async def test_an_identical_retry_has_one_effect_and_a_conflicting_one_is_refused(
    flow: Flow,
) -> None:
    version = flow.session.version
    first = await flow.feedback(REVIEWER, key="same", item_id="Q1", choice="accept")
    flow.session = flow.session.model_copy(update={"version": version})
    again = await flow.feedback(REVIEWER, key="same", item_id="Q1", choice="accept")
    assert again == first
    assert len(load(again).events) == 1
    flow.session = flow.session.model_copy(update={"version": version})
    with pytest.raises(ConflictError, match="different input"):
        await flow.feedback(REVIEWER, key="same", item_id="Q1", choice="defer")


@pytest.mark.anyio
async def test_a_stale_revision_is_refused_with_the_next_step(flow: Flow) -> None:
    await flow.revise(revised(Q1={"title": "Opening hours (winter)"}))
    with pytest.raises(ConflictError, match="respond to the latest revision"):
        await flow.feedback(REVIEWER, item_id="Q1", choice="accept", revision=1)


@pytest.mark.anyio
async def test_unicode_and_repeated_quotes_keep_their_exact_anchor(flow: Flow) -> None:
    body = guide().cards[1].body
    second = body.rindex("stairs")
    anchor = {"start": second, "end": second + 6, "quote": "stairs"}
    await flow.feedback(REVIEWER, item_id="Q2", comment="This flight has no rail.", anchor=anchor)
    emoji = guide().cards[0].body.index("🎧")
    await flow.feedback(
        REVIEWER,
        item_id="Q1",
        comment="Icon?",
        anchor={"start": emoji, "end": emoji + 1, "quote": "🎧"},
    )
    events = load(flow.session).events
    assert events[0].anchor is not None
    assert events[0].anchor.start == second != body.index("stairs")
    assert events[1].anchor is not None
    assert events[1].anchor.end - events[1].anchor.start == 1


@pytest.mark.anyio
async def test_changed_source_text_marks_the_anchor_stale_without_moving_it(flow: Flow) -> None:
    body = guide().cards[1].body
    start = body.rindex("stairs")
    anchor = {"start": start, "end": start + 6, "quote": "stairs"}
    await flow.feedback(REVIEWER, item_id="Q2", comment="Rail?", anchor=anchor)
    await flow.revise(revised(Q2={"body": "Take the lift, then the stairs again."}))
    (event,) = page(flow.session, REVIEWER).events
    assert event.anchor is not None
    assert (event.anchor.start, event.anchor.quote, event.anchor_status) == (
        start,
        "stairs",
        "stale",
    )


@pytest.mark.anyio
async def test_edit_and_archive_preserve_the_original(flow: Flow) -> None:
    await flow.feedback(REVIEWER, item_id="S1", comment="Typo in the notes.")
    cid = load(flow.session).events[0].comment_id
    await flow.feedback(REVIEWER, item_id="S1", action="edit", comment="Two typos.", comment_id=cid)
    await flow.feedback(REVIEWER, item_id="S1", action="archive", comment_id=cid)
    actions = [(e.action, e.comment, e.comment_id) for e in load(flow.session).events]
    assert actions == [
        ("add", "Typo in the notes.", cid),
        ("edit", "Two typos.", cid),
        ("archive", None, cid),
    ]
    with pytest.raises(InvalidError, match="archived"):
        await flow.feedback(REVIEWER, item_id="S1", action="edit", comment="x", comment_id=cid)


@pytest.mark.anyio
async def test_only_the_author_changes_a_comment(flow: Flow) -> None:
    await flow.feedback(REVIEWER, item_id="S1", comment="Mine.")
    cid = load(flow.session).events[0].comment_id
    with pytest.raises(UnknownError, match="your own"):
        await flow.feedback(
            OWNER, item_id="S1", action="edit", comment="Not yours.", comment_id=cid
        )


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("actor", "fields", "error"),
    [
        (AGENT, {"item_id": "Q1", "choice": "accept"}, DeniedError),
        (READER, {"item_id": "Q1", "comment": "Hi"}, DeniedError),
        (OUTSIDER, {"item_id": "Q1", "comment": "Hi"}, DeniedError),
        (REVIEWER, {"item_id": "nope", "comment": "Hi"}, UnknownError),
        (REVIEWER, {"item_id": "Q1"}, InvalidError),
        (REVIEWER, {"item_id": "Q1", "private": True}, InvalidError),
    ],
)
async def test_refusals(flow: Flow, actor: Actor, fields: dict[str, object], error: type) -> None:
    with pytest.raises(error):
        await flow.send(actor, fields)


@pytest.mark.anyio
async def test_an_agent_comment_cannot_pose_as_a_decision(flow: Flow) -> None:
    await flow.feedback(AGENT, item_id="Q1", comment="Recommend: accept.")
    assert impacts(flow.session).counts["unanswered"] == 2


@pytest.mark.anyio
async def test_a_second_reader_reads_every_change_once_by_cursor(flow: Flow) -> None:
    for text in ("one", "two", "three"):
        await flow.feedback(REVIEWER, item_id="S1", comment=text)
    seen: list[str] = []
    cursor = 0
    while True:
        result = page(flow.session, OWNER, cursor=cursor, limit=2)
        seen.extend(str(e.comment) for e in result.events)
        if result.next_cursor is None:
            break
        cursor = result.next_cursor
    await flow.feedback(REVIEWER, item_id="S1", comment="four")
    last = page(flow.session, OWNER, cursor=3)
    assert seen == ["one", "two", "three"]
    assert [e.comment for e in last.events] == ["four"]


@pytest.mark.anyio
async def test_events_cannot_leak_across_sessions(flow: Flow, service: Service) -> None:
    other = await service.create(OUTSIDER, guide(), "other")
    await flow.feedback(REVIEWER, item_id="S1", comment="Only here.")
    assert load(other).events == []
    with pytest.raises(DeniedError):
        await service.get(OUTSIDER, flow.session.id)


@pytest.mark.anyio
async def test_private_notes_are_absent_for_everyone_else(flow: Flow) -> None:
    await flow.feedback(REVIEWER, item_id="Q2", comment="Ask the curator first.", private=True)
    await flow.feedback(REVIEWER, item_id="Q1", comment="Shared note.")
    hidden = "curator"
    for actor in (OWNER, READER, AGENT):
        view = session_view(flow.session, actor).model_dump_json()
        assert hidden not in view
        assert page(flow.session, actor).events[0].seq == 1
        assert page(flow.session, actor, scope="private").events == []
        assert all(e.action != "note" for e in history_page(flow.session).events)
    assert hidden not in json.dumps(public_feedback(flow.session.feedback))
    assert hidden not in json.dumps(handover(flow.session))
    mine = page(flow.session, REVIEWER, scope="private").events
    assert [(e.seq, e.comment) for e in mine] == [(1, "Ask the curator first.")]


@pytest.mark.anyio
async def test_sharing_makes_a_separate_copy(flow: Flow) -> None:
    await flow.feedback(REVIEWER, item_id="Q2", comment="Worth sharing.", private=True)
    note = page(flow.session, REVIEWER, scope="private").events[0]
    await flow.feedback(
        REVIEWER, item_id="Q2", action="share", comment_id=note.comment_id, notes_seq=1
    )
    (shared,) = page(flow.session, OWNER).events
    assert shared.comment == "Worth sharing."
    assert shared.comment_id != note.comment_id
    assert not shared.private
    mine = page(flow.session, REVIEWER, scope="private").events
    assert [(e.action, e.comment_id) for e in mine] == [
        ("add", note.comment_id),
        ("share", note.comment_id),
    ]


@pytest.mark.anyio
async def test_discussion_anchors_to_a_backlog_item_by_local_id(flow: Flow) -> None:
    await flow.change("revise")
    await flow.change("add_item", {"id": "T1", "kind": "task", "title": "Record narration"})
    await flow.change("publish")
    await flow.feedback(
        REVIEWER,
        item_id="T1",
        comment="Which voice?",
        anchor={"field": "title", "start": 0, "end": 6, "quote": "Record"},
    )
    (event,) = page(flow.session, OWNER, item_id="T1").events
    assert (event.item_id, event.revision, event.anchor_status) == ("T1", 2, "exact")


# Issue 6 · decision impact ----------------------------------------------------------------------


async def answered(flow: Flow) -> None:
    await flow.feedback(REVIEWER, item_id="Q1", choice="accept")
    await flow.feedback(REVIEWER, item_id="Q2", choice="accept")


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("change", "status"),
    [
        ({"Q2": {"body": "Use the stairs,\n   then  the stairs again."}}, "current"),
        ({"Q2": {"recommendation": "Use the lift."}}, "needs_review"),
        ({"Q2": {"alternatives": ["Ramp"]}}, "needs_review"),
    ],
)
async def test_layout_is_not_material_but_options_are(
    flow: Flow, change: dict[str, dict[str, object]], status: str
) -> None:
    await answered(flow)
    await flow.revise(revised(**change))
    by_id = {i.item_id: i for i in impacts(flow.session).items}
    assert by_id["Q2"].status == status
    assert by_id["Q1"].status == "current"


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("after", "status"),
    [
        ("Run  `lift  --up`  first,\n   then wait.", "current"),
        ("Run `lift --up` first, then wait.", "needs_review"),  # inside a code span
        ("Run `lift  --up` first,  \nthen wait.", "needs_review"),  # a hard line break
        ("Run `lift  --up` first, then wait.\n\n        lift  --up", "needs_review"),
    ],
)
async def test_code_and_hard_breaks_are_material_for_impact_and_readiness(
    flow: Flow, after: str, status: str
) -> None:
    await flow.revise(revised(Q2={"body": "Run `lift  --up` first, then wait."}))
    await answered(flow)
    await flow.revise(revised(Q2={"body": after}))
    by_id = {i.item_id: i for i in impacts(flow.session).items}
    assert by_id["Q2"].status == status
    blocked = {b.item_id for b in readiness(flow.session).blockers}
    assert ("Q2" in blocked) is (status != "current")


@pytest.mark.anyio
async def test_evidence_changes_name_the_decision_and_why(flow: Flow) -> None:
    await answered(flow)
    content = revised()
    content.references[0].version = "2"
    content.references[1].version = "9"  # R2: cited by nothing
    await flow.revise(content)
    by_id = {i.item_id: i for i in impacts(flow.session).items}
    (change,) = by_id["Q2"].changes
    assert (change.record, change.field, change.before, change.after) == ("R1", "version", "1", "2")
    assert "Q2 relies on" in change.reason
    assert by_id["Q1"].status == "current"
    assert {c.record for c in impacts(flow.session).document_changes} == {"R1", "R2"}


@pytest.mark.anyio
async def test_removed_retired_new_unanswered_and_unknown_baseline(flow: Flow) -> None:
    await answered(flow)
    data = guide().model_dump(mode="json")
    data["cards"] = [data["cards"][0], {"id": "Q3", "kind": "question", "title": "Tickets"}]
    await flow.revise(Content.model_validate(data))
    by_id = {i.item_id: i.status for i in impacts(flow.session).items}
    assert by_id == {"Q1": "current", "Q3": "unanswered", "Q2": "retired"}
    lost = flow.session.model_copy(update={"revisions": flow.session.revisions[1:]})
    assert {i.item_id: i.status for i in impacts(lost).items}["Q1"] == "unresolved_baseline"


@pytest.mark.anyio
async def test_reconfirming_one_updates_only_it_and_counts_reconcile(flow: Flow) -> None:
    await answered(flow)
    await flow.revise(revised(Q1={"body": "Open 9 to 5."}, Q2={"title": "Lift route"}))
    assert impacts(flow.session).counts["needs_review"] == 2
    await flow.feedback(REVIEWER, item_id="Q1", choice="accept")
    state = impacts(flow.session)
    assert {i.item_id: i.status for i in state.items} == {"Q1": "current", "Q2": "needs_review"}
    for status, count in state.counts.items():
        assert len(impacts(flow.session, status=status).items) == count  # pyrefly: ignore[bad-argument-type] statuses are the Status literal
    assert impacts(flow.session, revision=1).counts["current"] == 2


@pytest.mark.anyio
async def test_reparenting_an_item_shows_old_parent_new_parent_and_child(flow: Flow) -> None:
    await flow.change("revise")
    for key in ("E1", "E2"):
        await flow.change("add_item", {"id": key, "kind": "epic", "title": key})
    await flow.change("add_item", {"id": "T1", "kind": "task", "title": "Narration"})
    await flow.change("link", {"id": "E1", "relation": "children", "target": "T1"})
    await flow.change("publish")
    await answered(flow)
    await flow.feedback(REVIEWER, item_id="T1", choice="accept")
    await flow.feedback(REVIEWER, item_id="E1", choice="accept")
    await flow.change("revise")
    await flow.change("link", {"id": "E2", "relation": "children", "target": "T1"})
    await flow.change("publish")
    by_id = {i.item_id: i for i in impacts(flow.session).items}
    moved = [c for c in by_id["T1"].changes if c.field == "parent"]
    assert [(c.record, c.before, c.after) for c in moved] == [("T1", "E1", "E2")]
    assert "T1 moved from parent E1 to E2" in moved[0].reason
    assert by_id["T1"].status == by_id["E1"].status == "needs_review"
    assert by_id["Q1"].status == "current"
    assert "E2" not in by_id


@pytest.mark.anyio
async def test_typed_metadata_and_task_changes_are_material(flow: Flow) -> None:
    await flow.change("revise")
    await flow.change(
        "add_item", {"id": "T1", "kind": "task", "title": "Narration", "body": "- [ ] Record"}
    )
    await flow.change("publish")
    await flow.feedback(REVIEWER, item_id="T1", choice="accept")
    await flow.change("revise")
    await flow.change("toggle_task", {"id": "T1", "index": 0})
    await flow.change("patch_item", {"id": "T1", "labels": ["audio"], "minutes": 30})
    await flow.change("publish")
    (impact,) = [i for i in impacts(flow.session).items if i.item_id == "T1"]
    assert {c.field for c in impact.changes} == {"body", "labels", "minutes"}


# Issue 7 · sign-off and handover ----------------------------------------------------------------


@pytest.mark.anyio
async def test_missing_answers_block_sign_off(flow: Flow) -> None:
    assert [b.item_id for b in readiness(flow.session).blockers] == ["Q1", "Q2"]
    with pytest.raises(InvalidError, match="Not ready to sign"):
        await flow.sign(REVIEWER)


@pytest.mark.anyio
async def test_stale_approvals_and_deferrals_block_until_excepted(flow: Flow) -> None:
    await flow.feedback(REVIEWER, item_id="Q1", choice="accept")
    await flow.feedback(REVIEWER, item_id="Q2", choice="defer")
    assert [(b.item_id, b.kind) for b in readiness(flow.session).blockers] == [("Q2", "deferred")]
    exception = {
        "item_id": "Q2",
        "owner": OWNER.id,
        "reason": "Lift survey due next month.",
        "date": "2026-02-01",
        "scope": "Step-free route only",
    }
    with pytest.raises(InvalidError, match="not a member"):
        await flow.sign(REVIEWER, exceptions=[exception | {"owner": "nobody"}])
    with pytest.raises(ValidationError):
        await flow.sign(REVIEWER, exceptions=[exception | {"reason": ""}])
    await flow.sign(REVIEWER, exceptions=[exception])
    (signature,) = load(flow.session).signatures
    assert signature.exceptions[0].approved_by == REVIEWER


@pytest.mark.anyio
async def test_only_humans_with_a_deciding_role_sign(flow: Flow) -> None:
    await answered(flow)
    for actor in (AGENT, READER):
        with pytest.raises(DeniedError):
            await flow.sign(actor)


@pytest.mark.anyio
async def test_replaying_a_sign_off_has_one_effect(flow: Flow) -> None:
    await answered(flow)
    version = flow.session.version
    first = await flow.sign(REVIEWER, key="sign")
    flow.session = flow.session.model_copy(update={"version": version})
    assert await flow.sign(REVIEWER, key="sign") == first
    with pytest.raises(ConflictError, match="already signed"):
        await flow.sign(REVIEWER)
    assert len(load(flow.session).signatures) == 1


def count_impacts(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Record each revision ``decisions.impacts`` is computed for."""
    calls: list[int] = []
    real = decisions_module.impacts

    def counted(
        session: Session, revision: int | None = None, status: Status | None = None
    ) -> Impacts:
        calls.append(revision or 0)
        return real(session, revision, status)

    monkeypatch.setattr(decisions_module, "impacts", counted)
    return calls


@pytest.mark.anyio
async def test_a_sign_off_computes_impacts_once(
    flow: Flow, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Blockers, readiness, the manifest and the frozen record share one computation."""
    await answered(flow)
    calls = count_impacts(monkeypatch)
    await flow.sign(REVIEWER)
    assert calls == [1]


@pytest.mark.anyio
async def test_a_handover_computes_impacts_once(
    flow: Flow, monkeypatch: pytest.MonkeyPatch
) -> None:
    await answered(flow)
    calls = count_impacts(monkeypatch)
    handover(flow.session)
    assert calls == [1]


@pytest.mark.anyio
async def test_a_newer_revision_inherits_no_sign_off(flow: Flow) -> None:
    await answered(flow)
    await flow.sign(REVIEWER)
    old = handover(flow.session, 1)
    await flow.revise(revised(S1={"body": "New layout notes."}))
    assert readiness(flow.session).signed is False
    assert handover(flow.session, 2)["signatures"] == []
    assert handover(flow.session, 1) == old


@pytest.mark.anyio
async def test_unsigned_draft_changes_never_reach_the_handover(flow: Flow) -> None:
    await flow.change("revise")
    await flow.change("replace", revised(Q1={"title": "Draft-only title"}).model_dump(mode="json"))
    assert "Draft-only title" not in json.dumps(handover(flow.session, 1))


# U+FF5A sorts before U+1F3A7 by code point but after it by UTF-16 code unit (0xD83C).
CANONICAL_VECTOR: dict[str, JsonValue] = {
    "€": 1,
    "🎧": [1.0, 0.5, 1e21, 1e20, 1e-7, 0.000001, -0.0, 123456789.125, 5e-324, -2.5],
    "\uff5a": {"big": 9007199254740991, "text": 'tab\t "q" \\ \u001f é'},
}


def test_the_extended_digest_vector() -> None:
    """Shared with other clients: RFC 8785 keys (UTF-16 order) and ES numbers."""
    expected = (
        '{"€":1,"🎧":[1,0.5,1e+21,100000000000000000000,1e-7,0.000001,0,123456789.125,'
        '5e-324,-2.5],"\uff5a":{"big":9007199254740991,"text":"tab\\t \\"q\\" \\\\ \\u001f é"}}'
    )
    assert canonical(CANONICAL_VECTOR) == expected
    assert sha256(CANONICAL_VECTOR) == "sha256:" + hashlib.sha256(expected.encode()).hexdigest()
    # Pinned from an independent run in Node (JSON.stringify, keys by default .sort()).
    node = "sha256:7edff5f3851db6bb0169c762f6092c3b73a7517883cd88ca84e713f4e48a3203"
    assert sha256(CANONICAL_VECTOR) == node


# Published for other clients: docs/examples/digest-vectors.json, parsed as any client parses it.
VECTORS = Path(__file__).parents[4] / "docs" / "examples" / "digest-vectors.json"


def test_the_published_digest_vectors_are_the_ones_this_server_computes() -> None:
    """Each published input gives exactly its canonical text and digest here, and they are the
    vectors above, so the file a second client runs cannot drift from the server."""
    published = json.loads(VECTORS.read_text(encoding="utf-8"))
    vectors = {v["name"]: v for v in published["vectors"]}
    assert set(vectors) == {"basic", "extended"}
    for vector in vectors.values():
        assert canonical(vector["input"]) == vector["canonical"]
        assert sha256(vector["input"]) == vector["digest"]
    assert canonical(vectors["extended"]["input"]) == canonical(CANONICAL_VECTOR)
    assert vectors["basic"]["digest"] == (
        "sha256:287addffff333852a89ed85ac532c88ed94708a69174f52dee69fac61596b46d"
    )


@pytest.mark.parametrize("value", [2**53, -(2**53), float("nan"), float("inf"), {1: "x"}])
def test_what_no_client_can_reproduce_is_refused(value: object) -> None:
    with pytest.raises(InvalidError):
        canonical(value)


def test_the_digest_test_vector() -> None:
    """Shared with other clients: canonical JSON (sorted keys, no spaces, raw UTF-8), SHA-256."""
    vector = {"b": [1, "é"], "a": {"z": None, "y": "🎧"}}
    assert canonical(vector) == '{"a":{"y":"🎧","z":null},"b":[1,"é"]}'
    assert (
        sha256(vector) == "sha256:287addffff333852a89ed85ac532c88ed94708a69174f52dee69fac61596b46d"
    )


@pytest.mark.anyio
async def test_the_manifest_binds_records_edges_and_decisions(flow: Flow) -> None:
    await answered(flow)
    await flow.sign(REVIEWER)
    (signature,) = load(flow.session).signatures
    assert signature.digest == sha256(signature.manifest)
    manifest = json.loads(json.dumps(signature.manifest))
    assert [r["id"] for r in manifest["records"]] == ["Q1", "Q2", "R1", "R2", "S1"]
    assert manifest["relationships"] == [{"edge": "evidence", "from": "Q2", "to": "R1"}]
    assert {d["item_id"]: d["status"] for d in manifest["decisions"]} == {
        "Q1": "current",
        "Q2": "current",
    }


INERT_TAGS = {"html", "head", "meta", "title", "style", "body", "h1", "h2", "p", "strong"} | {
    "table",
    "tr",
    "th",
    "td",
    "ul",
    "li",
    "pre",
}


class Tags(HTMLParser):
    """Every element and attribute name in a page."""

    def __init__(self) -> None:
        super().__init__()
        self.seen: set[str] = set()
        self.attributes: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.seen.add(tag)
        self.attributes.update(name for name, _ in attrs)


HOSTILE = (
    '<script>alert("x")</script><a href="javascript:alert(1)">go</a><img src=https://x.invalid/a>'
)


@pytest.mark.anyio
async def test_offline_html_is_inert_and_agrees_with_json(flow: Flow) -> None:
    await flow.feedback(REVIEWER, item_id="Q1", choice="accept", comment=HOSTILE)
    await flow.feedback(REVIEWER, item_id="Q2", choice="accept")
    await flow.sign(REVIEWER)
    snapshot = handover(flow.session)
    page_html = render_html(snapshot)
    tags = Tags()
    tags.feed(page_html)
    assert tags.seen <= INERT_TAGS
    assert tags.attributes <= {"lang", "charset", "http-equiv", "content", "name"}
    assert "default-src 'none'" in page_html
    assert "Read-only offline copy" in page_html
    pre = re.search(r"<pre>(.*)</pre>", page_html, re.DOTALL)
    assert pre is not None
    assert json.loads(html.unescape(pre.group(1))) == snapshot


def test_token_lookup_ignores_everything_but_the_bearer_token() -> None:
    secret = TOKEN[OWNER.id]
    tokens = TokenActors({secret: OWNER})
    assert tokens.actor([authorization(secret)]) == OWNER
    assert tokens.actor([authorization(f" {secret} ", scheme=SCHEME.lower())]) == OWNER
    wrong_scheme = authorization("abc", scheme="Basic")
    for bad in ("", wrong_scheme, SCHEME, authorization("nope"), secret):
        with pytest.raises(UnauthenticatedError):
            tokens.actor([bad])
    with pytest.raises(UnauthenticatedError):
        tokens.actor([])
    with pytest.raises(ValueError, match="required"):  # startup configuration, not a request
        TokenActors({})


def test_the_gateway_needs_both_ports_and_tokens(service: Service) -> None:
    gateway = Gateway(service, ReviewService(service), TokenActors({TOKEN[OWNER.id]: OWNER}))
    assert gateway.actor([authorization(TOKEN[OWNER.id])]) == OWNER


@pytest.mark.anyio
async def test_clock_time_stamps_events(flow: Flow) -> None:
    assert flow.session.history[-1].at == NOW


@pytest.mark.anyio
async def test_note_writes_leave_no_trace_in_shared_history_or_version(flow: Flow) -> None:
    """A note-only write has no history event and no version bump, for anyone."""
    await flow.feedback(REVIEWER, item_id="S1", comment="Shared remark.")
    before = (flow.session.version, len(flow.session.history))
    await flow.feedback(REVIEWER, item_id="S1", comment="My draft.", private=True)
    (note,) = page(flow.session, REVIEWER, scope="private").events
    await flow.feedback(
        REVIEWER,
        item_id="S1",
        action="edit",
        comment="Draft 2.",
        comment_id=note.comment_id,
        notes_seq=1,
    )
    await flow.feedback(
        REVIEWER, item_id="S1", action="archive", comment_id=note.comment_id, notes_seq=2
    )
    assert (flow.session.version, len(flow.session.history)) == before
    assert await session_history(flow, REVIEWER) == await session_history(flow, OWNER)
    assert all(e.action == "feedback" for e in (await session_history(flow, OWNER))[-1:])


@pytest.mark.anyio
@pytest.mark.parametrize(
    "change", [{"action": "share"}, {"action": "edit", "comment": "Again."}, {"action": "archive"}]
)
async def test_a_note_change_reads_notes_seq_from_the_target_alone(
    flow: Flow, change: dict[str, object]
) -> None:
    """One source at the port: the write's target carries notes_seq, the feedback input none."""
    await flow.feedback(REVIEWER, item_id="S1", comment="My draft.", private=True)
    (note,) = page(flow.session, REVIEWER, scope="private").events
    request = FeedbackInput.model_validate(
        {
            "version": flow.session.version,
            "retry_key": "one-source",
            "revision": len(flow.session.revisions),
            "item_id": "S1",
            "comment_id": note.comment_id,
            **change,
        }
    )
    assert request.notes_seq is None
    target = Target(
        sid=flow.session.id, version=request.version, retry_key=request.retry_key, notes_seq=1
    )
    written = await ReviewService(flow.service).record_feedback(REVIEWER, target, request)
    actions = [e.action for e in page(written, REVIEWER, scope="private").events]
    assert actions == ["add", change["action"]]


@pytest.mark.anyio
async def test_editing_a_note_needs_the_notes_seq_you_read(flow: Flow) -> None:
    await flow.feedback(REVIEWER, item_id="S1", comment="My draft.", private=True)
    (note,) = page(flow.session, REVIEWER, scope="private").events
    edit = {"item_id": "S1", "action": "edit", "comment": "Again.", "comment_id": note.comment_id}
    with pytest.raises(InvalidError, match="needs notes_seq"):
        await flow.feedback(REVIEWER, **edit)
    with pytest.raises(ConflictError, match="private notes changed"):
        await flow.feedback(REVIEWER, **edit, notes_seq=0)  # stale: one event exists
    await flow.feedback(REVIEWER, **edit, notes_seq=1)
    assert [e.comment for e in page(flow.session, REVIEWER, scope="private").events] == [
        "My draft.",
        "Again.",
    ]


@pytest.mark.anyio
async def test_a_notes_changed_write_commits_under_the_same_key_with_the_notes_seq_read(
    flow: Flow,
) -> None:
    """The notes-changed recovery: re-read the notes, then the same key with the new notes_seq."""
    await flow.feedback(REVIEWER, item_id="S1", comment="My draft.", private=True)
    (note,) = page(flow.session, REVIEWER, scope="private").events
    edit = {"item_id": "S1", "action": "edit", "comment": "Again.", "comment_id": note.comment_id}
    with pytest.raises(ConflictError, match="private notes changed"):
        await flow.feedback(REVIEWER, key="edit", **edit, notes_seq=0)
    await flow.feedback(REVIEWER, key="edit", **edit, notes_seq=1)
    assert [e.comment for e in page(flow.session, REVIEWER, scope="private").events] == [
        "My draft.",
        "Again.",
    ]


@pytest.mark.anyio
@pytest.mark.parametrize(
    "change",
    [
        {"action": "edit", "comment": "Later."},
        {"action": "archive"},
        {"action": "share"},
    ],
)
async def test_a_shared_note_cannot_change_again(flow: Flow, change: dict[str, object]) -> None:
    """Once shared, the note is frozen; its shared copy is the comment to change."""
    await flow.feedback(REVIEWER, item_id="S1", comment="Worth sharing.", private=True)
    (note,) = page(flow.session, REVIEWER, scope="private").events
    await flow.feedback(
        REVIEWER, item_id="S1", action="share", comment_id=note.comment_id, notes_seq=1
    )
    with pytest.raises(InvalidError, match="is shared; change its shared copy"):
        await flow.send(
            REVIEWER, {"item_id": "S1", "comment_id": note.comment_id, "notes_seq": 2, **change}
        )


@pytest.mark.anyio
async def test_a_share_publishes_only_the_text_its_author_saw(flow: Flow) -> None:
    await flow.feedback(REVIEWER, item_id="S1", comment="First take.", private=True)
    (note,) = page(flow.session, REVIEWER, scope="private").events
    share: dict[str, object] = {"item_id": "S1", "action": "share", "comment_id": note.comment_id}
    with pytest.raises(InvalidError, match="Sharing a note needs notes_seq"):
        await flow.send(REVIEWER, share)
    edit = {"action": "edit", "comment": "Second take.", "notes_seq": 1}
    await flow.send(REVIEWER, {**share, **edit})  # on another device, say
    with pytest.raises(ConflictError, match="Your private notes changed"):
        await flow.send(REVIEWER, {**share, "notes_seq": 1})
    assert page(flow.session, OWNER).events == []


@pytest.mark.anyio
async def test_another_members_note_id_answers_like_an_unknown_id(flow: Flow) -> None:
    """No error tells another member that a note exists."""
    await flow.feedback(REVIEWER, item_id="S1", comment="Mine alone.", private=True)
    (note,) = page(flow.session, REVIEWER, scope="private").events
    answers = []
    assert note.comment_id is not None
    for comment_id in (note.comment_id, "no-such-comment"):
        with pytest.raises(UnknownError) as refused:
            await flow.feedback(
                OWNER, item_id="S1", action="archive", comment_id=comment_id, notes_seq=0
            )
        answers.append((type(refused.value), str(refused.value).replace(comment_id, "<id>")))
    assert answers[0] == answers[1]


async def session_history(flow: Flow, actor: Actor) -> list[Event]:
    """The session's history as ``actor`` reads it through the service."""
    page_ = await ReviewService(flow.service).history(actor, flow.session.id, 0, 200)
    return page_.events


@pytest.mark.anyio
async def test_a_choice_beside_a_private_note_stays_in_shared_history(flow: Flow) -> None:
    await flow.feedback(REVIEWER, item_id="Q1", choice="accept", comment="Mine.", private=True)
    assert [e.action for e in await session_history(flow, OWNER)][-1] == "feedback"
    assert [e.choice for e in load(flow.session).events] == ["accept"]


def test_big_values_in_a_change_are_clipped_and_flagged() -> None:
    change = Change(
        record="R1", field="body", before="a" * 5_000, after={"k": "b" * 5_000}, reason="r"
    )
    assert change.truncated
    assert isinstance(change.before, str)
    assert len(change.before) == MAX_VALUE + 1
    small = Change(record="R1", field="body", before="a", after=None, reason="r")
    assert not small.truncated
    assert small.before == "a"


# Review round 1 ------------------------------------------------------------------------------


@pytest.mark.anyio
async def test_a_requested_change_blocks_sign_off_until_resolved(flow: Flow) -> None:
    await flow.feedback(REVIEWER, item_id="Q1", choice="change", comment="Shorter hours.")
    await flow.feedback(REVIEWER, item_id="Q2", choice="accept")
    state = readiness(flow.session)
    assert [(b.item_id, b.kind) for b in state.blockers] == [("Q1", "open")]
    with pytest.raises(InvalidError, match="requested change"):
        await flow.sign(REVIEWER)
    await flow.feedback(REVIEWER, item_id="Q1", choice="accept")
    assert readiness(flow.session).ready


def test_unfollowable_links_block_sign_off_until_fixed() -> None:
    task = Item(id="T9", kind="task", title="Check the lift", external=["tracker-123"])
    content = guide().model_copy(update={"items": [task]})
    found = list(link_blockers(content))
    assert [(b.item_id, b.kind) for b in found] == [("T9", "link")]
    assert "tracker-123" in found[0].reason
    old = Item(id="T8", kind="task", title="Old", archived=True)
    task = task.model_copy(update={"external": ["https://example.org/lift"], "related": ["T8"]})
    found = list(link_blockers(content.model_copy(update={"items": [task, old]})))
    assert [(b.item_id, b.kind) for b in found] == [("T9", "link")]
    assert "archived T8" in found[0].reason
    task = task.model_copy(update={"related": []})
    assert not list(link_blockers(content.model_copy(update={"items": [task, old]})))


@pytest.mark.parametrize(
    ("before", "after", "same"),
    [
        ("Use the stairs,\n   then  the stairs.", "Use the stairs, then the stairs.", True),
        ("One.\n\n\n\nTwo.  ", "One.\n\nTwo.", True),
        ("```\n    indented()\n```", "```\nindented()\n```", False),
        ("- one\n- two", "- one - two", False),
        ("    code line", "code line", False),
        ("# Heading\ntext", "# Heading text", False),
        # Code keeps its spaces, wherever it is.
        ("    code   line", "    code line", False),
        ("- item\n\n        x  =  1", "- item\n\n        x = 1", False),
        ("Run `a  b` now.", "Run `a b` now.", False),
        ("Run  `a  b`  now.", "Run `a  b` now.", True),
        ("- run ``a ` b``  now", "- run ``a ` b`` now", True),
        ("| `x  y` |  z |", "| `x y` | z |", False),
        ("An `open  span", "An `open span", False),
        # A hard line break is not a soft one; at a paragraph's end, spaces vanish.
        ("one  \ntwo", "one\ntwo", False),
        ("one   \ntwo", "one\\\ntwo", True),
        ("one\n  two  ", "one two", True),
        ("one\\", "one", False),
        ("- one  \n- two", "- one\n- two", False),
        # No parser differential may hide a change.
        ("Type \\` then `a  b` or \\`.", "Type \\` then `a b` or \\`.", False),
        (">     x  =  1", ">     x = 1", False),
        ("-     x  =  1", "-     x = 1", False),
        ("> -      x  =  1", "> -      x = 1", False),
        ("1.      x  =  1", "1.      x = 1", False),
        ("\t\tx = 1", "\t    x = 1", False),
        ("Run `a\tb` now.", "Run `a    b` now.", False),
        ("Run  a\tb  now.", "Run a b now.", True),
        ("<pre>\n  a  b\n</pre>", "<pre>\n  a b\n</pre>", False),
        ("1) one\n2) two", "1) one 2) two", False),
        ("Title\n=====", "Title =====", False),
        (
            "[a]: https://example.org/a\n[b]: https://example.org/b",
            "[a]: https://example.org/a [b]: https://example.org/b",
            False,
        ),
        ("> quoted  text", "> quoted text", True),
        ("a | b\n--|--\n1 | 2", "a | b --|-- 1 | 2", False),  # a table without outer pipes
        ("Fare\n:--|--:\nlift", "Fare :--|--: lift", False),
        ("Term\n: a definition", "Term : a definition", False),
        ("**bold**  text\nmore", "**bold** text more", False),
        # A paragraph indented under a list item stays in it; unindented, it leaves the list.
        ("- item\n\n  continuation", "- item\n\ncontinuation", False),
        ("- item\n\n  more  text", "- item\n\n  more text", True),
        ("> a\n\n > b", "> a\n\n> b", False),  # indentation could place it in a list item
        ("1. a\n\n   b", "1. a\n\nb", False),
        # Blank lines inside indented code are its content.
        ("    a\n\n\n    b", "    a\n\n    b", False),
        ("    a\n      \n    b", "    a\n\n    b", False),
        ("-     a\n\n\n      b", "-     a\n\n      b", False),
        ("Para one.\n\n\n\nPara two.", "Para one.\n\nPara two.", True),
    ],
)
def test_only_cosmetic_prose_layout_is_ignored(before: str, after: str, same: bool) -> None:
    assert (prose_layout(before) == prose_layout(after)) is same


def test_typed_fields_compare_exactly() -> None:
    assert layout("labels", ["a  b"]) != layout("labels", ["a b"])
    assert layout("custom", {"k": "a  b"}) != layout("custom", {"k": "a b"})
    assert layout("body", "a  b") == layout("body", "a b")


@pytest.mark.anyio
async def test_readiness_of_a_signed_revision_applies_its_recorded_exceptions(flow: Flow) -> None:
    await flow.feedback(REVIEWER, item_id="Q1", choice="accept")
    await flow.feedback(REVIEWER, item_id="Q2", choice="defer")
    exception = {
        "item_id": "Q2",
        "owner": OWNER.id,
        "reason": "Lift survey due next month.",
        "date": "2026-02-01",
        "scope": "Step-free route only",
    }
    await flow.sign(REVIEWER, exceptions=[exception])
    state = readiness(flow.session)
    assert (state.signed, state.ready, state.counts.excepted) == (True, True, 1)
    exported = Readiness.model_validate(handover(flow.session)["readiness"])
    assert exported.ready


DEFER_Q2 = {
    "item_id": "Q2",
    "owner": OWNER.id,
    "reason": "Lift survey due next month.",
    "date": "2026-02-01",
    "scope": "Step-free route only",
}


@pytest.mark.anyio
async def test_a_signed_revision_keeps_its_decisions_and_exports_them_as_signed(
    flow: Flow,
) -> None:
    await answered(flow)
    await flow.sign(REVIEWER)
    signed = handover(flow.session)
    with pytest.raises(ConflictError, match="is signed"):
        await flow.feedback(REVIEWER, item_id="Q1", choice="change")
    await flow.feedback(REVIEWER, item_id="Q1", comment="A note after signing.")
    later = handover(flow.session)
    for key in ("decisions", "readiness", "discussion", "manifest", "manifest_digest"):
        assert later[key] == signed[key], key
    assert "A note after signing." not in json.dumps(later)
    assert "A note after signing." in session_view(flow.session, OWNER).model_dump_json()


@pytest.mark.anyio
async def test_the_manifest_binds_every_field_and_the_content_order(flow: Flow) -> None:
    await answered(flow)
    await flow.sign(REVIEWER)
    (signature,) = load(flow.session).signatures
    scope = json.loads(json.dumps(signature.manifest))
    content = flow.session.revisions[-1].content
    assert scope["order"] == {
        "cards": [c.id for c in content.cards],
        "references": [r.id for r in content.references],
        "items": [i.id for i in content.items],
    }
    assert scope["content_digest"] == sha256(content.model_dump(mode="json"))
    by_id = {row["id"]: row for row in scope["records"]}
    assert by_id["Q2"]["record"] == content.cards[1].model_dump(mode="json")
    assert by_id["Q2"]["digest"] == sha256(by_id["Q2"]["record"])


@pytest.mark.anyio
async def test_each_signer_exports_a_verifiable_manifest_and_names_their_own_exceptions(
    flow: Flow, service: Service
) -> None:
    second = Actor(id="ada.owner", kind="human")
    await flow.feedback(REVIEWER, item_id="Q1", choice="accept")
    await flow.feedback(REVIEWER, item_id="Q2", choice="defer")
    await flow.sign(REVIEWER, exceptions=[DEFER_Q2])
    target = Target(sid=flow.session.id, version=flow.session.version, retry_key="role")
    command = Command(action="member", data={"id": READER.id, "role": "reviewer"})
    flow.session = await service.mutate(second, target, command)
    with pytest.raises(InvalidError, match="Not ready to sign"):
        await flow.sign(READER)  # an earlier signer's exception is not theirs to rely on
    await flow.sign(READER, exceptions=[DEFER_Q2 | {"reason": "Survey booked."}])
    copies = [SignedCopy.model_validate(c) for c in handover(flow.session)["signatures"]]  # pyrefly: ignore[not-iterable] JSON
    assert len(copies) == 2
    for copy in copies:
        assert copy.digest == sha256(copy.manifest)
    reasons = [c.exceptions[0].reason for c in copies]
    assert reasons == ["Lift survey due next month.", "Survey booked."]


@pytest.mark.anyio
@pytest.mark.parametrize("signer", [OWNER, READER, AGENT])
async def test_only_a_human_reviewer_signs(flow: Flow, signer: Actor) -> None:
    await answered(flow)
    with pytest.raises(DeniedError):
        await flow.sign(signer)
    await flow.sign(REVIEWER)


@pytest.mark.anyio
async def test_missing_quality_blocks_sign_off_until_an_owned_exception(flow: Flow) -> None:
    await flow.change("revise")
    await flow.change("add_item", {"id": "T1", "kind": "task", "title": "Check the lift"})
    await flow.change("publish")
    await answered(flow)
    await flow.feedback(REVIEWER, item_id="T1", choice="accept")
    blocked = readiness(flow.session)
    assert [(b.item_id, b.kind) for b in blocked.blockers] == [("T1", "quality")]
    with pytest.raises(InvalidError, match="quality evidence"):
        await flow.sign(REVIEWER)
    gap = DEFER_Q2 | {"item_id": "T1", "reason": "Estimates come next sprint."}
    await flow.sign(REVIEWER, exceptions=[gap])
    (signature,) = load(flow.session).signatures
    scope = json.loads(json.dumps(signature.manifest))
    assert [e["item_id"] for e in scope["exceptions"]] == ["T1"]
    (recorded,) = readiness(flow.session).exceptions  # what the excepted count covers
    assert (recorded.item_id, recorded.reason) == ("T1", "Estimates come next sprint.")
    assert readiness(flow.session).counts.excepted == 1


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("````\n```\n  x\n````", "````\n```\nx\n````"),
        ("~~~\n\tx\n~~~", "~~~\nx\n~~~"),
        ("```py\n  a\n```", "```py\na\n```"),
        ("```\na\n\n\nb\n```", "```\na\n\nb\n```"),
        ("- item\n\n  ```\n  x  y\n  ```", "- item\n\n  ```\n  x y\n  ```"),
        ("Use ```a  b``` inline.", "Use ```a b``` inline."),
    ],
)
def test_code_inside_any_fence_compares_exactly(before: str, after: str) -> None:
    assert prose_layout(before) != prose_layout(after)


def test_a_card_citing_an_archived_record_is_blocked() -> None:
    old = Item(id="T8", kind="task", title="Old", archived=True)
    card = Card(id="Q9", title="Uses T8?", depends_on=["T8"])
    content = guide().model_copy(update={"items": [old], "cards": [card]})
    found = [(b.item_id, b.kind) for b in link_blockers(content) if "archived" in b.reason]
    assert found == [("Q9", "link")]


async def shared_stream(flow: Flow) -> list[JsonValue]:
    await flow.feedback(REVIEWER, item_id="Q1", choice="accept", comment="Fine.")
    quote = "Use the stairs"
    anchor = {"field": "body", "start": 0, "end": len(quote), "quote": quote}
    await flow.feedback(REVIEWER, item_id="Q2", comment="Which stairs?", anchor=anchor)
    cid = load(flow.session).events[-1].comment_id
    await flow.feedback(
        REVIEWER, item_id="Q2", action="edit", comment="Which ones?", comment_id=cid
    )
    events = public_feedback(flow.session.feedback)["events"]
    assert isinstance(events, list)
    return list(events)


@pytest.mark.anyio
async def test_a_whole_shared_stream_imports_as_inert_provenance(flow: Flow) -> None:
    events = await shared_stream(flow)
    revisions = {1: flow.session.revisions[0].content}
    imported = Feedback.model_validate(imported_feedback({"events": events}, revisions=revisions))
    assert [e.seq for e in imported.events] == [1, 2, 3, 4]
    assert all(e.imported for e in imported.events)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("position", "change", "message"),
    [
        (0, {"seq": 100}, "run 1..n"),
        (1, {"id": "same"}, "repeats event id"),
        (0, {"revision": 9}, "does not hold"),
        (0, {"item_id": "Q9"}, "not in revision"),
        (2, {"anchor": {"field": "body", "start": 0, "end": 3, "quote": "Use"}}, None),
        (2, {"anchor": {"field": "body", "start": 1, "end": 4, "quote": "Use"}}, "anchor"),
        (1, {"private": True}, "private"),
        (3, {"actor": {"id": OWNER.id, "kind": "human"}}, "before its author"),
        (2, {"comment_id": "elsewhere"}, "out of order"),
        (2, {"comment_id": None}, "without a comment_id"),
        (3, {"action": "share"}, "share"),
        (3, {"action": "edit", "comment_id": None}, "without a comment_id"),
    ],
)
async def test_a_broken_stream_is_refused_whole(
    flow: Flow, position: int, change: dict[str, object], message: str | None
) -> None:
    events = json.loads(json.dumps(await shared_stream(flow)))  # plain JSON to tamper with
    if change.get("id") == "same":
        change = {"id": events[0]["id"]}
    events[position] = {**events[position], **change}
    revisions = {1: flow.session.revisions[0].content}
    if message is None:
        imported_feedback({"events": events}, revisions=revisions)
        return
    with pytest.raises(InvalidError, match=message):
        imported_feedback({"events": events}, revisions=revisions)


@pytest.mark.anyio
async def test_an_edit_after_an_archive_is_refused_on_import(flow: Flow) -> None:
    events = json.loads(json.dumps(await shared_stream(flow)))
    archive = {**events[3], "id": "archive-1", "seq": 5, "action": "archive", "comment": None}
    late = {**events[3], "id": "late-1", "seq": 6}
    revisions = {1: flow.session.revisions[0].content}
    with pytest.raises(InvalidError, match="after it was archived"):
        imported_feedback({"events": [*events, archive, late]}, revisions=revisions)


@pytest.mark.parametrize(
    ("error", "status"),
    [(DeniedError("no"), 403), (UnknownError("gone"), 404), (InvalidError("bad"), 422)],
)
def test_the_gateway_translates_the_domain_errors(error: Exception, status: int) -> None:
    with pytest.raises(ProblemError) as raised, problems():
        raise error
    assert raised.value.status == status


@pytest.mark.anyio
async def test_resuming_after_the_last_page_reads_only_what_is_new(flow: Flow) -> None:
    """next_cursor is null at the end; the last seq (or offset) is the resume point."""
    for text in ("One.", "Two.", "Three."):
        await flow.feedback(REVIEWER, item_id="S1", comment=text)
    first = page(flow.session, OWNER, cursor=0, limit=2)
    assert first.next_cursor is not None
    rest = page(flow.session, OWNER, cursor=first.next_cursor, limit=2)
    assert rest.next_cursor is None
    resume = rest.events[-1].seq
    await flow.feedback(REVIEWER, item_id="S1", comment="Four.")
    assert [e.comment for e in page(flow.session, OWNER, cursor=resume).events] == ["Four."]
    seen = history_page(flow.session, cursor=0, limit=200)
    assert seen.next_cursor is None
    offset = len(seen.events)
    await flow.feedback(REVIEWER, item_id="S1", comment="Five.")
    assert len(history_page(flow.session, cursor=offset).events) == 1


@pytest.mark.anyio
async def test_a_handover_exports_the_digest_as_signed(flow: Flow) -> None:
    """A stored digest is exported as signed, never recomputed under the current rules."""
    await flow.feedback(REVIEWER, item_id="Q1", choice="accept")
    await flow.feedback(REVIEWER, item_id="Q2", choice="defer")
    await flow.sign(REVIEWER, exceptions=[DEFER_Q2])
    feedback = load(flow.session)
    old = {"format": "review-manifest/1", "score": 1.0, "\uff5a": 1, "🎧": 2}
    digest = "sha256:" + hashlib.sha256(json.dumps(old, sort_keys=True).encode()).hexdigest()
    signature = feedback.signatures[-1].model_copy(update={"manifest": old, "digest": digest})
    session = flow.session.model_copy(deep=True)
    store(session, feedback.model_copy(update={"signatures": [signature]}))
    exported = handover(session, 1)
    assert (exported["manifest"], exported["manifest_digest"]) == (old, digest)


@pytest.mark.anyio
async def test_an_unsignable_revision_still_exports(flow: Flow) -> None:
    """A value no client could verify blocks signing, never the handover export."""
    big: dict[str, object] = {"id": "T9", "kind": "task", "custom": {"visitors": 2**60}}
    await flow.change("revise")
    await flow.change("add_item", big)
    await flow.change("publish")
    exported = handover(flow.session, 2)
    assert exported["manifest"] is None
    assert exported["manifest_digest"] is None
    omissions = exported["omissions"]
    assert isinstance(omissions, list)
    assert any("cannot be signed" in str(line) for line in omissions)


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ({"flag": 1}, {"flag": True}),
        ({"flag": 0}, {"flag": False}),
        ({"n": {"deep": [1, True]}}, {"n": {"deep": [True, 1]}}),
        ({"n": [1]}, {"n": [True]}),
        ({"n": "1"}, {"n": 1}),
        ({"n": None}, {"n": 0}),
    ],
)
def test_a_change_of_json_kind_is_material(
    before: dict[str, object], after: dict[str, object]
) -> None:
    item = {"id": "T1", "kind": "task", "title": "Count"}
    old = Content.model_validate({"title": "t", "items": [item | {"custom": before}]})
    new = Content.model_validate({"title": "t", "items": [item | {"custom": after}]})
    assert [c.field for c in compare("T1", old, new)] == ["custom"]


def test_one_json_number_is_one_value() -> None:
    item = {"id": "T1", "kind": "task", "title": "Count"}
    old = Content.model_validate({"title": "t", "items": [item | {"custom": {"n": 1}}]})
    new = Content.model_validate({"title": "t", "items": [item | {"custom": {"n": 1.0}}]})
    assert compare("T1", old, new) == []


@pytest.mark.anyio
async def test_a_nested_boolean_for_a_number_needs_review_and_blocks(flow: Flow) -> None:
    await flow.change("revise")
    task: dict[str, object] = {"id": "T1", "kind": "task", "custom": {"lift": {"floors": 1}}}
    await flow.change("add_item", task)
    await flow.change("publish")
    await answered(flow)
    await flow.feedback(REVIEWER, item_id="T1", choice="accept")
    await flow.change("revise")
    await flow.change("patch_item", {"id": "T1", "custom": {"lift": {"floors": True}}})
    await flow.change("publish")
    by_id = {i.item_id: i for i in impacts(flow.session).items}
    assert by_id["T1"].status == "needs_review"
    assert "T1" in {b.item_id for b in readiness(flow.session).blockers}


@pytest.mark.anyio
async def test_discussion_after_publication_is_in_the_handover_and_frozen_at_sign_off(
    flow: Flow,
) -> None:
    await flow.change("revise")
    await flow.change("add_item", {"id": "T1", "kind": "task", "title": "Check the lift"})
    await flow.change("publish")
    await flow.change("discuss", {"id": "T1", "text": "Is the lift step-free?"})
    assert flow.session.state == "published"
    exported = handover(flow.session)
    assert thread_texts(exported) == ["Is the lift step-free?"]
    assert "Is the lift step-free?" in render_html(exported)

    await answered(flow)
    await flow.feedback(REVIEWER, item_id="T1", choice="accept")
    gap = DEFER_Q2 | {"item_id": "T1", "reason": "Estimates come next sprint."}
    await flow.sign(REVIEWER, exceptions=[gap])
    digest = load(flow.session).signatures[-1].digest
    await flow.change("discuss", {"id": "T1", "text": "Yes, from the east door."})
    signed = handover(flow.session)
    assert thread_texts(signed) == ["Is the lift step-free?"]
    assert "from the east door" not in render_html(signed)
    assert (
        load(flow.session).signatures[-1].digest == digest
    )  # a later entry changes nothing signed
    assert signed["manifest_digest"] == digest


@pytest.mark.anyio
async def test_draft_discussion_never_reaches_a_handover(flow: Flow) -> None:
    await flow.change("revise")
    await flow.change("add_item", {"id": "T1", "kind": "task", "title": "Check the lift"})
    await flow.change("publish")
    await flow.change("revise")
    await flow.change("discuss", {"id": "T1", "text": "Draft talk on an existing item."})
    await flow.change("add_item", {"id": "T2", "kind": "task", "title": "Draft only"})
    await flow.change("discuss", {"id": "T2", "text": "Draft talk on a draft item."})
    for snapshot in (handover(flow.session, 2), handover(flow.session)):
        page = json.dumps(snapshot) + render_html(snapshot)
        assert "Draft talk" not in page
    await flow.change("publish")
    await flow.change("discuss", {"id": "T1", "text": "About revision three."})
    assert thread_texts(handover(flow.session, 3)) == ["About revision three."]
    assert thread_texts(handover(flow.session, 2)) == []


AFTER_PUBLICATION: dict[str, list[tuple[str, dict[str, object] | None]]] = {
    "archived": [("archive", None)],
    "reopened": [("archive", None), ("reopen", None)],
    "a later draft": [("revise", None), ("discuss", {"id": "T1", "text": "Draft talk."})],
    "a later revision": [
        ("revise", None),
        ("discuss", {"id": "T1", "text": "Draft talk."}),
        ("publish", None),
        ("discuss", {"id": "T1", "text": "Posted on three."}),
    ],
    # No command removes an item (replace keeps them all): archiving is how one leaves.
    "the item archived in a later draft": [("revise", None), ("archive_item", {"id": "T1"})],
    "the item archived in a later revision": [
        ("revise", None),
        ("archive_item", {"id": "T1"}),
        ("publish", None),
    ],
}


@pytest.mark.anyio
@pytest.mark.parametrize("path", list(AFTER_PUBLICATION))
async def test_discussion_posted_on_a_revision_survives_what_comes_after(
    flow: Flow, path: str
) -> None:
    """Both handover formats keep revision 2's thread, and never draft talk."""
    await flow.change("revise")
    await flow.change("add_item", {"id": "T1", "kind": "task", "title": "Check the lift"})
    await flow.change("publish")
    await flow.change("discuss", {"id": "T1", "text": "Posted on two."})
    for action, data in AFTER_PUBLICATION[path]:
        await flow.change(action, data)
    exported = handover(flow.session, 2)
    assert thread_texts(exported) == ["Posted on two."]
    page = render_html(exported)
    assert "Posted on two." in page
    assert "Draft talk." not in page
    assert "Draft talk." not in json.dumps(exported)
    if path == "a later revision":
        assert thread_texts(handover(flow.session, 3)) == ["Posted on three."]


def unstamped(session: Session) -> Session:
    """``session`` as data written before entries carried a stamp."""
    content = session.content.model_copy(deep=True)
    for item in content.items:
        item.discussion = [e.model_copy(update={"revision": None}) for e in item.discussion]
    return session.model_copy(update={"content": content})


@pytest.mark.anyio
async def test_unstamped_discussion_keeps_the_earlier_rule(flow: Flow) -> None:
    """Pre-stamp data: in the handover while its revision is live, out once a draft could mix."""
    await flow.change("revise")
    await flow.change("add_item", {"id": "T1", "kind": "task", "title": "Check the lift"})
    await flow.change("publish")
    await flow.change("discuss", {"id": "T1", "text": "Posted before stamps."})
    old = unstamped(flow.session)
    assert thread_texts(handover(old, 2)) == ["Posted before stamps."]
    assert thread_texts(handover(old.model_copy(update={"state": "draft"}), 2)) == []


@pytest.mark.anyio
@pytest.mark.parametrize(("sent", "presence"), [("", "empty"), (None, "cleared")])
async def test_a_field_given_empty_or_cleared_needs_its_answer_reconfirmed(
    flow: Flow, sent: str | None, presence: str
) -> None:
    """Missing and empty (or cleared) differ in the handover and the package an importer reads,
    so a change of presence alone is reported under the field and the answer needs review."""
    await flow.change("revise")
    await flow.change("add_item", {"id": "T1", "kind": "task", "title": "Check the lift"})
    await flow.change("publish")
    await flow.feedback(REVIEWER, item_id="T1", choice="accept")
    before = json.dumps(handover(flow.session)["content"])
    await flow.change("revise")
    await flow.change("patch_item", {"id": "T1", "scope": sent})
    assert presence_of(flow.session, "T1", "scope") == presence
    await flow.change("publish")
    assert json.dumps(handover(flow.session)["content"]) != before  # an importer sees it
    found = {i.item_id: i for i in impacts(flow.session).items}
    assert found["T1"].status == "needs_review"
    assert [(c.record, c.field) for c in found["T1"].changes] == [("T1", "scope")]
    assert f"scope (from missing to {presence})" in found["T1"].changes[0].reason
    document = impacts(flow.session).document_changes
    assert [(c.record, c.field) for c in document] == [("T1", "scope")]


@pytest.mark.anyio
async def test_only_timestamps_or_discussion_changing_leaves_an_answer_current(
    flow: Flow,
) -> None:
    """What VOLATILE excludes: when, not what, and talk exported beside the item."""
    await flow.change("revise")
    await flow.change("add_item", {"id": "T1", "kind": "task", "title": "Check the lift"})
    before = flow.session.content
    after = before.model_copy(deep=True)
    (item,) = after.items
    later = datetime(2030, 1, 1, tzinfo=UTC)
    item.created_at, item.updated_at = later, later
    item.discussion = [Entry(actor=REVIEWER, at=later, text="Is it step-free?", revision=2)]
    assert compare("T1", before, after) == []


def presence_of(session: Session, item_id: str, name: str) -> str:
    (item,) = [i for i in session.content.items if i.id == item_id]
    return presence(item, name)


def thread_texts(snapshot: dict[str, JsonValue]) -> list[str]:
    posted = snapshot["threads"]
    assert isinstance(posted, list)
    return [str(entry["text"]) for entry in posted if isinstance(entry, dict)]


@pytest.mark.anyio
async def test_one_read_builds_the_quality_report_once(
    flow: Flow, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It is the costliest derived view on a large backlog."""
    built: list[int] = []
    real = decisions_module.report

    def counted(content: Content) -> dict[str, JsonValue]:
        built.append(1)
        return real(content)

    monkeypatch.setattr(decisions_module, "report", counted)
    handover(flow.session)
    assert len(built) == 1
    built.clear()
    session_view(flow.session, OWNER)
    assert len(built) == 1


MALFORMED_URLS = [
    "https://",
    "https:///lift",
    "https://:443/lift",
    "https://user@/lift",
    "https://exa mple.org/lift",
    "https://example.org:port/lift",
    "https://example.org/\nlift",
    "http://example.org/lift",
    "HTTPS-ish://example.org",
]


@pytest.mark.parametrize("url", MALFORMED_URLS)
def test_a_malformed_url_is_not_followable(url: str) -> None:
    assert not followable_url(url)


@pytest.mark.parametrize(
    "url", ["https://example.org", "https://example.org:8443/a?b=c#d", "HTTPS://Example.org/x"]
)
def test_a_well_formed_https_url_is_followable(url: str) -> None:
    assert followable_url(url)


@pytest.mark.anyio
@pytest.mark.parametrize("url", ["https://", "https://exa mple.org/lift"])
async def test_a_malformed_url_blocks_sign_off_until_fixed_or_excepted(
    flow: Flow, url: str
) -> None:
    """The draft keeps the link as written; sign-off waits for a fix or an owned exception."""
    await flow.change("revise")
    task: dict[str, object] = {"id": "T1", "kind": "task", "external": [url]}
    await flow.change("add_item", task)
    await flow.change("publish")
    assert flow.session.content.items[0].external == [url]
    await answered(flow)
    await flow.feedback(REVIEWER, item_id="T1", choice="accept")
    found = [(b.item_id, b.kind) for b in readiness(flow.session).blockers]
    assert ("T1", "link") in found
    with pytest.raises(InvalidError, match="not a followable https:// URL"):
        await flow.sign(REVIEWER)
    await flow.sign(REVIEWER, exceptions=[DEFER_Q2 | {"item_id": "T1"}])
    assert readiness(flow.session).signed


@pytest.mark.parametrize("blank", [" ", "\n\t ", "\u00a0"])
@pytest.mark.parametrize("field", ["reason", "scope"])
def test_an_exception_needs_a_reason_and_a_scope_with_substance(field: str, blank: str) -> None:
    with pytest.raises(ValidationError, match="must say something"):
        ExceptionRecord.model_validate(DEFER_Q2 | {field: blank})


@pytest.mark.anyio
async def test_a_blank_exception_cannot_waive_a_blocker(flow: Flow) -> None:
    await flow.feedback(REVIEWER, item_id="Q1", choice="accept")
    await flow.feedback(REVIEWER, item_id="Q2", choice="defer")
    with pytest.raises(ValidationError, match="must say something"):
        await flow.sign(REVIEWER, exceptions=[DEFER_Q2 | {"reason": " ", "scope": " "}])
    assert not readiness(flow.session).signed


@pytest.mark.anyio
@pytest.mark.parametrize("private", [False, True])
async def test_a_blank_comment_or_note_is_refused(flow: Flow, private: bool) -> None:
    with pytest.raises(ValidationError, match="must say something"):
        await flow.feedback(REVIEWER, item_id="Q1", comment="  \n ", private=private)


def test_a_stored_exception_reads_back_as_it_was_kept() -> None:
    """Only a new request must say something: a signed exception is never refused on read."""
    kept = DEFER_Q2 | {"reason": " ", "approved_by": REVIEWER.model_dump(mode="json")}
    assert ApprovedException.model_validate(kept).reason == " "


def every_subclass(kind: type[ConflictError]) -> list[type[ConflictError]]:
    found: list[type[ConflictError]] = []
    for sub in kind.__subclasses__():
        found += [sub, *every_subclass(sub)]
    return found


def test_every_conflict_kind_has_its_own_next_step() -> None:
    """A new conflict kind never falls back to the generic reload advice unnoticed."""
    texts = {kind: recovery_text(kind("x")) for kind in every_subclass(ConflictError)}
    assert all(texts.values()), [k.__name__ for k, text in texts.items() if not text]
    expected = "Create again: nothing was kept, so the same retry key is fine."
    assert texts[CreateCollisionError] == expected


@pytest.mark.anyio
async def test_a_refused_sign_off_names_a_few_blockers_and_counts_the_rest(flow: Flow) -> None:
    await flow.change("revise")
    for n in range(40):
        await flow.change("add_item", {"id": f"T{n}", "kind": "task", "title": f"Stop {n}"})
    await flow.change("publish")
    blockers = len(readiness(flow.session).blockers)
    with pytest.raises(InvalidError) as refused:
        await flow.sign(REVIEWER)
    text = str(refused.value)
    assert f"And {blockers - 5} more: readiness lists its blockers and, under exceptions" in text
    assert len(text) < 2_000


@pytest.mark.anyio
async def test_a_second_signer_follows_the_refusal_to_every_blocking_item(flow: Flow) -> None:
    """The refusal names where every blocking item is listed, after an earlier signer too."""
    await flow.change("revise")
    for n in range(12):
        await flow.change("add_item", {"id": f"T{n}", "kind": "task", "title": f"Stop {n}"})
    await flow.change("publish")
    blocking = {b.item_id for b in readiness(flow.session).blockers}
    assert len(blocking) > 5
    owned = [DEFER_Q2 | {"item_id": item_id} for item_id in sorted(blocking)]
    await flow.sign(REVIEWER, exceptions=owned)
    await flow.change("member", {"id": READER.id, "role": "reviewer"})
    with pytest.raises(InvalidError) as refused:
        await flow.sign(READER)
    text = str(refused.value)
    assert "readiness lists its blockers and, under exceptions, what earlier signers" in text
    # Following it: the readiness a second signer reads lists every item that blocks them.
    seen = readiness(flow.session)  # as the readiness read serves it
    listed = {b.item_id for b in seen.blockers} | {e.item_id for e in seen.exceptions}
    assert listed == blocking


ROLES: tuple[Role, ...] = ("owner", "editor", "reviewer", "reader")


async def attempt(service: Service, role: Role, action: str) -> bool:
    """Whether a human holding ``role`` gets past the role check for ``action``.

    A fresh published session where the human editor actor holds ``role``. Any refusal other
    than DeniedError (not ready to sign, say) means the role check let the call through.
    """
    driver = Flow(service, await service.create(OWNER, guide(), f"create-{role}-{action}"))
    await driver.change("member", {"id": READER.id, "role": "reader"})
    if role == "owner":
        await driver.change("member", {"id": EDITOR.id, "role": "owner"})
    else:
        await driver.change("member", {"id": EDITOR.id, "role": role})
    await driver.change("publish")
    if action == "publish":
        await driver.change("revise")
    if action == "reopen":
        await driver.change("archive")
    before = await service.get(OWNER, driver.session.id)
    try:
        match action:
            case "decide":
                await driver.feedback(EDITOR, item_id="Q1", choice="accept")
            case "sign":
                await driver.sign(EDITOR)
            case "member":
                command = Command.model_validate(
                    {"action": "member", "data": {"id": READER.id, "role": "reviewer"}}
                )
                await service.mutate(EDITOR, driver.target(), command)
            case _:
                command = Command.model_validate({"action": action, "data": {}})
                await service.mutate(EDITOR, driver.target(), command)
    except DeniedError:
        after = await service.get(OWNER, driver.session.id)
        assert after.model_dump() == before.model_dump()  # a refusal of access stores nothing
        return False
    except InvalidError:
        return True
    return True


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("action", "allowed"),
    [
        ("decide", {"owner", "reviewer"}),
        ("sign", {"reviewer"}),
        ("member", {"owner"}),
        ("publish", {"owner", "editor"}),
        ("reopen", {"owner"}),
        ("archive", {"owner"}),
    ],
)
async def test_each_role_rule_admits_exactly_its_roles(
    service: Service, action: str, allowed: set[str]
) -> None:
    """Adding a role to, or removing one from, any of these rules fails here."""
    assert {role for role in ROLES if await attempt(service, role, action)} == allowed


@pytest.mark.anyio
async def test_a_human_editor_comments_but_its_choice_is_denied_and_stores_nothing(
    flow: Flow,
) -> None:
    await flow.change("member", {"id": EDITOR.id, "role": "editor"})
    before = flow.session.model_dump()
    with pytest.raises(DeniedError, match="Only a human owner or reviewer records a decision"):
        await flow.feedback(EDITOR, item_id="Q1", choice="accept")
    assert (await flow.service.get(OWNER, flow.session.id)).model_dump() == before
    await flow.feedback(EDITOR, item_id="Q1", comment="Worth a second look.")
    assert {i.item_id: i.status for i in impacts(flow.session).items}["Q1"] == "unanswered"


@pytest.mark.anyio
async def test_a_human_owners_choice_is_recorded_and_counts_in_impacts(flow: Flow) -> None:
    assert {i.item_id: i.status for i in impacts(flow.session).items}["Q1"] == "unanswered"
    await flow.feedback(OWNER, item_id="Q1", choice="accept")
    assert {i.item_id: i.status for i in impacts(flow.session).items}["Q1"] == "current"
    stream = Feedback.model_validate(flow.session.feedback).events
    choices = [e for e in stream if e.choice]
    assert [(e.actor.id, e.choice) for e in choices] == [(OWNER.id, "accept")]


def test_more_than_one_authorization_header_has_no_actor_even_with_one_token() -> None:
    secret = TOKEN[OWNER.id]
    tokens = TokenActors({secret: OWNER, TOKEN[REVIEWER.id]: REVIEWER})
    for values in ([secret, secret], [secret, TOKEN[REVIEWER.id]]):
        with pytest.raises(UnauthenticatedError, match="2 Authorization headers"):
            tokens.actor([authorization(value) for value in values])


def task(custom: dict[str, JsonValue]) -> Command:
    """An added task; every key but ``custom``'s is already in sorted order."""
    return Command.model_validate(
        {"action": "add_item", "data": {"custom": custom, "id": "T1", "kind": "task", "title": "x"}}
    )


def sorted_hash(target: Target, command: Command) -> str:
    """A receipt as stored before key order counted: bare hex over key-sorted input."""
    data = [target.version, "change", command.model_dump(mode="json")]
    return hashlib.sha256(json.dumps(data, sort_keys=True, allow_nan=False).encode()).hexdigest()


async def written_before_the_change(
    flow: Flow, repo: MemorySessions, key: str, custom: dict[str, JsonValue]
) -> Target:
    """Write under ``key`` and rewrite its receipt to the earlier, key-sorted form."""
    target = flow.target(key)
    first = await flow.service.mutate(OWNER, target, task(custom))
    retry = scoped(OWNER, key)
    _, snapshot = repo.receipts[flow.session.id, retry]
    repo.receipts[flow.session.id, retry] = (sorted_hash(target, task(custom)), snapshot)
    flow.session = first
    return target


@pytest.mark.anyio
async def test_a_retry_with_reordered_keys_is_refused_as_reused(
    flow: Flow, repo: MemorySessions
) -> None:
    """Key order inside a free-form field is part of a retry's identity, so a receipt never
    falls back to the sorted hash: the stored receipt is ``v3:``, and the reordered resend's
    sorted hash, which would equal a bare-hex receipt's digits, is not what it holds."""
    target = flow.target("same")
    await flow.service.mutate(OWNER, target, task({"a": 1, "b": 2}))
    stored, _ = repo.receipts[flow.session.id, scoped(OWNER, "same")]
    assert stored.startswith("v3:")
    assert stored.removeprefix("v3:") != sorted_hash(target, task({"b": 2, "a": 1}))
    with pytest.raises(RetryKeyReusedError, match="different input"):
        await flow.service.mutate(OWNER, target, task({"b": 2, "a": 1}))


@pytest.mark.anyio
async def test_a_receipt_from_before_the_change_still_replays_an_exact_resend(
    flow: Flow, repo: MemorySessions
) -> None:
    """Its keys were not sorted on the wire; the earlier receipt holds the sorted hash."""
    target = await written_before_the_change(flow, repo, "old", {"b": 2, "a": 1})
    again = await flow.service.mutate(OWNER, target, task({"b": 2, "a": 1}))
    assert again == flow.session


@pytest.mark.anyio
async def test_a_receipt_from_before_the_change_still_refuses_different_input(
    flow: Flow, repo: MemorySessions
) -> None:
    target = await written_before_the_change(flow, repo, "old", {"b": 2, "a": 1})
    with pytest.raises(RetryKeyReusedError, match="different input"):
        await flow.service.mutate(OWNER, target, task({"b": 3, "a": 1}))


def legacy(data: JsonValue) -> str:
    """A receipt as stored before key order counted: bare hex over key-sorted input."""
    return hashlib.sha256(json.dumps(data, sort_keys=True, allow_nan=False).encode()).hexdigest()


def as_before(repo: MemorySessions, sid: str, key: str, data: JsonValue) -> None:
    """Rewrite the receipt under ``key`` to the form stored before this change."""
    retry = scoped(OWNER, key)
    _, snapshot = repo.receipts[sid, retry]
    repo.receipts[sid, retry] = (legacy(data), snapshot)


def hidden_once(monkeypatch: pytest.MonkeyPatch, repo: MemorySessions) -> None:
    """The service's first receipt read sees nothing: a receipt commits between it and the
    append, as when an earlier release writes under the same key at the same moment."""
    real = repo.receipt
    calls: list[None] = []

    async def receipt(sid: str, retry: str) -> tuple[str, Session] | None:
        calls.append(None)
        return None if len(calls) == 1 else await real(sid, retry)

    monkeypatch.setattr(repo, "receipt", receipt)


async def portable(flow: Flow, sid: str) -> Data:
    """The flow's session as a package, under a free session ID."""
    package = await flow.service.export_package(OWNER, flow.session.id)
    return {**package, "id": sid}


@pytest.mark.anyio
async def test_a_create_resent_with_typed_keys_reordered_is_the_same_request(
    service: Service,
) -> None:
    """Create's input is typed throughout (no free-form field), so its identity is the parsed
    content: a reorder of request keys is the same request and replays."""
    content = guide().model_dump(mode="json")
    first = await service.create(OWNER, Content.model_validate(content), "typed")
    reordered = {key: content[key] for key in reversed(list(content))}
    again = await service.create(OWNER, Content.model_validate(reordered), "typed")
    assert again == first


@pytest.mark.anyio
async def test_a_feedback_write_resent_with_typed_keys_reordered_is_the_same_request(
    flow: Flow,
) -> None:
    """A feedback write has no free-form field: its anchor's key order is not its identity."""
    version = flow.session.version
    anchor = {
        "field": "body",
        "start": 0,
        "end": 4,
        "quote": flow.session.content.cards[0].body[:4],
    }
    first = await flow.feedback(REVIEWER, key="typed", item_id="Q1", comment="x", anchor=anchor)
    flow.session = flow.session.model_copy(update={"version": version})
    reordered = {key: anchor[key] for key in reversed(list(anchor))}
    again = await flow.feedback(REVIEWER, key="typed", item_id="Q1", comment="x", anchor=reordered)
    assert again == first


@pytest.mark.anyio
async def test_a_create_receipt_from_before_the_change_replays_and_refuses(
    service: Service, repo: MemorySessions
) -> None:
    content = guide()
    first = await service.create(OWNER, content, "old")
    # A retry finds its create through the create's receipt, which holds the same digest.
    created_before(repo, first.id, "old", ["create", content.model_dump(mode="json")])
    assert await service.create(OWNER, content, "old") == first
    changed = content.model_copy(update={"title": "Something else"})
    with pytest.raises(RetryKeyReusedError, match="different input"):
        await service.create(OWNER, changed, "old")


@pytest.mark.anyio
async def test_an_import_receipt_from_before_the_change_replays_and_refuses(
    flow: Flow, repo: MemorySessions
) -> None:
    package = await portable(flow, "S-old")
    reordered = {key: package[key] for key in reversed(list(package))}
    first = await flow.service.import_package(OWNER, reordered, "old")
    as_before(repo, "S-old", "old", ["import", reordered])
    assert await flow.service.import_package(OWNER, reordered, "old") == first
    await flow.change("add_item", {"id": "T9", "kind": "task", "title": "Later"})
    changed = await portable(flow, "S-old")  # a valid package, of a later version
    with pytest.raises(RetryKeyReusedError, match="different input"):
        await flow.service.import_package(OWNER, changed, "old")


@pytest.mark.anyio
async def test_a_write_racing_a_receipt_from_before_the_change_replays(
    flow: Flow, repo: MemorySessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Write's append site: the repository refuses the bare-hex receipt, the service matches it.

    In the race the resend reads the session before the earlier write commits, so its first
    read sees the version the target names and no receipt yet.
    """
    before = await repo.read(flow.session.id)
    target = await written_before_the_change(flow, repo, "race", {"b": 2, "a": 1})
    hidden_once(monkeypatch, repo)
    real = repo.read
    reads: list[None] = []

    async def read(sid: str) -> Session | None:
        reads.append(None)
        return before if len(reads) == 1 else await real(sid)

    monkeypatch.setattr(repo, "read", read)
    assert await flow.service.mutate(OWNER, target, task({"b": 2, "a": 1})) == flow.session


def read_before(monkeypatch: pytest.MonkeyPatch, repo: MemorySessions, before: Session) -> None:
    """The service's first session read sees ``before``: the version the resend's target names."""
    real = repo.read
    reads: list[None] = []

    async def read(sid: str) -> Session | None:
        reads.append(None)
        return before if len(reads) == 1 else await real(sid)

    monkeypatch.setattr(repo, "read", read)


@pytest.mark.anyio
async def test_a_write_racing_a_receipt_for_other_input_is_still_refused(
    flow: Flow, repo: MemorySessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The race re-check uses the same rule: a bare-hex receipt for other input does not match."""
    before = await repo.read(flow.session.id)
    assert before is not None
    target = await written_before_the_change(flow, repo, "race-other", {"b": 2, "a": 1})
    hidden_once(monkeypatch, repo)
    read_before(monkeypatch, repo, before)
    with pytest.raises(RetryKeyReusedError, match="different input"):
        await flow.service.mutate(OWNER, target, task({"b": 3, "a": 1}))


@pytest.mark.anyio
async def test_a_write_refused_as_reused_with_no_receipt_to_read_is_still_refused(
    flow: Flow, repo: MemorySessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If the re-read finds no receipt, nothing is replayed: the repository's refusal stands."""
    before = await repo.read(flow.session.id)
    assert before is not None
    target = await written_before_the_change(flow, repo, "race-gone", {"b": 2, "a": 1})

    async def receipt(sid: str, retry: str) -> tuple[str, Session] | None:
        return None

    monkeypatch.setattr(repo, "receipt", receipt)
    read_before(monkeypatch, repo, before)
    with pytest.raises(RetryKeyReusedError, match="different input"):
        await flow.service.mutate(OWNER, target, task({"b": 2, "a": 1}))


def created_before(repo: MemorySessions, sid: str, key: str, data: JsonValue) -> None:
    """Rewrite the create receipt under ``key`` to the form stored before key order counted."""
    as_before(repo, sid, key, data)
    repo.creates[scoped(OWNER, key)] = repo.receipts[sid, scoped(OWNER, key)]


def created_hidden_once(monkeypatch: pytest.MonkeyPatch, repo: MemorySessions) -> list[None]:
    """The service's first create-receipt read sees nothing, so the append runs and is refused.

    This cannot happen today with a receipt in an older form: a create that commits between the
    read and the append stores ``v3:``, which the adapter settles itself, and older forms come
    only from the upgrade's backfill, before any create runs. The service keeps the branch as
    defence for a future receipt form, and these tests hold it. Returns a list that gains an
    entry per append attempted."""
    real, append = repo.created, repo.append_create
    reads: list[None] = []
    appended: list[None] = []

    async def created(retry: str) -> tuple[str, Session] | None:
        reads.append(None)
        return None if len(reads) == 1 else await real(retry)

    async def append_create(snapshot: Session, retry: str, digest: str) -> Session:
        appended.append(None)
        return await append(snapshot, retry, digest)

    monkeypatch.setattr(repo, "created", created)
    monkeypatch.setattr(repo, "append_create", append_create)
    return appended


@pytest.mark.anyio
async def test_a_create_racing_a_receipt_from_before_the_change_replays(
    service: Service, repo: MemorySessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    content = guide()
    first = await service.create(OWNER, content, "race")
    created_before(repo, first.id, "race", ["create", content.model_dump(mode="json")])
    appended = created_hidden_once(monkeypatch, repo)
    assert await service.create(OWNER, content, "race") == first
    assert appended == [None]  # the append ran and was refused; the re-read decided


@pytest.mark.anyio
async def test_an_import_racing_a_receipt_from_before_the_change_replays(
    flow: Flow, repo: MemorySessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = await portable(flow, "S-race")
    first = await flow.service.import_package(OWNER, package, "race")
    as_before(repo, "S-race", "race", ["import", package])
    hidden_once(monkeypatch, repo)
    assert await flow.service.import_package(OWNER, package, "race") == first


@pytest.mark.anyio
async def test_a_note_racing_a_receipt_from_before_the_change_replays(
    flow: Flow, repo: MemorySessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The note-only append site: a private note's earlier receipt, bare hex, still matches."""
    fields: dict[str, object] = {"item_id": "Q1", "comment": "Mine.", "private": True}
    version = flow.session.version
    first = await flow.send(REVIEWER, fields, "note")
    request = FeedbackInput.model_validate(
        {"version": version, "retry_key": "note", "revision": len(flow.session.revisions), **fields}
    )
    retry = scoped(REVIEWER, "note")
    stored = legacy([version, "feedback", request.payload()])
    repo.note_keys[flow.session.id, REVIEWER.id, retry] = stored
    repo.claims[flow.session.id, retry] = stored
    real = repo.note_receipt
    calls: list[None] = []

    async def note_receipt(sid: str, author_id: str, key: str) -> str | None:
        calls.append(None)
        return None if len(calls) == 1 else await real(sid, author_id, key)

    monkeypatch.setattr(repo, "note_receipt", note_receipt)
    flow.session = flow.session.model_copy(update={"version": version})
    again = await flow.send(REVIEWER, fields, "note")
    assert again == first


def receipts_gone(monkeypatch: pytest.MonkeyPatch, repo: MemorySessions) -> None:
    """Every receipt read finds nothing, though the repository still holds the claim."""

    async def receipt(sid: str, retry: str) -> tuple[str, Session] | None:
        return None

    async def created(retry: str) -> tuple[str, Session] | None:
        return None

    async def note_receipt(sid: str, author_id: str, retry: str) -> str | None:
        return None

    monkeypatch.setattr(repo, "receipt", receipt)
    monkeypatch.setattr(repo, "created", created, raising=False)  # a store with no creates
    monkeypatch.setattr(repo, "note_receipt", note_receipt)


@pytest.mark.anyio
async def test_a_create_racing_a_receipt_for_other_input_is_still_refused(
    service: Service, repo: MemorySessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    content = guide()
    first = await service.create(OWNER, content, "race-other")
    created_before(repo, first.id, "race-other", ["create", content.model_dump(mode="json")])
    appended = created_hidden_once(monkeypatch, repo)
    changed = content.model_copy(update={"title": "Something else"})
    with pytest.raises(RetryKeyReusedError, match="different input"):
        await service.create(OWNER, changed, "race-other")
    assert appended == [None]


@pytest.mark.anyio
async def test_a_create_refused_as_reused_with_no_receipt_to_read_is_still_refused(
    service: Service, repo: MemorySessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    content = guide()
    first = await service.create(OWNER, content, "race-gone")
    created_before(repo, first.id, "race-gone", ["create", content.model_dump(mode="json")])
    receipts_gone(monkeypatch, repo)
    with pytest.raises(RetryKeyReusedError, match="different input"):
        await service.create(OWNER, content, "race-gone")


async def noted_before_the_change(
    flow: Flow, repo: MemorySessions, fields: dict[str, object], key: str
) -> int:
    """A private note under ``key``, its receipt rewritten to the earlier form; its version."""
    version = flow.session.version
    await flow.send(REVIEWER, fields, key)
    request = FeedbackInput.model_validate(
        {"version": version, "retry_key": key, "revision": len(flow.session.revisions), **fields}
    )
    retry = scoped(REVIEWER, key)
    stored = legacy([version, "feedback", request.payload()])
    repo.note_keys[flow.session.id, REVIEWER.id, retry] = stored
    repo.claims[flow.session.id, retry] = stored
    return version


def note_hidden_once(monkeypatch: pytest.MonkeyPatch, repo: MemorySessions) -> None:
    """The service's first note receipt read sees nothing: the twin commits after it."""
    real = repo.note_receipt
    calls: list[None] = []

    async def note_receipt(sid: str, author_id: str, key: str) -> str | None:
        calls.append(None)
        return None if len(calls) == 1 else await real(sid, author_id, key)

    monkeypatch.setattr(repo, "note_receipt", note_receipt)


@pytest.mark.anyio
async def test_a_note_racing_a_receipt_for_other_input_is_still_refused(
    flow: Flow, repo: MemorySessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    fields: dict[str, object] = {"item_id": "Q1", "comment": "Mine.", "private": True}
    version = await noted_before_the_change(flow, repo, fields, "note-other")
    note_hidden_once(monkeypatch, repo)
    flow.session = flow.session.model_copy(update={"version": version})
    with pytest.raises(RetryKeyReusedError, match="different input"):
        await flow.send(REVIEWER, {**fields, "comment": "Other."}, "note-other")


@pytest.mark.anyio
async def test_a_note_refused_as_reused_with_no_receipt_to_read_is_still_refused(
    flow: Flow, repo: MemorySessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    fields: dict[str, object] = {"item_id": "Q1", "comment": "Mine.", "private": True}
    version = await noted_before_the_change(flow, repo, fields, "note-gone")
    receipts_gone(monkeypatch, repo)
    flow.session = flow.session.model_copy(update={"version": version})
    with pytest.raises(RetryKeyReusedError, match="different input"):
        await flow.send(REVIEWER, fields, "note-gone")


@pytest.mark.anyio
async def test_a_note_resend_naming_notes_seq_that_races_its_twin_replays(
    flow: Flow, repo: MemorySessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The twin commits between the resend's receipt check and its notes check: the resend's
    ``notes_seq`` is then stale, but what committed under its key is this same input."""
    fields: dict[str, object] = {
        "item_id": "Q1",
        "comment": "Mine.",
        "private": True,
        "notes_seq": 0,
    }
    version = flow.session.version
    first = await flow.send(REVIEWER, fields, "twin")
    note_hidden_once(monkeypatch, repo)
    flow.session = flow.session.model_copy(update={"version": version})
    assert await flow.send(REVIEWER, fields, "twin") == first


@pytest.mark.anyio
async def test_a_sign_off_resent_with_its_exception_keys_reordered_replays(flow: Flow) -> None:
    """A sign-off and its exception records are typed: reordering their keys is the same request."""
    await flow.feedback(REVIEWER, item_id="Q1", choice="accept")
    await flow.feedback(REVIEWER, item_id="Q2", choice="defer")
    exception: dict[str, object] = {
        "item_id": "Q2",
        "owner": OWNER.id,
        "reason": "Lift survey due next month.",
        "date": "2026-02-01",
        "scope": "Step-free route only",
    }
    version = flow.session.version
    first = await flow.sign(REVIEWER, "signed", exceptions=[exception])
    flow.session = flow.session.model_copy(update={"version": version})
    reordered = {key: exception[key] for key in reversed(list(exception))}
    assert await flow.sign(REVIEWER, "signed", exceptions=[reordered]) == first


@pytest.mark.anyio
async def test_a_typed_command_reordered_through_the_port_is_a_reused_key(flow: Flow) -> None:
    """The port takes a ``Command``'s ``data`` as sent: only the interfaces parse it into fields.

    Over REST and MCP the same membership command, reordered, replays (test_rest); a caller of
    ``Sessions.mutate`` itself sends the order it means.
    """
    target = flow.target("port-order")
    data: dict[str, JsonValue] = {"id": EDITOR.id, "role": "editor"}
    await flow.service.mutate(
        OWNER, target, Command.model_validate({"action": "member", "data": data})
    )
    swapped: dict[str, JsonValue] = {"role": "editor", "id": EDITOR.id}
    with pytest.raises(RetryKeyReusedError, match="different input"):
        await flow.service.mutate(
            OWNER, target, Command.model_validate({"action": "member", "data": swapped})
        )


@pytest.mark.anyio
async def test_a_private_note_resent_with_typed_keys_reordered_is_the_same_request(
    flow: Flow,
) -> None:
    """The note-only path (its own receipt) replays a typed reorder as a shared comment does."""
    version = flow.session.version
    body = flow.session.content.cards[0].body[:4]
    anchor = {"field": "body", "start": 0, "end": 4, "quote": body}
    fields: dict[str, object] = {"item_id": "Q1", "comment": "x", "private": True, "anchor": anchor}
    first = await flow.send(REVIEWER, fields, "private-typed")
    flow.session = flow.session.model_copy(update={"version": version})
    reordered = {key: anchor[key] for key in reversed(list(anchor))}
    fields = {key: fields[key] for key in reversed(list(fields))} | {"anchor": reordered}
    assert await flow.send(REVIEWER, fields, "private-typed") == first


@pytest.mark.anyio
async def test_a_feedback_write_with_an_explicit_null_is_the_same_request(flow: Flow) -> None:
    """Feedback dumps every field, so an explicit null and an omitted key are the same input."""
    version = flow.session.version
    first = await flow.feedback(REVIEWER, key="nulls", item_id="Q1", comment="x")
    flow.session = flow.session.model_copy(update={"version": version})
    again = await flow.feedback(REVIEWER, key="nulls", item_id="Q1", comment="x", choice=None)
    assert again == first


# Option O1 of https://github.com/Richard-Lynch/review-sessions/issues/37: an item command's
# own keys and a package's typed structure are compared by content; free-form values stay
# compared as sent; receipts already stored keep their form.


def add(data: dict[str, JsonValue]) -> Command:
    return Command.model_validate({"action": "add_item", "data": data})


def v2(target: Target, command: Command) -> str:
    """A receipt as written from https://github.com/Richard-Lynch/review-sessions/pull/36 on:
    the input as sent, key order kept."""
    data = [target.version, "change", command.model_dump(mode="json")]
    return "v2:" + hashlib.sha256(json.dumps(data, allow_nan=False).encode()).hexdigest()


@pytest.mark.anyio
async def test_o1_an_add_item_resent_with_its_own_keys_reordered_replays(flow: Flow) -> None:
    target = flow.target("o1-add")
    first = await flow.service.mutate(OWNER, target, add({"kind": "task", "title": "Buy"}))
    again = await flow.service.mutate(OWNER, target, add({"title": "Buy", "kind": "task"}))
    assert again == first


@pytest.mark.anyio
async def test_o1_a_patch_item_resent_with_its_own_keys_reordered_replays(flow: Flow) -> None:
    await flow.change("add_item", {"id": "T1", "kind": "task", "title": "x"})
    target = flow.target("o1-patch")
    patch = Command.model_validate(
        {"action": "patch_item", "data": {"id": "T1", "title": "Sell", "body": "B"}}
    )
    swapped = Command.model_validate(
        {"action": "patch_item", "data": {"body": "B", "title": "Sell", "id": "T1"}}
    )
    first = await flow.service.mutate(OWNER, target, patch)
    assert await flow.service.mutate(OWNER, target, swapped) == first


@pytest.mark.anyio
@pytest.mark.parametrize(
    "resent",
    [
        {"title": "x", "kind": "task", "id": "T1", "custom": {"b": 2, "a": 1}},  # free-form order
        {"id": "T1", "kind": "task", "title": "x", "custom": {"a": 1.0, "b": 2}},  # 1 vs 1.0
        {"id": "T1", "kind": "task", "title": "y", "custom": {"a": 1, "b": 2}},  # a value
        {"id": "T1", "kind": "task", "custom": {"a": 1, "b": 2}},  # a field left out
    ],
    ids=["custom-reordered", "number-form", "title", "missing-field"],
)
async def test_o1_what_truly_differs_inside_an_item_command_is_still_refused(
    flow: Flow, resent: dict[str, JsonValue]
) -> None:
    target = flow.target("o1-differs")
    await flow.service.mutate(
        OWNER, target, add({"id": "T1", "kind": "task", "title": "x", "custom": {"a": 1, "b": 2}})
    )
    with pytest.raises(RetryKeyReusedError, match="different input"):
        await flow.service.mutate(OWNER, target, add(resent))


@pytest.mark.anyio
async def test_o1_a_typed_commands_data_passed_straight_to_mutate_keeps_its_order(
    flow: Flow,
) -> None:
    """MODULE.md's table, free-form column: through the port, only an item command's own fields
    are canonical; any other command's ``data`` is the dict passed, its key order counting."""
    target = flow.target("o1-port-member")
    data: dict[str, JsonValue] = {"id": EDITOR.id, "role": "editor"}
    member = Command.model_validate({"action": "member", "data": data})
    await flow.service.mutate(OWNER, target, member)
    order: dict[str, JsonValue] = {"role": "editor", "id": EDITOR.id}
    swapped = Command.model_validate({"action": "member", "data": order})
    with pytest.raises(RetryKeyReusedError, match="different input"):
        await flow.service.mutate(OWNER, target, swapped)


@pytest.mark.anyio
async def test_o1_the_version_still_counts(flow: Flow) -> None:
    target = flow.target("o1-version")
    await flow.service.mutate(OWNER, target, add({"kind": "task", "title": "Buy"}))
    later = target.model_copy(update={"version": target.version + 1})
    with pytest.raises(RetryKeyReusedError, match="different input"):
        await flow.service.mutate(OWNER, later, add({"title": "Buy", "kind": "task"}))


@pytest.mark.anyio
async def test_o1_a_new_receipt_is_written_in_the_canonical_form(
    flow: Flow, repo: MemorySessions
) -> None:
    await flow.service.mutate(OWNER, flow.target("o1-form"), add({"kind": "task", "title": "x"}))
    stored, _ = repo.receipts[flow.session.id, scoped(OWNER, "o1-form")]
    assert stored.startswith("v3:")


@pytest.mark.anyio
async def test_o1_a_receipt_from_before_o1_replays_the_same_request_and_refuses_a_reorder(
    flow: Flow, repo: MemorySessions
) -> None:
    """A2 as behaviour: a v2 receipt holds only a hash of the input as sent, so the same request
    replays and the reordered one stays refused, with the reused-key recovery text."""
    target = flow.target("o1-old")
    sent = add({"kind": "task", "title": "Buy"})
    first = await flow.service.mutate(OWNER, target, sent)
    retry = scoped(OWNER, "o1-old")
    _, snapshot = repo.receipts[flow.session.id, retry]
    repo.receipts[flow.session.id, retry] = (v2(target, sent), snapshot)
    assert await flow.service.mutate(OWNER, target, sent) == first
    with pytest.raises(RetryKeyReusedError, match="different input") as refused:
        await flow.service.mutate(OWNER, target, add({"title": "Buy", "kind": "task"}))
    text = recovery_text(refused.value)
    assert text is not None
    assert text.startswith("A write under this retry key already committed: find out")


@pytest.mark.anyio
async def test_o1_a_bare_hex_receipt_still_replays_a_reorder(
    flow: Flow, repo: MemorySessions
) -> None:
    """Before https://github.com/Richard-Lynch/review-sessions/pull/36 a receipt was
    order-blind at every depth, free-form values included; it stays so."""
    target = await written_before_the_change(flow, repo, "o1-hex", {"b": 2, "a": 1})
    again = Command.model_validate(
        {
            "action": "add_item",
            "data": {"title": "x", "kind": "task", "id": "T1", "custom": {"a": 1, "b": 2}},
        }
    )
    assert await flow.service.mutate(OWNER, target, again) == flow.session


@pytest.mark.anyio
async def test_o1_an_import_resent_with_its_top_level_keys_reordered_replays(
    flow: Flow,
) -> None:
    package = await portable(flow, "o1-import")
    first = await flow.service.import_package(OWNER, package, "o1-import")
    reordered = {key: package[key] for key in reversed(list(package))}
    assert await flow.service.import_package(OWNER, reordered, "o1-import") == first


def swapped(value: JsonValue) -> JsonValue:
    """``value`` with every ``{"a": 1, "b": 2}`` written ``{"b": 2, "a": 1}``, wherever it is,
    so a package stays consistent and only that free-form order differs."""
    if isinstance(value, dict):
        if value == {"a": 1, "b": 2}:
            return {"b": 2, "a": 1}
        return {key: swapped(item) for key, item in value.items()}
    if isinstance(value, list):
        return [swapped(item) for item in value]
    return value


@pytest.mark.anyio
async def test_o1_a_free_form_reorder_inside_a_package_is_still_refused(flow: Flow) -> None:
    await flow.change(
        "add_item", {"id": "T1", "kind": "task", "title": "x", "custom": {"a": 1, "b": 2}}
    )
    package = await portable(flow, "o1-free")
    await flow.service.import_package(OWNER, package, "o1-free")
    resent = swapped(package)
    assert isinstance(resent, dict)
    assert json.dumps(resent) != json.dumps(package)  # only the free-form order differs
    with pytest.raises(RetryKeyReusedError, match="different input"):
        await flow.service.import_package(OWNER, resent, "o1-free")


# Option O1, round two: free-form maps in a package, v2 imports, and a reversal everywhere -------

FREE_FORM = frozenset({"custom", "fields", "definitions", "answers", "changed", "session_changed"})


def reversed_typed(value: JsonValue) -> JsonValue:
    """``value`` with every dict's keys reversed, at every depth, except a free-form value's:
    one under a ``FREE_FORM`` key is kept exactly as sent."""
    if isinstance(value, dict):
        return {
            key: item if key in FREE_FORM else reversed_typed(item)
            for key, item in reversed(value.items())
        }
    if isinstance(value, list):
        return [reversed_typed(item) for item in value]
    return value


RICH_ITEM: dict[str, JsonValue] = {
    "id": "T9",
    "kind": "task",
    "title": "Rich",
    "labels": ["b", "a"],
    "projects": [{"name": "Board", "fields": {"b": 2, "a": 1}}],
    "form": {
        "id": "F1",
        "version": "1",
        "definitions": {"b": 2, "a": 1},
        "answers": {"y": 1, "x": 2},
    },
    "attachments": [
        {"name": "plan", "media_type": "text/plain", "locator": "plan.txt", "digest": "d"}
    ],
    "custom": {"b": 2, "a": 1},
}


async def rich(flow: Flow) -> None:
    """A session holding every typed shape a package carries, and an event with two changes."""
    body = guide().cards[1].body
    anchor = {"start": 0, "end": 4, "quote": body[:4]}
    await flow.feedback(REVIEWER, item_id="Q2", choice="change", comment="Look.", anchor=anchor)
    await flow.change("add_item", {**RICH_ITEM})
    await flow.change("discuss", {"id": "T9", "text": "Who owns the plan?"})
    content = flow.session.content.model_dump(mode="json")
    content["cards"][0]["body"] = "First, changed."
    content["cards"][1]["body"] = "Second, changed."
    await flow.change("replace", content)


@pytest.mark.anyio
async def test_o1_an_item_command_with_every_typed_dict_reversed_replays(flow: Flow) -> None:
    """Reversing every model's keys in a real item, free-form values left as sent, replays: a
    field whose type canonical did not follow would be refused here."""
    target = flow.target("o1-rich-item")
    first = await flow.service.mutate(OWNER, target, add(RICH_ITEM))
    again = reversed_typed(RICH_ITEM)
    assert isinstance(again, dict)
    assert json.dumps(again) != json.dumps(RICH_ITEM)
    assert await flow.service.mutate(OWNER, target, add(again)) == first


@pytest.mark.anyio
async def test_o1_an_import_with_every_typed_dict_reversed_replays(flow: Flow) -> None:
    """The same on a real package: content, items, projects, form, attachments, history and its
    actors, feedback and its anchor all reordered; every free-form value as sent."""
    await rich(flow)
    package = await portable(flow, "S-rich")
    first = await flow.service.import_package(OWNER, package, "o1-rich")
    again = reversed_typed(package)
    assert isinstance(again, dict)
    assert json.dumps(again) != json.dumps(package)
    assert await flow.service.import_package(OWNER, again, "o1-rich") == first


@pytest.mark.anyio
async def test_o1_an_import_with_an_events_changed_records_swapped_is_refused(flow: Flow) -> None:
    """An event's ``changed`` map is free-form: stored and exported in the order written, so a
    resend with its two records swapped is other input."""
    await rich(flow)
    package = await portable(flow, "S-changed")
    history = package["history"]
    assert isinstance(history, list)
    event = next(e for e in history if isinstance(e, dict) and e.get("action") == "replace")
    changed = event["changed"]
    assert isinstance(changed, dict)
    assert len(changed) >= 2
    await flow.service.import_package(OWNER, package, "o1-changed")
    swapped_event = {**event, "changed": dict(reversed(changed.items()))}
    again = {**package, "history": [swapped_event if e is event else e for e in history]}
    with pytest.raises(RetryKeyReusedError, match="different input"):
        await flow.service.import_package(OWNER, again, "o1-changed")


@pytest.mark.anyio
async def test_o1_an_import_receipt_from_before_o1_replays_only_as_sent(
    flow: Flow, repo: MemorySessions
) -> None:
    """D5 for an import: a ``v2:`` receipt over a package sent in another order than its
    models' replays that exact package, and refuses the same package in model order."""
    package = await portable(flow, "S-v2")
    sent = reversed_typed(package)
    assert isinstance(sent, dict)
    first = await flow.service.import_package(OWNER, sent, "o1-v2-import")
    retry = scoped(OWNER, "o1-v2-import")
    _, snapshot = repo.receipts["S-v2", retry]
    planted = json.dumps(["import", sent], allow_nan=False).encode()
    repo.receipts["S-v2", retry] = ("v2:" + hashlib.sha256(planted).hexdigest(), snapshot)
    assert await flow.service.import_package(OWNER, sent, "o1-v2-import") == first
    with pytest.raises(RetryKeyReusedError, match="different input"):
        await flow.service.import_package(OWNER, package, "o1-v2-import")
