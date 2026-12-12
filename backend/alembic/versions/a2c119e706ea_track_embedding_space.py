"""Track the embedding space for each document chunk."""

import sqlalchemy as sa
from alembic import op

revision = "a2c119e706ea"
down_revision = "6229d20c7056"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("document_chunks", sa.Column("embedding_space", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("document_chunks", "embedding_space")
