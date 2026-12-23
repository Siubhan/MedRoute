import os
import secrets
import subprocess
import sys
import pytest
from medroute.db import make_engine, make_session_factory
from medroute.seed import seed_demo
from medroute.settings import Settings

@pytest.fixture(scope="session")
def demo_credentials():
    return ({c:secrets.token_hex(32) for c in "ABCD"},secrets.token_hex(32))

@pytest.fixture(scope="session")
def demo_databases(demo_credentials):
    urls={c:os.getenv(f"TEST_DATABASE_{c}") for c in "AB"}
    if not all(urls.values()):
        pytest.skip("Set TEST_DATABASE_A and TEST_DATABASE_B for PostgreSQL acceptance tests")
    assert urls["A"] != urls["B"],"The two MIS must use independent databases"
    result={}
    for c,url in urls.items():
        env={**os.environ,"MEDROUTE_DATABASE_URL":url}
        subprocess.run([sys.executable,"-m","alembic","upgrade","head"],env=env,check=True)
        engine=make_engine(url)
        sessions=make_session_factory(engine)
        tokens,password=demo_credentials
        with sessions.begin() as db:
            assert seed_demo(db,c,tokens,password)
        with sessions.begin() as db:
            assert not seed_demo(db,c,tokens,password)
        result[c]=(Settings(c,url),engine,sessions)
    yield result
    for _,engine,_ in result.values():
        engine.dispose()
