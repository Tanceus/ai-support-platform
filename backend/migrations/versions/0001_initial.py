"""Initial schema."""

from pathlib import Path

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    sql = (Path(__file__).parent.parent / "sql" / "0001_initial.sql").read_text(encoding="utf-8")
    # The script has many statements, which only asyncpg's simple protocol accepts in one call.
    raw = op.get_bind().connection.dbapi_connection
    raw.run_async(lambda conn: conn.execute(sql))  # type: ignore[union-attr]


def downgrade() -> None:
    raise NotImplementedError("Restore from backup instead of downgrading the initial schema.")
