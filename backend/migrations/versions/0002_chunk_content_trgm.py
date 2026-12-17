"""chunks.content 的 trigram GIN 索引（中文 ILIKE / similarity 关键词召回加速）。

背景：keyword_search 对中文用 `content ILIKE '%词%'` + `similarity(content, query)`，
没有 pg_trgm GIN 索引时会退化为 chunks 全表扫描。模型里已声明同名索引供新库建表，
本迁移负责给已存在的库补齐。
"""
from alembic import op

revision = "0002_chunk_content_trgm"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_chunks_content_trgm "
        "ON chunks USING gin (content gin_trgm_ops)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_chunks_content_trgm")