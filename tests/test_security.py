import os
from datetime import timedelta
from uuid import uuid4
import pytest
from fastapi.testclient import TestClient
from medroute.app import create_app
from medroute.auth import utcnow
from medroute.limits import MAX_BODY,RateLimiter
from medroute.peer import retry_delay
from medroute.models import LocalSession
from medroute.wire import parse_datetime
from tests.test_booking import headers,body,new_slot

def test_bounded_rate_limiter():
    t=[0];limiter=RateLimiter(max_keys=2,clock=lambda:t[0])
    assert limiter.allow("a",2) and limiter.allow("a",2)
    assert not limiter.allow("a",2)
    assert limiter.allow("b",2) and not limiter.allow("c",2)
    t[0]=61
    assert limiter.allow("c",2)

def test_login_rate_limit_and_body_size(demo_databases,demo_credentials):
    tokens,_=demo_credentials
    settings,_,sessions=demo_databases["B"]
    with TestClient(create_app(settings)) as client:
        for i in range(12):
            assert client.post("/local/login",json={}).status_code==400
        r=client.post("/local/login",json={})
        assert r.status_code==429 and r.headers["retry-after"]=="60"
        r=client.post("/v1/organizations/MO-B/appointments",
                      headers={**headers(tokens,key=uuid4()),"Content-Type":"application/json"},
                      content=b"x"*(MAX_BODY+1))
        assert r.status_code==400 and r.json()["code"]=="INVALID_REQUEST"
        assert r.headers["content-type"].startswith("application/problem+json")
        for path in ("/","/healthz"):
            r=client.get(path)
            assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
            assert r.headers["x-content-type-options"]=="nosniff"
        r=client.post("/v1/organizations/MO-B/appointments",headers=headers(tokens,key=uuid4()),
                      json={"password":"SYNTHETIC_TEST_SECRET"})
        assert r.status_code==400 and "SYNTHETIC_TEST_SECRET" not in r.text

@pytest.mark.parametrize("value",["1234567890","2026-01-01","2026-01-01T10:00:00","2026-01-01T10:00","2026-01-01T10:00:00Zjunk"])
def test_strict_wire_timestamp(value):
    with pytest.raises(ValueError):parse_datetime(value)
    assert parse_datetime("2027-01-01T10:00:00+03:00").utcoffset() is not None

def test_retry_delay():
    import httpx
    assert retry_delay(httpx.Response(429,headers={"Retry-After":"60"}))==60
    assert retry_delay(httpx.Response(503,headers={"Retry-After":"bad"}))==5

def test_revoked_local_session_actor(demo_databases,demo_credentials):
    from medroute.models import LocalUser
    from medroute.auth import digest
    from sqlalchemy import select
    _,password=demo_credentials
    settings,_,sessions=demo_databases["A"]
    with TestClient(create_app(settings)) as client:
        assert client.post("/local/login",json={"login":"d-doctor","password":password}).status_code==200
        with sessions.begin() as db:
            user=db.scalar(select(LocalUser).where(LocalUser.login=="d-doctor"));user.active=False
        try:assert client.get("/local/me").status_code==401
        finally:
            with sessions.begin() as db:
                db.scalar(select(LocalUser).where(LocalUser.login=="d-doctor")).active=True
