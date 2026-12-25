import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.script import ScriptDirectory

from tests.pg.conftest import BRAINS


@pytest.mark.parametrize("name", BRAINS)
async def test_schema_is_current(pg_brain, name):
    from src.core.db import get_session_factory

    pg_brain(name)
    head = ScriptDirectory.from_config(Config(f"src/brains/{name}/alembic.ini")).get_current_head()
    async with get_session_factory()() as session:
        assert await session.scalar(sa.text("SELECT version_num FROM alembic_version")) == head
