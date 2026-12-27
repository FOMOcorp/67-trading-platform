from alembic import context

from news_features.config import database_engine
from news_features.storage import Base, FEATURE_SCHEMA


def include_name(name, type_, parent_names):
    if type_ == "schema":
        return name == FEATURE_SCHEMA
    if type_ == "table":
        return parent_names["schema_qualified_table_name"] in Base.metadata.tables
    return True


engine = database_engine()
options = {
    "target_metadata": Base.metadata,
    "include_schemas": True,
    "include_name": include_name,
    "version_table": "news_features_alembic_version",
}
try:
    if context.is_offline_mode():
        context.configure(dialect_name=engine.dialect.name, literal_binds=True, **options)
        with context.begin_transaction():
            context.run_migrations()
    else:
        with engine.connect() as connection:
            context.configure(connection=connection, **options)
            with context.begin_transaction():
                context.run_migrations()
finally:
    engine.dispose()
