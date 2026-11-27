from sqlalchemy import inspect, text

from src.config import database as db_config
from src.models import account, dataset, fitting, review, run  # noqa: F401


_ADDED_COLUMNS = {
    'reviews': [('trial_snapshot', 'JSON')],
}


def _add_missing_columns():
    engine = db_config.engine
    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())
    with engine.begin() as connection:
        for table, columns in _ADDED_COLUMNS.items():
            if table not in existing_tables:
                continue
            present = {column['name'] for column in inspector.get_columns(table)}
            for name, ddl in columns:
                if name not in present:
                    connection.execute(text(f'ALTER TABLE {table} ADD COLUMN {name} {ddl}'))


def bootstrap():
    # 每次调用时读取 db_config.engine，允许测试临时重绑定 Session/engine。
    db_config.Base.metadata.create_all(db_config.engine)
    _add_missing_columns()
