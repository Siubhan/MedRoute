from datetime import timedelta
import secrets
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, inspect
from sqlalchemy.exc import IntegrityError
from medroute.app import create_app
from medroute.auth import authorize_integration, IntegrationAccessError, digest, get_actor, utcnow
from medroute.models import (Base, Organization, ScheduleSlot, Service, Practitioner, Appointment,
                             Patient, PartnerAgreement, IntegrationCredential, LocalSession, LocalUser,
                             OutboundCommand, Referral, InboundReferral, RemoteAppointment)
from medroute.seed import seed_id

def test_postgres_schema_and_isolation(demo_databases):
    from sqlalchemy import text
    for c,(settings,engine,sessions) in demo_databases.items():
        with engine.connect() as conn:
            assert conn.execute(text("SELECT current_setting('server_version_num')")).scalar().startswith("17")
        assert set(Base.metadata.tables) <= set(inspect(engine).get_table_names())
        with sessions() as db:
            local=set(db.scalars(select(Organization.external_code).where(Organization.is_local.is_(True))))
            assert local == ({"MO-A","MO-C","MO-D"} if c=="A" else {"MO-B"})
    assert seed_id("A","org-A") != seed_id("B","org-A")

def test_integration_credentials_are_scoped(demo_databases,demo_credentials):
    tokens,_=demo_credentials
    _,_,b=demo_databases["B"]
    with b() as db:
        ctx=authorize_integration(db,"Bearer "+tokens["A"],"MO-B")
        assert (ctx.source_org_code,ctx.target_org_code)==("MO-A","MO-B")
        for auth,target,status in [(None,"MO-B",401),("Bearer "+secrets.token_hex(32),"MO-B",401),
                                   ("Bearer "+tokens["A"],"MO-A",403)]:
            with pytest.raises(IntegrationAccessError) as error:
                authorize_integration(db,auth,target)
            assert error.value.status==status
        assert authorize_integration(db,"Bearer "+tokens["D"],"MO-B").source_org_code=="MO-D"
        assert not db.get(IntegrationCredential,seed_id("B","credential-A-B")).token_hash == tokens["A"]
    _,_,a=demo_databases["A"]
    with a() as db:
        assert authorize_integration(db,"Bearer "+tokens["B"],"MO-A").source_org_code=="MO-B"
        with pytest.raises(IntegrationAccessError):
            authorize_integration(db,"Bearer "+tokens["A"],"MO-C")

def test_local_session_cookie_csrf_and_revocation(demo_databases,demo_credentials):
    _,password=demo_credentials
    settings,_,sessions=demo_databases["A"]
    with TestClient(create_app(settings)) as client:
        assert client.get("/local/me").status_code==401
        assert client.post("/local/login",json={"login":"a-doctor","password":"wrong"}).status_code==401
        assert client.post("/local/login",json={"login":"a-doctor","password":password},
                           headers={"Origin":"https://other.invalid"}).status_code==403
        response=client.post("/local/login",json={"login":"a-doctor","password":password})
        assert response.status_code==200 and response.json()["orgCode"]=="MO-A"
        assert any("HttpOnly" in h and "medroute_session_a" in h for h in response.headers.get_list("set-cookie"))
        assert client.get("/local/me").json()["role"]=="DOCTOR"
        assert client.post("/local/logout").status_code==403
        csrf=client.cookies["medroute_csrf_a"]
        assert client.post("/local/logout",headers={"x-csrf-token":"bad"}).status_code==403
        with sessions() as db:
            s=db.get(LocalSession,digest(client.cookies["medroute_session_a"]))
            assert s is not None and s.csrf_hash!=csrf
            assert db.get(LocalUser,s.user_id).password_hash!=password
        assert client.post("/local/logout",headers={"x-csrf-token":csrf}).status_code==200
        assert client.get("/local/me").status_code==401
        assert client.post("/local/login",json={"login":"b-receiver","password":password}).status_code==401

def test_cookie_names_do_not_collide(demo_databases,demo_credentials):
    _,password=demo_credentials
    with TestClient(create_app(demo_databases["A"][0])) as a, TestClient(create_app(demo_databases["B"][0])) as b:
        assert a.post("/local/login",json={"login":"c-doctor","password":password}).status_code==200
        assert b.post("/local/login",json={"login":"b-receiver","password":password}).status_code==200
        assert "medroute_session_a" in a.cookies and "medroute_session_b" in b.cookies
        b.cookies.set("medroute_session_b",a.cookies["medroute_session_a"])
        assert b.get("/local/me").status_code==401

def test_schedule_constraints(demo_databases):
    _,_,sessions=demo_databases["B"]
    with sessions() as db:
        slot=db.get(ScheduleSlot,seed_id("B","slot-B-0"))
        with pytest.raises(IntegrityError):
            with db.begin_nested():
                db.add(ScheduleSlot(organization_id=slot.organization_id,
                     service_id=slot.service_id,practitioner_id=slot.practitioner_id,
                     starts_at=slot.starts_at,ends_at=slot.ends_at,capacity=0,
                     partner_access="ALL_AGREED",status="OPEN"));db.flush()
        with pytest.raises(IntegrityError):
            with db.begin_nested():
                db.add(ScheduleSlot(organization_id=seed_id("B","org-A"),
                     service_id=slot.service_id,practitioner_id=slot.practitioner_id,
                     starts_at=slot.starts_at,ends_at=slot.ends_at,capacity=1,
                     status="OPEN",partner_access="ALL_AGREED"));db.flush()
        db.rollback()

def test_partial_unique_active_appointment(demo_databases):
    _,_,sessions=demo_databases["B"]
    with sessions() as db:
        slot=db.get(ScheduleSlot,seed_id("B","slot-B-0"))
        referral=InboundReferral(id=uuid4(),sender_org_id=seed_id("B","org-A"),
                 receiver_org_id=seed_id("B","org-B"),external_referral_id=uuid4(),
                 patient_id=seed_id("B","mapped-patient-A"),sender_patient_ref="PATIENT-A-001",sender_doctor_ref="PRACTITIONER-A-01")
        db.add(referral);db.flush()
        args=dict(provider_org_id=slot.organization_id,inbound_referral_id=referral.id,
                  patient_id=referral.patient_id,slot_id=slot.id,agreement_id=seed_id("B","agreement-A"),
                  referral_snapshot={"reason":"synthetic"},status="BOOKED",revision=1)
        appt=Appointment(**args);db.add(appt);db.flush()
        with pytest.raises(IntegrityError):
            with db.begin_nested():
                db.add(Appointment(**args));db.flush()
        appt.status="NO_SHOW";db.flush()
        db.add(Appointment(**args));db.flush()
        db.rollback()

def test_role_and_object_guards(demo_databases):
    from medroute.auth import Actor, roles, require_owner
    from fastapi import HTTPException
    _,_,sessions=demo_databases["A"]
    with sessions() as db:
        user=db.scalar(select(LocalUser).where(LocalUser.login=="a-doctor"))
        a=Actor(user.id,user.org_id,"MO-A",user.role,user.practitioner_id,user.login)
        assert roles("DOCTOR")(a)==a
        require_owner(a,a.org_id,a.practitioner_id)
        with pytest.raises(HTTPException) as e:
            roles("ADMIN")(a)
        assert e.value.status_code==403
        with pytest.raises(HTTPException) as e:
            require_owner(a,seed_id("A","org-D"))
        assert e.value.status_code==404
        with pytest.raises(HTTPException) as e:
            require_owner(a,a.org_id,uuid4())
        assert e.value.status_code==404

def test_credential_revocation_scope(demo_databases,demo_credentials):
    tokens,_=demo_credentials
    _,_,sessions=demo_databases["B"]
    with sessions() as db:
        row=db.get(IntegrationCredential,seed_id("B","credential-A-B"))
        row.active=False
        db.flush()
        with pytest.raises(IntegrationAccessError) as e:
            authorize_integration(db,"Bearer "+tokens["A"],"MO-B")
        assert e.value.status==401
        assert authorize_integration(db,"Bearer "+tokens["C"],"MO-B").source_org_code=="MO-C"
        db.rollback()

def test_audit_has_scope_separate_from_remote_actor(demo_databases):
    from medroute.audit import record
    from medroute.models import AuditEvent
    _,_,sessions=demo_databases["B"]
    with sessions() as db:
        record(db,scope_org_id=seed_id("B","org-B"),actor_org_id=seed_id("B","org-A"),
               actor_ref="PRACTITIONER-A-01",action="BOOK",object_type="APPOINTMENT",
               object_id=uuid4(),outcome="SUCCEEDED")
        db.flush()
        row=db.scalar(select(AuditEvent).where(AuditEvent.action=="BOOK"))
        assert row.scope_org_id==seed_id("B","org-B")
        assert row.actor_org_id==seed_id("B","org-A")
        assert set(AuditEvent.__table__.columns.keys())=={"id","occurred_at","actor_ref","actor_org_id",
               "scope_org_id","action","object_type","object_id","outcome","correlation_id"}
        db.rollback()
