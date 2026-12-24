"""Durable acquisition fencing for external agent runs.

Revision ID: 202610180001
Revises: 202608100001
"""
from alembic import op

revision = "202610180001"
down_revision = "202608100001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # IF NOT EXISTS also supports initial installations whose metadata includes
    # this additive table. No current scheduler row or user data is modified.
    op.execute("""CREATE TABLE IF NOT EXISTS b1_agent_run_leases (
        owner varchar(128) NOT NULL,
        acquisition_id varchar(128) NOT NULL,
        state varchar(32) NOT NULL,
        epoch integer,
        runtime varchar(64) NOT NULL,
        model varchar(256) NOT NULL,
        created_at timestamptz NOT NULL,
        updated_at timestamptz NOT NULL,
        PRIMARY KEY (owner, acquisition_id)
    )""")
    op.execute("CREATE INDEX IF NOT EXISTS b1_agent_run_active_idx ON b1_agent_run_leases (owner, epoch, state)")


def downgrade() -> None:
    raise RuntimeError("Retain terminal run records on application rollback; schema downgrade is disabled")
