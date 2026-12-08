"""Tamper-evident audit log.

dow_audit_events gains seq, prev_hash and hash (a hash chain, see app.gateway.audit_chain); dow_audit_head holds
the chain head in one row that every writer updates first, so concurrent writers form one chain. Events written
before this revision stay unchained.

Revision ID: 0012_audit_chain
Revises: 0011_twin_fail_closed
Create Date: 2026-12-08
"""
from alembic import op
import sqlalchemy as sa

revision = "0012_audit_chain"
down_revision = "0011_twin_fail_closed"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("dow_audit_events") as t:
        t.add_column(sa.Column("seq", sa.BigInteger(), nullable=True))
        t.add_column(sa.Column("prev_hash", sa.String(64), nullable=True))
        t.add_column(sa.Column("hash", sa.String(64), nullable=True))
        t.create_unique_constraint("uq_dow_audit_seq", ["seq"])
    head = op.create_table(
        "dow_audit_head",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("seq", sa.BigInteger(), nullable=False),
        sa.Column("hash", sa.String(64), nullable=False),
    )
    op.bulk_insert(head, [{"id": 1, "seq": 0, "hash": "0" * 64}])


def downgrade() -> None:
    op.drop_table("dow_audit_head")
    with op.batch_alter_table("dow_audit_events") as t:
        t.drop_constraint("uq_dow_audit_seq", type_="unique")
        t.drop_column("hash")
        t.drop_column("prev_hash")
        t.drop_column("seq")
