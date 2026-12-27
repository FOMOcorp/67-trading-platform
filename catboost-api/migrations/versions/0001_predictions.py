"""Создать историю предсказаний и журнал запросов."""

import sqlalchemy as sa
from alembic import op

revision = "0001_predictions"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE SCHEMA IF NOT EXISTS catboost")
    op.create_table(
        "predictions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("symbol", sa.Text(), nullable=False),
        sa.Column("as_of", sa.DateTime(timezone=True), nullable=False),
        sa.Column("target_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("horizon_minutes", sa.Integer(), nullable=False),
        sa.Column("forecast_log_return_x100", sa.Float(), nullable=False),
        sa.Column("direction", sa.Text(), nullable=False),
        sa.Column("model_version", sa.Text(), nullable=False),
        sa.Column("news_model_version", sa.Text(), nullable=False),
        sa.Column("positive_news_count_4h", sa.Integer(), nullable=False),
        sa.Column("neutral_news_count_4h", sa.Integer(), nullable=False),
        sa.Column("negative_news_count_4h", sa.Integer(), nullable=False),
        sa.Column("market_features", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        schema="catboost",
    )
    op.create_table(
        "forward_calls",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("status_code", sa.Integer(), nullable=False),
        sa.Column("latency_ms", sa.Float(), nullable=False),
        schema="catboost",
    )


def downgrade() -> None:
    op.drop_table("forward_calls", schema="catboost")
    op.drop_table("predictions", schema="catboost")
