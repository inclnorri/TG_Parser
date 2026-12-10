from alembic import context
from sqlalchemy import create_engine

from apartment_radar.settings import Settings
from apartment_radar.storage.models import metadata
from apartment_radar.storage.repository import database_url

config = context.config
url = config.attributes.get("database_url") or database_url(Settings().data_dir)
with create_engine(url).begin() as connection:
    if connection.dialect.name == "sqlite":
        connection.exec_driver_sql("BEGIN IMMEDIATE")
    context.configure(connection=connection, target_metadata=metadata)
    with context.begin_transaction():
        context.run_migrations()
