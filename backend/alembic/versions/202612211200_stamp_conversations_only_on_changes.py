"""Stamp a conversation as changed only when a person changes it.

The application sets `sessions.updated_at` in each of its own writes. The trigger
set it in every write, so a retention run that cleared a name or removed an old
question moved the conversation to the day of the run.
"""

from alembic import op

revision = "202612211200"
down_revision = "202612201200"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS update_session_modtime ON sessions")


def downgrade() -> None:
    op.execute(
        """
        CREATE TRIGGER update_session_modtime
        BEFORE UPDATE ON sessions
        FOR EACH ROW EXECUTE FUNCTION update_updated_at_column()
        """
    )
