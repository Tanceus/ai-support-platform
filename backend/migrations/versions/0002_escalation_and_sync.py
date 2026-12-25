"""One open escalation per conversation, and indexes for analytics."""

from pathlib import Path

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    folder = Path(__file__).parent.parent / "sql"
    sql = (folder / "0002_escalation_and_sync.sql").read_text(encoding="utf-8")
    raw = op.get_bind().connection.dbapi_connection
    raw.run_async(lambda conn: conn.execute(sql))  # type: ignore[union-attr]


def downgrade() -> None:
    op.execute("DROP INDEX escalations_one_open_idx, messages_time_idx")
    op.execute("DROP INDEX agent_turns_conversation_idx")
