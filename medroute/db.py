from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

def make_engine(url):
    # Не записывать параметры запросов или данные подключения в журнал.
    return create_engine(url, pool_pre_ping=True, hide_parameters=True, echo=False)

def make_session_factory(engine):
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
