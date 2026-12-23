"""Fictional fixtures: a museum audio-guide epic, its actors, and clocks for the tests."""

from datetime import datetime, timedelta

from review_sessions.modules.sessions.domain.models import (
    Actor,
    Attachment,
    Card,
    Content,
    Form,
    Item,
    Project,
    Reference,
)
from tests.conftest import NOW

OWNER = Actor(id="ada.owner", kind="human")
EDITOR = Actor(id="ben.editor", kind="human")
REVIEWER = Actor(id="cleo.reviewer", kind="human")
READER = Actor(id="dev.reader", kind="human")
AGENT = Actor(id="drafting-agent", kind="agent")
OUTSIDER = Actor(id="eve.outsider", kind="human")

BODY = """# Audio guide for the east wing

Visitors pick a *tour* from the kiosk. Ünïcödé stays intact: 美術館 🎧.

- [ ] Record narration
- [x] Draft the script
  - [ ] Nested: review pronunciation

```markdown
- [ ] not a task: inside a fence
```

| Room | Minutes |
| ---- | ------- |
| 3    | 4       |

See [the floor plan](https://example.org/plan) and @curator, related to #12.
<script>alert("never run")</script>
<img src="https://example.org/tracker.png">
"""


class TickingClock:
    """A ``Clock`` double that moves one second on each call, so every write has its own time."""

    def __init__(self, start: datetime = NOW) -> None:
        self.at = start

    def now(self) -> datetime:
        self.at += timedelta(seconds=1)
        return self.at


def question() -> Content:
    """The smallest review: one question citing one reference."""
    return Content(
        title="Open the east wing on Sundays?",
        cards=[
            Card(
                id="q-sunday",
                title="Open on Sundays from March?",
                body="Staff rota allows it from March.",
                recommendation="Yes, from the first Sunday in March.",
                alternatives=["Wait until summer"],
                evidence=["ref-rota"],
            )
        ],
        references=[
            Reference(
                id="ref-rota",
                title="Staff rota 2027",
                locator="https://example.org/rota",
                version="v3",
                excerpt="Two guides are free on Sundays.",
            )
        ],
    )


def epic_items() -> list[Item]:
    """An epic with two children, one dependency, a form, typed project values and rich text."""
    return [
        Item(
            id="epic-guide",
            key="GUIDE",
            kind="epic",
            title="East wing audio guide",
            body=BODY,
            owner="ada.owner",
            repository="museum/visitor-apps",
            labels=["epic", "audio"],
            milestone="Spring opening",
            children=["task-record", "task-kiosk"],
            projects=[Project(name="Visitor experience", fields={"status": "Todo", "points": 8})],
            form=Form(
                id="epic-form",
                version="2",
                definitions={"audience": {"type": "dropdown", "options": ["all", "kids"]}},
                answers={"audience": "all"},
            ),
            custom={"sponsor": "Friends of the museum", "budget": None},
            attachments=[
                Attachment(
                    name="floor-plan.pdf",
                    media_type="application/pdf",
                    locator="attachments/floor-plan.pdf",
                    digest="sha256:1f2e",
                )
            ],
            evidence=["ref-plan"],
            accounting="rollup",
        ),
        Item(
            id="task-record",
            key="GUIDE-1",
            kind="task",
            title="Record narration",
            body="- [ ] Book the studio\n- [ ] Record room 3\n",
            owner="ben.editor",
            repository="museum/visitor-apps",
            labels=["audio"],
            milestone="Spring opening",
            status="Todo",
            scope="Narration for rooms 1 to 5.",
            acceptance=["Each room has a clip under five minutes"],
            proof=["Clips listed in the release notes"],
            changes=["Add clips"],
            file_count=1,
            files=["https://example.org/museum/visitor-apps/blob/main/clips.json"],
            size="M",
            tokens=12000,
            minutes=90,
        ),
        Item(
            id="task-kiosk",
            key="GUIDE-2",
            kind="task",
            title="Kiosk tour picker",
            owner="ben.editor",
            milestone="Spring opening",
            blockers=["task-record"],
            external=["https://example.org/vendor/kiosk/issues/7", "vendor-ticket-unknown"],
            tokens=8000,
            minutes=60,
        ),
    ]


def stamped(items: list[Item]) -> list[Item]:
    """Fixed creation times (records compare exactly) and ``provided`` as add_item records it."""
    return [
        item.model_copy(
            update={
                "created_at": NOW,
                "updated_at": NOW,
                "provided": sorted(item.model_fields_set - {"id"}),
            }
        )
        for item in items
    ]


def museum() -> Content:
    content = question()
    content.title = "Spring opening backlog"
    content.references.append(
        Reference(
            id="ref-plan",
            title="Floor plan",
            locator="https://example.org/plan",
            version="sha256:9a8b",
        )
    )
    content.items = stamped(epic_items())
    return content
