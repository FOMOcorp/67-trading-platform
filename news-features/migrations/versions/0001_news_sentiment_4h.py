"""Create the 4-hour news sentiment feature table."""

import sqlalchemy as sa
from alembic import op

revision = "0001_news_sentiment_4h"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE SCHEMA IF NOT EXISTS features")
    op.create_table(
        "news_sentiment_4h",
        sa.Column("window_end", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("window_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("positive_count", sa.Integer(), nullable=False),
        sa.Column("neutral_count", sa.Integer(), nullable=False),
        sa.Column("negative_count", sa.Integer(), nullable=False),
        sa.Column("model_version", sa.Text(), nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "positive_count >= 0 AND neutral_count >= 0 AND negative_count >= 0",
            name="news_sentiment_nonnegative_counts",
        ),
        schema="features",
    )


def downgrade() -> None:
    op.drop_table("news_sentiment_4h", schema="features")
