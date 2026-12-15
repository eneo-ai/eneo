"""Give a flow a time for the files uploaded to its runs

A flow may choose, in hours, when a file given to one of its runs is removed.
The run stays until its own time, and the step that received the file records
when the file went. No flow has a time after the upgrade and no step is marked.

Revision ID: 202612071000
Revises: 202612021000
"""

import sqlalchemy as sa

from alembic import op

revision = "202612071000"
down_revision = "202612021000"
branch_labels = None
depends_on = None

_HOURS_CHECK = "ck_flows_flow_run_input_file_retention_hours_range"


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column(
        "flows",
        sa.Column("flow_run_input_file_retention_hours", sa.Integer(), nullable=True),
    )
    op.create_check_constraint(
        _HOURS_CHECK,
        "flows",
        "flow_run_input_file_retention_hours IS NULL OR "
        "(flow_run_input_file_retention_hours >= 1 "
        "AND flow_run_input_file_retention_hours <= 61320)",
    )
    op.add_column(
        "flow_step_results",
        sa.Column(
            "runtime_input_files_removed_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_column("flow_step_results", "runtime_input_files_removed_at")
    op.drop_constraint(_HOURS_CHECK, "flows", type_="check")
    op.drop_column("flows", "flow_run_input_file_retention_hours")
