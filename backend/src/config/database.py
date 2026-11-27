from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from .settings import DATABASE_URL


class Base(DeclarativeBase):
    pass


def make_engine(url: str | None = None):
    database_url = url or DATABASE_URL
    new_engine = create_engine(
        database_url,
        pool_pre_ping=True,
        connect_args={'timeout': 30} if database_url.startswith('sqlite') else {},
    )
    if new_engine.dialect.name == 'sqlite':
        @event.listens_for(new_engine, 'connect')
        def configure_sqlite(connection, _):
            connection.execute('PRAGMA foreign_keys = ON')
            connection.execute('PRAGMA busy_timeout = 30000')
    return new_engine


engine = make_engine()
Session = sessionmaker(bind=engine, expire_on_commit=False)


@event.listens_for(engine, 'connect')
def configure_sqlite(connection, _):
    # make_engine 已为新建引擎挂接 pragma；保留模块级监听以兼容直接导入 engine 的代码。
    if engine.dialect.name == 'sqlite':
        connection.execute('PRAGMA foreign_keys = ON')
        connection.execute('PRAGMA busy_timeout = 30000')


def session_scope():
    with Session() as session:
        yield session
