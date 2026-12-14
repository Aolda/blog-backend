"""Add durable publication jobs and deployed post snapshots."""

from alembic import op
import sqlalchemy as sa

revision = "f4c891d26e70"
down_revision = "ab42d13f6c09"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("posts", sa.Column("published_snapshot", sa.JSON(), nullable=True))
    op.create_table(
        "publications",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("post_id", sa.Integer(), sa.ForeignKey("posts.id"), nullable=False),
        sa.Column("slug", sa.String(255), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("active_slot", sa.Integer(), unique=True, nullable=True),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.Column("content_sha", sa.String(40), nullable=True),
        sa.Column("run_id", sa.BigInteger(), nullable=True),
        sa.Column("error", sa.String(255), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_publications_post_id", "publications", ["post_id"])


def downgrade() -> None:
    op.drop_index("ix_publications_post_id", table_name="publications")
    op.drop_table("publications")
    op.drop_column("posts", "published_snapshot")
