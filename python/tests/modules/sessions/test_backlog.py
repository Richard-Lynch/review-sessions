"""Backlog domain: graph invariants, item commands, fidelity, preview and the quality report."""

from collections.abc import Callable

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import JsonValue, ValidationError

from review_sessions.modules.sessions.domain.backlog import (
    Filter,
    changed,
    edit,
    presence,
    report,
    same,
    search,
    tasks,
    toggle,
    validate,
)
from review_sessions.modules.sessions.domain.errors import InvalidError, UnknownError
from review_sessions.modules.sessions.domain.models import (
    Card,
    Command,
    Content,
    Data,
    Item,
    Reference,
)
from tests.conftest import NOW
from tests.modules.sessions.museum import BODY, EDITOR, museum, question


def run(content: Content, action: str, data: Data) -> None:
    edit(content, EDITOR, Command(action=action, data=data), NOW)
    validate(content)


def row(content: Content, key: str) -> Data:
    """The report row of one item."""
    rows = report(content)["items"]
    assert isinstance(rows, dict)
    found = rows[key]
    assert isinstance(found, dict)
    return found


def warnings(content: Content) -> list[object]:
    found = report(content)["diagnostics"]
    assert isinstance(found, list)
    return list(found)


def item(content: Content, key: str) -> Item:
    return next(row for row in content.items if row.id == key)


def test_the_museum_epic_is_a_valid_draft() -> None:
    validate(museum())


def test_a_session_needs_no_structured_blocks() -> None:
    validate(Content(title="Just a note"))


@pytest.mark.parametrize(
    ("change", "message"),
    [
        pytest.param(*case, id=f"{index}-{case[1]}")
        for index, case in enumerate(
            [
                (lambda c: c.cards.append(c.cards[0].model_copy()), "Duplicate ID"),
                (lambda c: c.items.append(Item(id="q-sunday")), "Duplicate ID"),
                (lambda c: c.items.append(Item(key="GUIDE")), "Duplicate item key"),
                (lambda c: c.cards[0].evidence.append("ref-elsewhere"), "Missing reference"),
                (lambda c: c.cards[0].evidence.append("ref-rota"), "Duplicate evidence"),
                (lambda c: c.cards[0].depends_on.append("q-sunday"), "Missing dependency"),
                (lambda c: c.items[1].evidence.append("other-session:ref"), "Missing reference"),
                (lambda c: c.items[1].blockers.append("task-gone"), "Invalid blockers link"),
                (lambda c: c.items[1].related.append("task-record"), "Invalid related link"),
                (lambda c: c.items[1].children.append("task-kiosk"), "Duplicate parent"),
                (lambda c: c.items[2].children.append("epic-guide"), "Cycle in children"),
                (lambda c: c.items[1].blockers.append("task-kiosk"), "Cycle in blockers"),
            ]
        )
    ],
)
def test_invalid_graphs_are_rejected(change: Callable[[Content], None], message: str) -> None:
    content = museum()
    change(content)
    with pytest.raises(InvalidError, match=message):
        validate(content)


def test_card_dependency_cycles_are_rejected() -> None:
    content = question()
    content.cards.append(Card(id="q-two", title="Two", depends_on=["q-sunday"]))
    content.cards[0].depends_on.append("q-two")
    with pytest.raises(InvalidError, match="Cycle in dependencies"):
        validate(content)


def test_oversized_content_is_rejected() -> None:
    content = question()
    content.references.extend(
        Reference(id=f"r{n}", title="t", locator="l", version="v", excerpt="x" * 100_000)
        for n in range(21)
    )
    with pytest.raises(InvalidError, match="Content too large"):
        validate(content)


def test_toggling_one_task_keeps_every_other_character() -> None:
    toggled = toggle(BODY, 0)
    assert toggled.replace("- [x] Record", "- [ ] Record", 1) == BODY
    assert toggle(toggled, 0) == BODY


def test_tasks_inside_fences_are_not_tasks() -> None:
    assert len(tasks(BODY)) == 3
    assert "not a task" not in BODY[tasks(BODY)[-1] :].split("\n", 1)[0]


def test_a_longer_fence_closes_only_with_its_own_marker() -> None:
    body = "~~~~\n- [ ] hidden\n```\n- [ ] still hidden\n~~~~\n- [ ] shown\n"
    assert [body[offset - 3 : offset + 9] for offset in tasks(body)] == ["- [ ] shown\n"]


@pytest.mark.parametrize("index", [3, -1, "0", True, None])
def test_unknown_task_indexes_are_rejected(index: int | str | bool | None) -> None:
    with pytest.raises(InvalidError, match="Unknown task index"):
        toggle(BODY, index)


@given(prefix=st.text(alphabet=st.characters(blacklist_characters="\r\n`~[]")))
def test_toggle_preserves_arbitrary_text_around_a_task(prefix: str) -> None:
    body = f"{prefix}\n- [ ] one\n{prefix}"
    assert toggle(toggle(body, 0), 0) == body


def test_toggle_task_command_changes_only_the_body() -> None:
    content = museum()
    before = item(content, "epic-guide").model_copy()
    run(content, "toggle_task", {"id": "epic-guide", "index": 1})
    after = item(content, "epic-guide")
    assert "- [ ] Draft the script" in after.body
    assert changed(Content(title="t", items=[before]), Content(title="t", items=[after])) == {
        "epic-guide": ["body"]
    }


def test_missing_empty_and_cleared_values_stay_distinct() -> None:
    content = museum()
    run(content, "add_item", {"id": "task-new", "status": "", "milestone": "Spring opening"})
    run(content, "patch_item", {"id": "task-new", "milestone": None})
    added = item(content, "task-new")
    assert (added.status, added.milestone, added.reason) == ("", "", "")
    assert presence(added, "status") == "empty"
    assert presence(added, "milestone") == "cleared"
    assert presence(added, "reason") == "missing"
    run(content, "patch_item", {"id": "task-new", "milestone": "Summer", "reason": ""})
    again = item(content, "task-new")
    assert (presence(again, "milestone"), presence(again, "reason")) == ("set", "empty")
    assert again.cleared == []
    assert presence(item(content, "task-record"), "owner") == "set"


@pytest.mark.parametrize(("value", "presence_after"), [("", "empty"), (None, "cleared")])
def test_a_presence_change_is_reported_under_the_field(
    value: str | None, presence_after: str
) -> None:
    before = museum()
    run(before, "add_item", {"id": "task-new", "title": "New"})
    after = before.model_copy(deep=True)
    run(after, "patch_item", {"id": "task-new", "milestone": value})
    assert presence(item(after, "task-new"), "milestone") == presence_after
    assert changed(before, after) == {"task-new": ["milestone"]}


def test_custom_fields_round_trip_null_and_nested_values() -> None:
    content = museum()
    custom: Data = {"budget": None, "rooms": [1, 2], "nested": {"a": ""}}
    run(content, "patch_item", {"id": "epic-guide", "custom": custom})
    assert item(content, "epic-guide").custom == custom


@pytest.mark.parametrize(
    "field", ["author", "created_at", "updated_at", "archived", "discussion", "cleared", "provided"]
)
def test_protected_fields_cannot_be_patched_or_supplied(field: str) -> None:
    content = museum()
    with pytest.raises(InvalidError, match="Protected field"):
        run(content, "patch_item", {"id": "task-record", field: "spoofed"})
    with pytest.raises(InvalidError, match="Protected field"):
        run(content, "add_item", {"title": "x", field: "spoofed"})


def test_a_local_id_never_changes() -> None:
    content = museum()
    with pytest.raises(InvalidError, match="Protected field"):
        edit(
            content,
            EDITOR,
            Command(action="patch_item", data={"id": "task-record", "cleared": []}),
            NOW,
        )
    run(content, "patch_item", {"id": "task-record", "key": "RENAMED", "title": "Renamed"})
    assert item(content, "task-record").key == "RENAMED"
    with pytest.raises(InvalidError, match="Duplicate ID"):
        run(content, "add_item", {"id": "task-record"})


def test_unknown_fields_are_explicit_errors() -> None:
    with pytest.raises(InvalidError, match="Unknown field colour"):
        run(museum(), "patch_item", {"id": "task-record", "colour": "red"})


def test_unsupported_values_are_explicit_errors() -> None:
    with pytest.raises(ValidationError):
        run(museum(), "patch_item", {"id": "task-record", "kind": "saga"})


def test_add_item_generates_a_local_id_and_trusted_author() -> None:
    content = museum()
    run(content, "add_item", {"title": "Signage", "kind": "task"})
    added = content.items[-1]
    assert added.author == EDITOR.id
    assert added.created_at == NOW
    assert added.id not in {"epic-guide", "task-record", "task-kiosk"}


def test_add_item_with_children_adopts_them() -> None:
    content = museum()
    run(content, "add_item", {"id": "phase-two", "children": ["task-kiosk"]})
    assert item(content, "epic-guide").children == ["task-record"]
    assert item(content, "phase-two").children == ["task-kiosk"]


def test_reparenting_moves_the_child_and_reports_every_affected_field() -> None:
    content = museum()
    run(content, "add_item", {"id": "epic-shop", "kind": "epic", "title": "Gift shop"})
    before = content.model_copy(deep=True)
    run(content, "patch_item", {"id": "epic-shop", "children": ["task-kiosk"]})
    assert item(content, "epic-guide").children == ["task-record"]
    diff = changed(before, content)
    assert diff == {
        "epic-guide": ["children"],
        "epic-shop": ["children"],
        "task-kiosk": ["parent"],
    }
    assert row(content, "task-kiosk")["parent"] == "epic-shop"


def test_a_child_of_an_archived_parent_cannot_be_moved_silently() -> None:
    content = museum()
    run(content, "add_item", {"id": "epic-shop"})
    run(content, "archive_item", {"id": "epic-guide"})
    with pytest.raises(InvalidError, match="Restore the previous parent first"):
        run(content, "link", {"id": "epic-shop", "relation": "children", "target": "task-kiosk"})


def test_archive_keeps_edges_and_shows_diagnostics() -> None:
    content = museum()
    run(content, "archive_item", {"id": "task-record"})
    assert item(content, "epic-guide").children == ["task-record", "task-kiosk"]
    assert item(content, "task-kiosk").blockers == ["task-record"]
    assert "task-kiosk blockers links archived task-record" in warnings(content)
    with pytest.raises(InvalidError, match="Archived item"):
        run(content, "patch_item", {"id": "task-record", "title": "x"})
    with pytest.raises(InvalidError, match="Unexpected fields"):
        run(content, "restore_item", {"id": "task-record", "title": "x"})
    run(content, "restore_item", {"id": "task-record"})
    assert not item(content, "task-record").archived


def test_link_unlink_and_reorder() -> None:
    content = museum()
    run(content, "link", {"id": "task-kiosk", "relation": "related", "target": "epic-guide"})
    with pytest.raises(InvalidError, match="Already linked"):
        run(content, "link", {"id": "task-kiosk", "relation": "related", "target": "epic-guide"})
    run(content, "unlink", {"id": "task-kiosk", "relation": "related", "target": "epic-guide"})
    with pytest.raises(InvalidError, match="Not linked"):
        run(content, "unlink", {"id": "task-kiosk", "relation": "related", "target": "epic-guide"})
    run(content, "reorder_items", {"order": ["task-kiosk", "epic-guide", "task-record"]})
    assert [row.id for row in content.items] == ["task-kiosk", "epic-guide", "task-record"]
    with pytest.raises(InvalidError, match="Order must list every item exactly once"):
        run(content, "reorder_items", {"order": ["task-kiosk"]})


def test_children_link_at_a_position() -> None:
    content = museum()
    run(content, "add_item", {"id": "task-signs"})
    run(
        content,
        "link",
        {"id": "epic-guide", "relation": "children", "target": "task-signs", "position": 0},
    )
    assert item(content, "epic-guide").children == ["task-signs", "task-record", "task-kiosk"]


def test_archived_items_cannot_be_linked() -> None:
    content = museum()
    run(content, "archive_item", {"id": "task-kiosk"})
    with pytest.raises(InvalidError, match="Archived item"):
        run(content, "link", {"id": "task-kiosk", "relation": "related", "target": "epic-guide"})


def test_discussion_is_recorded_with_the_trusted_actor() -> None:
    content = museum()
    run(content, "discuss", {"id": "task-kiosk", "text": "Vendor confirmed."})
    entry = item(content, "task-kiosk").discussion[0]
    assert (entry.actor, entry.at, entry.text) == (EDITOR, NOW, "Vendor confirmed.")
    with pytest.raises(InvalidError, match="Expected discussion text"):
        run(content, "discuss", {"id": "task-kiosk", "text": "x", "actor": "spoof"})


@pytest.mark.parametrize(
    ("action", "data", "error", "message"),
    [
        ("patch_item", {"id": "task-none"}, UnknownError, "Unknown item"),
        ("toggle_task", {"id": "task-record"}, InvalidError, "Expected task index"),
        ("fly", {"id": "task-record"}, InvalidError, "Unknown command"),
    ],
)
def test_bad_item_commands_are_refused(
    action: str, data: Data, error: type[Exception], message: str
) -> None:
    with pytest.raises(error, match=message):
        run(museum(), action, data)


def test_search_filters_items() -> None:
    content = museum()
    run(content, "archive_item", {"id": "task-kiosk"})
    assert [row.id for row in search(content, Filter(kind="task"))] == ["task-record"]
    assert [row.id for row in search(content, Filter(text="PICKER", archived=None))] == [
        "task-kiosk"
    ]
    assert [
        row.id for row in search(content, Filter(label="audio", milestone="Spring opening"))
    ] == [
        "epic-guide",
        "task-record",
    ]
    assert search(content, Filter(status="Done")) == []


def test_the_score_is_transparent_and_stable() -> None:
    content = museum()
    record = row(content, "task-record")
    assert record["score"] == 100
    assert record["missing"] == []
    kiosk = row(content, "task-kiosk")
    criteria = kiosk["criteria"]
    assert isinstance(criteria, list)
    assert [row["id"] for row in criteria if isinstance(row, dict)] == [
        f"C{n}" for n in range(1, 14)
    ]
    assert kiosk["missing"] == [
        "destination",
        "labels",
        "status",
        "scope",
        "acceptance",
        "proof",
        "changes",
        "size",
    ]
    assert kiosk["score"] == 100 * 5 // 13
    assert kiosk["blocks"] == []
    assert record["blocks"] == ["task-kiosk"]


@pytest.mark.parametrize("bullets", [[""], ["   "], ["", "\t"], ["\n"]])
def test_blank_change_bullets_are_not_expected_change_evidence(bullets: list[str]) -> None:
    content = museum()
    content.items[[i.id for i in content.items].index("task-record")].changes = bullets
    record = row(content, "task-record")
    assert record["missing"] == ["changes"]
    assert record["score"] != 100


@pytest.mark.parametrize(
    "link", ["https://", "https:// space.example/x", "https://host:99999/x", "https:///path"]
)
def test_a_file_link_must_be_followable(link: str) -> None:
    content = museum()
    run(content, "patch_item", {"id": "task-record", "file_count": 1, "files": [link]})
    missing = row(content, "task-record")["missing"]
    assert isinstance(missing, list)
    assert "changes" in missing


def test_an_unfollowable_external_link_is_a_warning() -> None:
    content = museum()
    run(content, "patch_item", {"id": "task-record", "external": ["https://"]})
    warnings = report(content)["diagnostics"]
    assert isinstance(warnings, list)
    assert "task-record links https:// with no explicit URL" in warnings


@pytest.mark.parametrize("position", [-1, -(10**6), 3, 10**30, 2**63])
def test_a_link_position_is_bounded(position: int) -> None:
    content = museum()
    with pytest.raises((InvalidError, ValidationError)):
        run(
            content,
            "link",
            {
                "id": "task-kiosk",
                "relation": "related",
                "target": "epic-guide",
                "position": position,
            },
        )


@pytest.mark.parametrize("field", ["file_count", "tokens", "minutes"])
@pytest.mark.parametrize("value", [-1, 10**12 + 1, 10**400])
def test_supplied_counts_are_bounded(field: str, value: int) -> None:
    content = museum()
    with pytest.raises((InvalidError, ValidationError)):
        run(content, "patch_item", {"id": "task-record", field: value})


def test_file_links_are_required_below_ten_files() -> None:
    content = museum()
    run(content, "patch_item", {"id": "task-record", "file_count": 2})
    assert row(content, "task-record")["missing"] == ["changes"]
    run(content, "patch_item", {"id": "task-record", "file_count": 12, "files": []})
    assert row(content, "task-record")["score"] == 100


def test_archived_blockers_fail_the_dependency_criterion() -> None:
    content = museum()
    run(content, "archive_item", {"id": "task-record"})
    missing = row(content, "task-kiosk")["missing"]
    assert isinstance(missing, list)
    assert "dependencies" in missing


def test_preview_escapes_html_and_fetches_nothing() -> None:
    preview = row(museum(), "epic-guide")["preview"]
    assert isinstance(preview, str)
    assert "<script>" not in preview
    assert "&lt;script&gt;" in preview
    assert "<img" not in preview


def test_direct_estimates_are_summed_once() -> None:
    result = report(museum())
    totals = {"items": 2, "minutes": 150, "tokens": 20000}
    assert result["totals"] == totals
    assert row(museum(), "epic-guide")["totals"] == totals
    assert result["milestones"] == {"Spring opening": totals}


def test_unresolved_external_references_stay_explicit() -> None:
    content = museum()
    assert item(content, "task-kiosk").external[1] == "vendor-ticket-unknown"
    assert "task-kiosk links vendor-ticket-unknown with no explicit URL" in warnings(content)


def test_task_numbering_is_ascii_like_the_web() -> None:
    """Shared vector with the web reviewer: a non-ASCII numbered line is not a task."""
    body = "- [ ] a\n\u0663. [ ] b\n- [ ] c"
    assert tasks(body) == [3, len("- [ ] a\n\u0663. [ ] b\n- [")]
    assert toggle(body, 1) == "- [ ] a\n\u0663. [ ] b\n- [x] c"


def test_a_fence_with_trailing_text_does_not_close_the_block() -> None:
    """Shared vector with the web reviewer: only a bare fence (spaces or tabs after) closes."""
    body = "```\n- [ ] hidden\n``` x\n- [ ] still hidden\n```  \n- [ ] shown"
    assert tasks(body) == [body.index("- [ ] shown") + 3]


def test_only_newlines_split_task_lines() -> None:
    """A vertical tab or a Unicode line separator stays inside its line, as on the web."""
    body = "- [ ] a\u2028- [ ] b\n- [ ] c"
    assert tasks(body) == [3, body.index("- [ ] c") + 3]


def test_a_toggle_naming_its_line_fails_closed_on_a_mismatch() -> None:
    body = "- [ ] a\n- [ ] b"
    assert toggle(body, 1, "- [ ] b") == "- [ ] a\n- [x] b"
    with pytest.raises(InvalidError, match="does not match"):
        toggle(body, 1, "- [ ] a")
    content = museum()
    with pytest.raises(InvalidError, match="Expected task index"):
        run(content, "toggle_task", {"id": "task-record", "index": 0, "other": 1})


def test_crlf_text_closes_fences_and_keeps_exact_offsets() -> None:
    """Shared vector with the web reviewer: one trailing "\\r" belongs to the line ending."""
    body = "```\r\n- [ ] hidden\r\n```\r\n- [ ] a\r\n- [x] b\r\n"
    assert tasks(body) == [body.index("- [ ] a") + 3, body.index("- [x] b") + 3]
    assert toggle(body, 1, "- [x] b\r") == body.replace("- [x] b", "- [ ] b")


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (1, True),
        (0, False),
        ({"flag": 1}, {"flag": True}),
        ([0], [False]),
        ({"deep": [{"on": 1}]}, {"deep": [{"on": True}]}),
        ("1", 1),
        ([], {}),
        (None, False),
    ],
)
def test_a_change_of_json_type_is_a_change(old: JsonValue, new: JsonValue) -> None:
    before = museum()
    after = before.model_copy(deep=True)
    before.items[0].custom = {"value": old}
    after.items[0].custom = {"value": new}
    assert changed(before, after) == {before.items[0].id: ["custom"]}
    assert not same(old, new)


def test_values_compare_as_exported() -> None:
    """Whatever an export shows differently is different: number form, key order, list order."""
    assert same([{"a": None, "b": "x"}], [{"a": None, "b": "x"}])
    assert not same({"n": 1}, {"n": 1.0})
    assert not same({"a": 1, "b": 2}, {"b": 2, "a": 1})
    assert not same({"x": {"a": 1, "b": 2}}, {"x": {"b": 2, "a": 1}})
    assert not same([1, 2], [2, 1])
    assert not same({"a": 1}, {"a": 1, "b": ""})
