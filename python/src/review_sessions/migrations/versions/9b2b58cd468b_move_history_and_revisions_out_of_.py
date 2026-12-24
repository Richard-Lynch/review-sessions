"""move history and revisions out of snapshots.

Each snapshot held its session's whole history and every revision, so a session's storage grew
with the square of its writes. Upgrade moves them to ``sessions_events`` and
``sessions_revisions`` (a revision keeps no content when its content is byte-identical to its
version's) and stores each version's remaining document as a checkpoint or a byte-aware patch, as
``adapters/db.py`` describes. Every version is rebuilt from the new rows and compared with the
text it was stored as before its row is rewritten: any difference stops the upgrade.

Downgrade writes each row's original text back exactly: it rebuilds the text, which is the text
``json.dumps`` wrote, or reads it from ``sessions_snapshot_texts`` where the stored text was not
(rows written as ``jsonb`` before records moved to ``json``). It also removes the index rows
the upgrade added (listed in ``sessions_index_added``) for sessions older than
``sessions_index``: only a database that ran the unreleased first revision has those.
"""

import json
from collections.abc import Sequence
from datetime import datetime

import sqlalchemy as sa
from alembic import context, op
from pydantic import JsonValue
from sqlalchemy.dialects import postgresql

from review_sessions.modules.sessions.adapters.history import apply, encoded, patch_bytes, step

revision: str = "9b2b58cd468b"
down_revision: str | Sequence[str] | None = "6d8066f6a0f7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COLUMNS = [
    ("whole", sa.Boolean()),
    ("base", sa.Integer()),
    ("chain_bytes", sa.Integer()),
    ("chain_shift", sa.Integer()),
    ("title", sa.String()),
    ("state", sa.String()),
    ("events", sa.Integer()),
    ("revisions", sa.Integer()),
]
SPLIT = ("history", "revisions")
# Offline SQL cannot rebuild and compare each version: it refuses a database that holds any.
ONLINE_ONLY = """DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM sessions_snapshots) THEN
        RAISE EXCEPTION 'Stored sessions are converted online only: run alembic without --sql';
    END IF;
END $$"""
JSON = postgresql.JSON(astext_type=sa.Text())
snapshots = sa.table(
    "sessions_snapshots",
    sa.column("sid", sa.String()),
    sa.column("version", sa.Integer()),
    sa.column("data", JSON),
    *(sa.column(name, kind) for name, kind in COLUMNS),
)
index = sa.table(
    "sessions_index", sa.column("sid", sa.String()), sa.column("created_at", sa.DateTime())
)
events = sa.table(
    "sessions_events",
    sa.column("sid", sa.String()),
    sa.column("position", sa.Integer()),
    sa.column("data", JSON),
)
revisions = sa.table(
    "sessions_revisions",
    sa.column("sid", sa.String()),
    sa.column("number", sa.Integer()),
    sa.column("version", sa.Integer()),
    sa.column("data", JSON),
)
added = sa.table("sessions_index_added", sa.column("sid", sa.String()))
texts = sa.table(
    "sessions_snapshot_texts",
    sa.column("sid", sa.String()),
    sa.column("version", sa.Integer()),
    sa.column("text", sa.String()),
)


def fail(sid: str, version: int, why: str) -> None:
    msg = f"Cannot move history out of session {sid!r} at version {version}: {why}"
    raise RuntimeError(msg)


def obj(value: JsonValue) -> dict[str, JsonValue]:
    if not isinstance(value, dict):
        msg = "A stored record is a JSON object"
        raise TypeError(msg)
    return value


def items(value: JsonValue) -> list[JsonValue]:
    if not isinstance(value, list):
        msg = "A stored history or revision list is a JSON array"
        raise TypeError(msg)
    return value


def assemble(
    doc: dict[str, JsonValue], history: list[JsonValue], held: list[JsonValue]
) -> dict[str, JsonValue]:
    """A whole session record in the model's field order: revisions after content, history last."""
    record: dict[str, JsonValue] = {}
    for key, value in doc.items():
        record[key] = value
        if key == "content":
            record["revisions"] = held
    record.setdefault("revisions", held)
    record["history"] = history
    return record


def text_of(connection: sa.Connection, sid: str, version: int) -> str:
    query = sa.select(sa.cast(snapshots.c.data, sa.Text())).where(
        snapshots.c.sid == sid, snapshots.c.version == version
    )
    return str(connection.scalar(query))


class Session:
    """One session's conversion, version by version, keeping only the version before."""

    def __init__(self, connection: sa.Connection, sid: str) -> None:
        self.connection, self.sid = connection, sid
        self.doc: dict[str, JsonValue] | None = None  # the previous version's document
        self.rebuilt: JsonValue = None  # the same, replayed from the rows written
        self.history: list[JsonValue] = []
        self.revisions: list[JsonValue] = []  # as rebuilt, contents included
        self.texts = {"history": "[]", "revisions": "[]"}  # the lists before, as JSON
        self.base = self.chain_bytes = self.chain_shift = 0

    def extend(self, version: int, key: str, new: list[JsonValue]) -> None:
        """``new`` starts with the list before, element for element as written.

        ``json.dumps`` joins elements with ``", "``, so the earlier list's text without its
        closing bracket is a prefix of the newer one's, followed by a separator or the end.
        """
        before, after = self.texts[key], encoded(new)
        head = before[:-1]
        follows = after[len(head) : len(head) + 1]
        if not after.startswith(head) or (before != "[]" and follows not in {",", "]"}):
            fail(self.sid, version, f"its {key} does not extend the version before's")
        self.texts[key] = after

    def convert(self, version: int, text: str) -> None:
        record = obj(json.loads(text))
        if not set(SPLIT) <= record.keys():
            fail(self.sid, version, "it is not a whole session")
        history, held = items(record["history"]), items(record["revisions"])
        self.extend(version, "history", history)
        self.extend(version, "revisions", held)
        doc = {key: value for key, value in record.items() if key not in SPLIT}
        self.write_history(version, doc, history, held)
        self.write_document(version, doc, len(history), len(held))
        # The session model fixes the order of these top-level keys: everything below them
        # must read back exactly, and the whole text too unless it is kept for downgrade.
        rebuilt = assemble(obj(self.rebuilt), history, held)
        if encoded(rebuilt) == text:  # the usual case: the whole text, exactly
            self.history, self.revisions = history, held
            return
        if rebuilt.keys() != record.keys() or any(
            encoded(rebuilt[key]) != encoded(record[key]) for key in record
        ):
            fail(self.sid, version, "it does not rebuild to the text it was stored as")
        # Not the text json.dumps writes (a row stored as jsonb): kept for downgrade.
        row = {"sid": self.sid, "version": version, "text": text}
        self.connection.execute(sa.insert(texts).values(row))
        self.history, self.revisions = history, held

    def write_history(
        self,
        version: int,
        doc: dict[str, JsonValue],
        history: list[JsonValue],
        held: list[JsonValue],
    ) -> None:
        start = len(self.history)
        for position, event in enumerate(history[start:], start + 1):
            row = {"sid": self.sid, "position": position, "data": obj(event)}
            self.connection.execute(sa.insert(events).values(row))
        shared = encoded(doc.get("content"))
        for number, raw in enumerate(held[len(self.revisions) :], len(self.revisions) + 1):
            data = dict(obj(raw))
            if encoded(data.get("content")) == shared:
                data["content"] = None
            row = {"sid": self.sid, "number": number, "version": version, "data": data}
            self.connection.execute(sa.insert(revisions).values(row))

    def write_document(
        self, version: int, doc: dict[str, JsonValue], held_events: int, held: int
    ) -> None:
        size = len(encoded(doc))
        patch, shifted = (None, 0) if self.doc is None else step(self.doc, doc)
        added = 0 if patch is None else patch_bytes(patch)
        whole = (
            patch is None or self.chain_bytes + added >= size or self.chain_shift + shifted >= size
        )
        if whole:
            self.base, self.chain_bytes, self.chain_shift = version, 0, 0
            self.rebuilt = json.loads(encoded(doc))
        else:
            self.chain_bytes += added
            self.chain_shift += shifted
            self.rebuilt, _ = apply(self.rebuilt, list(patch or []))
        values = {
            "data": doc if whole else list(patch or []),
            "whole": whole,
            "base": self.base,
            "chain_bytes": self.chain_bytes,
            "chain_shift": self.chain_shift,
            "title": doc.get("title"),
            "state": doc.get("state"),
            "events": held_events,
            "revisions": held,
        }
        self.connection.execute(
            sa.update(snapshots)
            .where(snapshots.c.sid == self.sid, snapshots.c.version == version)
            .values(values)
        )
        self.doc = doc


def convert(connection: sa.Connection) -> None:
    sids = connection.scalars(sa.select(snapshots.c.sid).distinct().order_by(snapshots.c.sid))
    for sid in list(sids):
        query = sa.select(snapshots.c.version).where(snapshots.c.sid == sid)
        versions = list(connection.scalars(query.order_by(snapshots.c.version)))
        if connection.scalar(sa.select(index.c.sid).where(index.c.sid == sid)) is None:
            # A session older than the index: give it its row, created when it was.
            first = items(obj(json.loads(text_of(connection, sid, versions[0])))["history"])
            if not first:
                fail(sid, versions[0], "it has no history")
            at = datetime.fromisoformat(str(obj(first[0]).get("at")))
            connection.execute(sa.insert(index).values(sid=sid, created_at=at))
            connection.execute(sa.insert(added).values(sid=sid))
        session = Session(connection, sid)
        for version in versions:
            session.convert(version, text_of(connection, sid, version))


def restore(connection: sa.Connection) -> None:
    """Every row's document back to the whole session text it was stored as.

    Index rows the upgrade added go too. The events and revisions they hold rows of are dropped
    with their tables afterwards, so they are removed first: they reference the index.
    """
    kept = {
        (row.sid, row.version): row.text
        for row in connection.execute(sa.select(texts.c.sid, texts.c.version, texts.c.text))
    }
    sids = connection.scalars(sa.select(snapshots.c.sid).distinct().order_by(snapshots.c.sid))
    for sid in list(sids):
        history = [
            row.data
            for row in connection.execute(
                sa.select(events.c.data).where(events.c.sid == sid).order_by(events.c.position)
            )
        ]
        stored = list(
            connection.execute(
                sa.select(revisions).where(revisions.c.sid == sid).order_by(revisions.c.number)
            )
        )
        held: list[JsonValue] = []
        doc: JsonValue = None
        query = sa.select(snapshots).where(snapshots.c.sid == sid).order_by(snapshots.c.version)
        for row in list(connection.execute(query)):
            doc = json.loads(encoded(row.data)) if row.whole else apply(doc, row.data)[0]
            current = obj(doc)
            for revision in stored[len(held) : row.revisions]:
                data = dict(obj(revision.data))
                if data.get("content") is None:
                    data["content"] = json.loads(encoded(current["content"]))
                held.append(data)
            record = assemble(current, history[: row.events], held[: row.revisions])
            original = kept.get((sid, row.version))
            text = original if original is not None else encoded(record)
            update = sa.update(snapshots).where(
                snapshots.c.sid == sid, snapshots.c.version == row.version
            )
            connection.execute(update.values(data=sa.cast(sa.literal(text), JSON)))
    gone = sa.select(added.c.sid)
    connection.execute(sa.delete(events).where(events.c.sid.in_(gone)))
    connection.execute(sa.delete(revisions).where(revisions.c.sid.in_(gone)))
    connection.execute(sa.delete(index).where(index.c.sid.in_(gone)))


def upgrade() -> None:
    """Upgrade schema."""
    # ### commands auto generated by Alembic - please adjust! ###
    op.create_table(
        "sessions_snapshot_texts",
        sa.Column("sid", sa.String(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("text", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("sid", "version", name=op.f("pk_sessions_snapshot_texts")),
    )
    op.create_table(
        "sessions_index_added",
        sa.Column("sid", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("sid", name=op.f("pk_sessions_index_added")),
    )
    op.create_table(
        "sessions_events",
        sa.Column("sid", sa.String(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("data", postgresql.JSON(astext_type=sa.Text()), nullable=False),
        sa.ForeignKeyConstraint(
            ["sid"],
            ["sessions_index.sid"],
            name=op.f("fk_sessions_events_sid_sessions_index"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("sid", "position", name=op.f("pk_sessions_events")),
    )
    op.create_table(
        "sessions_revisions",
        sa.Column("sid", sa.String(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("data", postgresql.JSON(astext_type=sa.Text()), nullable=False),
        sa.ForeignKeyConstraint(
            ["sid"],
            ["sessions_index.sid"],
            name=op.f("fk_sessions_revisions_sid_sessions_index"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("sid", "number", name=op.f("pk_sessions_revisions")),
    )
    for name, kind in COLUMNS:
        op.add_column("sessions_snapshots", sa.Column(name, kind, nullable=True))
    if context.is_offline_mode():
        op.execute(ONLINE_ONLY)
    else:
        convert(op.get_bind())
    for name, kind in COLUMNS:
        op.alter_column("sessions_snapshots", name, existing_type=kind, nullable=False)
    # ### end Alembic commands ###


def downgrade() -> None:
    """Downgrade schema."""
    # ### commands auto generated by Alembic - please adjust! ###
    if context.is_offline_mode():
        op.execute(ONLINE_ONLY)
    else:
        restore(op.get_bind())
    for name, _ in reversed(COLUMNS):
        op.drop_column("sessions_snapshots", name)
    op.drop_table("sessions_revisions")
    op.drop_table("sessions_events")
    op.drop_table("sessions_snapshot_texts")
    op.drop_table("sessions_index_added")
    # ### end Alembic commands ###
