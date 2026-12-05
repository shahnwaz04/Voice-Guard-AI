"""Add durable conversation and batch job tables without altering existing rows."""

from alembic import op

revision = "20261205_01"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    from app.database.session import Base
    import app.models

    Base.metadata.create_all(bind=op.get_bind(), checkfirst=True)


def downgrade() -> None:
    raise RuntimeError(
        "This additive migration cannot be downgraded automatically because audit data must be preserved."
    )
