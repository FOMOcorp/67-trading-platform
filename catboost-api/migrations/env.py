from collections.abc import Mapping
from typing import Literal

from alembic import context

from prediction_api.config import database_engine
from prediction_api.database import SCHEMA, Base

ParentName = Literal["schema_name", "table_name", "schema_qualified_table_name"]


def include_name(name: str | None, type_: str, parent_names: Mapping[ParentName, str | None]) -> bool:
    if type_ == "schema":
        return name == SCHEMA
    if type_ == "table":
        return parent_names["schema_qualified_table_name"] in Base.metadata.tables
    return True


engine = database_engine()
try:
    with engine.connect() as connection:
        context.configure(
            connection=connection, target_metadata=Base.metadata, include_schemas=True,
            include_name=include_name, version_table="catboost_api_alembic_version",
        )
        with context.begin_transaction():
            context.run_migrations()
finally:
    engine.dispose()
