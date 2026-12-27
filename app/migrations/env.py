from alembic import context

from app.config import load_settings
from app.db import make_engine
from app.models import Base

engine = context.config.attributes.get("engine") or make_engine(load_settings().database_path)

with engine.connect() as connection:
    context.configure(
        connection=connection,
        target_metadata=Base.metadata,
        render_as_batch=True,  # SQLite cannot alter most things in place
        user_module_prefix="app.models.",
    )
    with context.begin_transaction():
        context.run_migrations()
