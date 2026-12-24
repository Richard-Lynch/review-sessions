"""record each create's retry key.

Revision ID: f1a281d1352e
Revises: 9b2b58cd468b
Create Date: 2026-12-24 22:07:43.223052

A create's session ID was a version-5 UUID derived from its actor-scoped retry key, and a retry
found its session by deriving the ID again. Creates now take a random ID
(https://github.com/Richard-Lynch/review-sessions/issues/19), and a retry finds its session
through ``sessions_creates``, which maps the scoped key to the session its create made.

Upgrade records every create the service made before: a version 1 whose first history event is
a ``create`` this server recorded (not ``imported``), under a plain scoped key (every import
stores its version 1 under ``"<key>:1"``, a one-version package included, since the import adds
its own event as a later version), and whose session ID is that key's derivation, the only way a
retry could ever have found it. Either of the first two tests alone excludes every import the
service wrote; both stay, for rows written otherwise. A session that passes the first
tests but not the last could never have been found by a retry, so it gets no row, as before;
the upgrade prints to stderr how many it recorded and skipped, and names none. Offline SQL
cannot derive IDs, so it refuses a database that holds any session.

Downgrade drops the table and changes nothing else. A create made after the upgrade has a
random ID, so after a downgrade a retry of it derives an ID that does not exist and makes a
second session; upgrading again does not record it either (its ID is not its key's
derivation, so it is counted as skipped), and a retry then makes a second session too. Nothing
is lost or changed. A downgrade is an operator's deliberate act, never something the service
does.

Stop the old server before upgrading. A server still on the old code after this revision has
run keeps creating at derived IDs with no receipt, so once the new code serves, a retry of such
a create makes a second session. Stop, migrate, start: nothing goes wrong.
"""

import sys
from collections.abc import Sequence
from uuid import NAMESPACE_URL, uuid5

import sqlalchemy as sa
from alembic import context, op

revision: str = "f1a281d1352e"
down_revision: str | Sequence[str] | None = "9b2b58cd468b"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Each version 1 that a create of this server may have made, with its key and digest.
CANDIDATES = sa.text(
    "SELECT s.retry_key, s.sid, s.digest FROM sessions_snapshots s"
    " JOIN sessions_events e ON e.sid = s.sid AND e.position = 1"
    " WHERE s.version = 1 AND e.data->>'action' = 'create'"
    " AND (e.data->>'imported')::boolean IS NOT TRUE"
    " AND strpos(s.retry_key, ':') = 0"
)
ONLINE_ONLY = """DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM sessions_snapshots) THEN
        RAISE EXCEPTION 'Create receipts are recorded online only: run alembic without --sql';
    END IF;
END $$"""
creates = sa.table(
    "sessions_creates",
    sa.column("retry_key", sa.String()),
    sa.column("sid", sa.String()),
    sa.column("digest", sa.String()),
)


def derived(key: str) -> str:
    """The ID a create under ``key`` took before this revision (the old derivation, frozen here).

    Returns:
        The version-5 UUID, as text.
    """
    return str(uuid5(NAMESPACE_URL, "review-session:" + key))


def record(connection: sa.Connection) -> None:
    """Write a receipt for each create the service made; say how many, and how many it skipped."""
    rows = list(connection.execute(CANDIDATES))
    made = [
        {"retry_key": row.retry_key, "sid": row.sid, "digest": row.digest}
        for row in rows
        if derived(row.retry_key) == row.sid
    ]
    if made:
        connection.execute(sa.insert(creates), made)
    skipped = len(rows) - len(made)
    said = (
        f"Recorded {len(made)} create receipt{'' if len(made) == 1 else 's'}; skipped"
        f" {skipped} session{'' if skipped == 1 else 's'} whose ID is not its retry key's"
        " derivation"
    )
    # Nothing configures logging on the migration command, so the counts go to stderr, where a
    # skip is always seen (as migrations/reset.py reports).
    print(said, file=sys.stderr)  # ruff: ignore[print] the migration's own report


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "sessions_creates",
        sa.Column("retry_key", sa.String(), nullable=False),
        sa.Column("sid", sa.String(), nullable=False),
        sa.Column("digest", sa.String(), nullable=False),
        sa.ForeignKeyConstraint(
            ["sid"],
            ["sessions_index.sid"],
            name=op.f("fk_sessions_creates_sid_sessions_index"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("retry_key", name=op.f("pk_sessions_creates")),
    )
    if context.is_offline_mode():
        op.execute(ONLINE_ONLY)
    else:
        record(op.get_bind())


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table("sessions_creates")
