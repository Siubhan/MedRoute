from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import threading
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, func
from medroute.app import create_app
from medroute.auth import utcnow
from medroute.booking import book_internal, claim_command, BookingInput
from medroute.auth import authorize_integration
from medroute.models import (Appointment, CommandInbox, OutboxEvent, PartnerAgreement,
                             ScheduleSlot, SlotPartner, AuditEvent)
from medroute.seed import seed_id

P="/v1/organizations/MO-B"

def headers(tokens,org="A",key=None):
    value={"Authorization":"Bearer "+tokens[org],"X-Actor-Ref":f"PRACTITIONER-{org}-01"}
    if key is not None: value["Idempotency-Key"]=str(key)
    return value

def new_slot(sessions,mode="ALL_AGREED",capacity=1,allowed=None,**overrides):
    id=uuid4()
    now=utcnow()+timedelta(days=4)
    data=dict(id=id,organization_id=seed_id("B","org-B"),service_id=seed_id("B","service-B"),
              practitioner_id=seed_id("B","doctor-B"),starts_at=now,
              ends_at=now+timedelta(minutes=30),capacity=capacity,status="OPEN",partner_access=mode)
    data.update(overrides)
    with sessions.begin() as db:
        db.add(ScheduleSlot(**data)); db.flush()
        if allowed:
            db.add_all([SlotPartner(slot_id=id,organization_id=seed_id("B","org-"+c)) for c in allowed])
    return id

def body(slot,org="A",ref=None):
    return {"referralId":str(ref or uuid4()),"patientRef":f"PATIENT-{org}-001",
            "referringPractitionerRef":f"PRACTITIONER-{org}-01","reason":"Тестовое направление",
            "serviceId":str(seed_id("B","service-B")),"slotId":str(slot),
            "agreementId":str(seed_id("B","agreement-"+org))}

@pytest.fixture
def bclient(demo_databases):
    settings,_,sessions=demo_databases["B"]
    with TestClient(create_app(settings)) as client:
        yield client,sessions

def test_search_modes_and_pagination(bclient,demo_credentials):
    client,sessions=bclient; tokens,_=demo_credentials
    all_id=new_slot(sessions)
    only_id=new_slot(sessions,"ALLOWLIST",allowed=["A"])
    none_id=new_slot(sessions,"NONE",allowed=["A"])
    empty_id=new_slot(sessions,"ALLOWLIST")
    now=utcnow()
    params={"serviceCode":"CONSULT-01","from":now.isoformat(),"to":(now+timedelta(days=5)).isoformat(),"limit":2}
    def found(org):
        ids=[]
        local=dict(params)
        while True:
            r=client.get(P+"/slots",headers=headers(tokens,org),params=local)
            assert r.status_code==200,r.text
            res=r.json(); ids.extend(x["slotId"] for x in res["items"])
            cursor=res.get("nextCursor")
            if not cursor:break
            local["cursor"]=cursor
        assert len(ids)==len(set(ids))
        return set(ids)
    assert {str(all_id),str(only_id)}<=found("A")
    assert str(all_id) in found("C") and str(only_id) not in found("C")
    assert {str(none_id),str(empty_id)}.isdisjoint(found("A"))
    denied=client.get(P+"/slots",headers=headers(tokens,"D"),params=params)
    assert denied.status_code==403 and denied.json()["code"]=="FORBIDDEN"
    assert client.get(P+"/slots",headers=headers(tokens),params={**params,"cursor":"invalid!"}).status_code==400

def test_booking_idempotency_historical_reads(bclient,demo_credentials):
    client,sessions=bclient; tokens,_=demo_credentials
    slot=new_slot(sessions); key=uuid4(); payload=body(slot)
    cid=uuid4();r=client.post(P+"/appointments",json=payload,headers={**headers(tokens,key=key),"X-Correlation-ID":str(cid)})
    assert r.status_code==201,r.text
    result=r.json(); aid=result["appointment"]["appointmentId"]
    assert result["appointment"]["status"]=="BOOKED" and result["appointment"]["revision"]==1
    assert r.headers["x-correlation-id"]==str(cid) and r.headers["location"].endswith(aid)
    assert client.post(P+"/appointments",json=payload,headers=headers(tokens,key=key)).json()==result
    conflict=client.post(P+"/appointments",json={**payload,"reason":"other"},headers=headers(tokens,key=key))
    assert conflict.status_code==409 and conflict.json()["code"]=="IDEMPOTENCY_CONFLICT"
    different_type=client.post(P+f"/appointments/{aid}/cancel",json={"reason":"synthetic"},headers=headers(tokens,key=key))
    assert different_type.status_code==409 and different_type.json()["code"]=="IDEMPOTENCY_CONFLICT"
    assert client.get(P+f"/commands/{key}",headers=headers(tokens)).json()==result
    assert client.get(P+f"/appointments/{aid}",headers=headers(tokens)).json()==result["appointment"]
    assert client.get(P+f"/appointments/{aid}",headers=headers(tokens,"C")).status_code==404
    assert client.get(P+f"/commands/{key}",headers=headers(tokens,"C")).status_code==404
    with sessions.begin() as db:
        assert db.scalar(select(func.count()).select_from(Appointment).where(Appointment.slot_id==slot))==1
        assert db.scalar(select(func.count()).select_from(OutboxEvent).where(OutboxEvent.appointment_id==UUID(aid)))==1
        audit=db.scalar(select(AuditEvent).where(AuditEvent.correlation_id==cid))
        assert audit.actor_ref=="PRACTITIONER-A-01" and audit.outcome=="SUCCEEDED"
        g=db.get(PartnerAgreement,seed_id("B","agreement-A")); g.status="REVOKED"
    try:
        assert client.get(P+f"/appointments/{aid}",headers=headers(tokens)).status_code==200
        assert client.post(P+"/appointments",json=payload,headers=headers(tokens,key=key)).json()==result
        new=client.post(P+"/appointments",json=body(new_slot(sessions)),headers=headers(tokens,key=uuid4()))
        assert new.status_code==409 and new.json()["code"]=="AGREEMENT_NOT_ACTIVE"
    finally:
        with sessions.begin() as db: db.get(PartnerAgreement,seed_id("B","agreement-A")).status="ACTIVE"

def test_hidden_and_unresolved_rejected(bclient,demo_credentials):
    client,sessions=bclient; tokens,_=demo_credentials
    for mode,allowed in [("NONE",["A"]),("ALLOWLIST",None),("ALLOWLIST",["C"])]:
        slot=new_slot(sessions,mode,allowed=allowed)
        key=uuid4(); payload=body(slot)
        r=client.post(P+"/appointments",json=payload,headers=headers(tokens,key=key))
        assert r.status_code==409 and r.json()["code"]=="SLOT_NOT_EXPOSED",r.text
        assert client.get(P+f"/commands/{key}",headers=headers(tokens)).json()["state"]=="REJECTED"
    slot=new_slot(sessions)
    r=client.post(P+"/appointments",json={**body(slot),"patientRef":"unknown"},headers=headers(tokens,key=uuid4()))
    assert r.status_code==422 and r.json()["code"]=="PATIENT_NOT_RESOLVED"
    missing=client.post(P+"/appointments",json=body(slot),headers=headers(tokens))
    assert missing.status_code==400 and missing.json()["code"]=="INVALID_REQUEST"

def test_two_partner_race(bclient,demo_credentials):
    client,sessions=bclient;tokens,_=demo_credentials;slot=new_slot(sessions)
    barrier=threading.Barrier(2)
    def run(org):
        barrier.wait()
        return client.post(P+"/appointments",json=body(slot,org),headers=headers(tokens,org,uuid4()))
    with ThreadPoolExecutor(2) as pool:
        a,c=pool.map(run,["A","C"])
    assert sorted([a.status_code,c.status_code])==[201,409],(a.text,c.text)
    loser=(a if a.status_code==409 else c)
    assert loser.json()["code"]=="SLOT_UNAVAILABLE"
    with sessions() as db:
        assert db.scalar(select(func.count()).select_from(Appointment).where(Appointment.slot_id==slot))==1

def test_internal_and_partner_share_capacity(bclient,demo_credentials):
    client,sessions=bclient;tokens,_=demo_credentials;slot=new_slot(sessions)
    barrier=threading.Barrier(2)
    from medroute.api_common import ApiError
    def internal():
        barrier.wait()
        try:
            with sessions.begin() as db:
                book_internal(db,seed_id("B","org-B"),slot,seed_id("B","patient-B"))
            return "OK"
        except ApiError as ex:return ex.code
    def partner():
        barrier.wait()
        r=client.post(P+"/appointments",json=body(slot),headers=headers(tokens,key=uuid4()))
        return "OK" if r.status_code==201 else r.json()["code"]
    with ThreadPoolExecutor(2) as pool:
        a=pool.submit(internal);b=pool.submit(partner)
        assert sorted([a.result(),b.result()])==["OK","SLOT_UNAVAILABLE"]
    with sessions() as db:
        assert db.scalar(select(func.count()).select_from(Appointment).where(Appointment.slot_id==slot))==1

def test_committed_processing_can_resume(bclient,demo_credentials):
    client,sessions=bclient;tokens,_=demo_credentials
    slot=new_slot(sessions);key=uuid4();payload=body(slot)
    # Имитируем рестарт после фиксации команды, но до обработки.
    with sessions.begin() as db:
        ctx=authorize_integration(db,"Bearer "+tokens["A"],"MO-B")
        claim_command(db,ctx,key,"BOOK",BookingInput.model_validate(payload).model_dump(mode="json"),
                     "PRACTITIONER-A-01",uuid4())
    state=client.get(P+f"/commands/{key}",headers=headers(tokens))
    assert state.json()["state"]=="PROCESSING"
    assert client.get(P+f"/commands/{uuid4()}",headers=headers(tokens)).status_code==404
    r=client.post(P+"/appointments",json=payload,headers=headers(tokens,key=key))
    assert r.status_code==201,r.text

def test_same_referral_different_slots(bclient,demo_credentials):
    client,sessions=bclient;tokens,_=demo_credentials;ref=uuid4()
    slots=[new_slot(sessions),new_slot(sessions)]
    barrier=threading.Barrier(2)
    def send(slot):
        barrier.wait()
        return client.post(P+"/appointments",json=body(slot,ref=ref),headers=headers(tokens,key=uuid4()))
    with ThreadPoolExecutor(2) as pool:
        results=list(pool.map(send,slots))
    assert sorted(r.status_code for r in results)==[201,409]
    assert next(r for r in results if r.status_code==409).json()["code"]=="APPOINTMENT_ALREADY_BOOKED"

def test_rollback_between_booking_and_outbox_then_replay(bclient,demo_credentials,monkeypatch):
    from medroute import booking
    from sqlalchemy.exc import SQLAlchemyError
    client,sessions=bclient;tokens,_=demo_credentials;slot=new_slot(sessions)
    key=uuid4();payload=body(slot)
    original=booking.add_outbox
    def failure(*args,**kwargs):
        raise SQLAlchemyError("synthetic rollback")
    monkeypatch.setattr(booking,"add_outbox",failure)
    r=client.post(P+"/appointments",json=payload,headers=headers(tokens,key=key))
    assert r.status_code==503 and r.json()["code"]=="TEMPORARILY_UNAVAILABLE"
    with sessions() as db:
        assert db.scalar(select(func.count()).select_from(Appointment).where(Appointment.slot_id==slot))==0
        assert db.get(CommandInbox,(seed_id("B","org-A"),key)).status=="PROCESSING"
    monkeypatch.setattr(booking,"add_outbox",original)
    assert client.post(P+"/appointments",json=payload,headers=headers(tokens,key=key)).status_code==201
    with sessions() as db:
        assert db.scalar(select(func.count()).select_from(Appointment).where(Appointment.slot_id==slot))==1

def test_concurrent_same_key_replays_one_appointment(bclient,demo_credentials):
    client,sessions=bclient;tokens,_=demo_credentials;slot=new_slot(sessions)
    key=uuid4();payload=body(slot);barrier=threading.Barrier(2)
    def run(_):
        barrier.wait()
        return client.post(P+"/appointments",json=payload,headers=headers(tokens,key=key))
    with ThreadPoolExecutor(2) as pool:
        results=list(pool.map(run,range(2)))
    assert all(r.status_code in (201,202) for r in results),[r.text for r in results]
    final=client.post(P+"/appointments",json=payload,headers=headers(tokens,key=key))
    assert final.status_code==201
    for r in results:
        if r.status_code==201:assert r.json()==final.json()
    with sessions() as db:
        assert db.scalar(select(func.count()).select_from(Appointment).where(Appointment.slot_id==slot))==1

def test_search_bounds_and_multiple_agreements(bclient,demo_credentials):
    from medroute.models import AgreementService
    client,sessions=bclient;tokens,_=demo_credentials
    start=utcnow()+timedelta(days=12);end=start+timedelta(hours=1)
    target=new_slot(sessions,starts_at=start,ends_at=start+timedelta(minutes=30))
    boundary=new_slot(sessions,starts_at=end,ends_at=end+timedelta(minutes=30))
    closed=new_slot(sessions,status="CLOSED",starts_at=start,ends_at=start+timedelta(minutes=30))
    occupied=new_slot(sessions,starts_at=start,ends_at=start+timedelta(minutes=30))
    past=new_slot(sessions,starts_at=utcnow()-timedelta(days=1),ends_at=utcnow()-timedelta(hours=1))
    with sessions.begin() as db:
        book_internal(db,seed_id("B","org-B"),occupied,seed_id("B","patient-B"))
        g=PartnerAgreement(id=uuid4(),sender_org_id=seed_id("B","org-A"),receiver_org_id=seed_id("B","org-B"),
                           status="ACTIVE",valid_from=utcnow()-timedelta(days=1),valid_until=utcnow()+timedelta(days=30))
        db.add(g);db.flush();gid=g.id
        db.add(AgreementService(agreement_id=gid,service_id=seed_id("B","service-B"),receiver_org_id=seed_id("B","org-B")))
    try:
        r=client.get(P+"/slots",headers=headers(tokens),params={"serviceCode":"CONSULT-01","from":start.isoformat(),"to":end.isoformat()})
        assert r.status_code==200 and [x["slotId"] for x in r.json()["items"]]==[str(target)]
        assert set(r.json()["items"][0]["agreementIds"])=={str(seed_id("B","agreement-A")),str(gid)}
        r=client.post(P+"/appointments",headers=headers(tokens,key=uuid4()),json=body(past))
        assert r.json()["code"]=="SLOT_IN_PAST"
        r=client.get(P+"/slots",headers=headers(tokens),params={"serviceCode":"CONSULT-01","from":"12345","to":end.isoformat()})
        assert r.status_code==400
    finally:
        with sessions.begin() as db:db.get(PartnerAgreement,gid).status="REVOKED"

def test_rejected_key_remains_rejected_after_slot_freed(bclient,demo_credentials):
    client,sessions=bclient;tokens,_=demo_credentials;slot=new_slot(sessions)
    first=client.post(P+"/appointments",json=body(slot),headers=headers(tokens,key=uuid4()))
    assert first.status_code==201
    aid=first.json()["appointment"]["appointmentId"]
    key=uuid4();payload=body(slot,"C")
    assert client.post(P+"/appointments",json=payload,headers=headers(tokens,"C",key)).json()["code"]=="SLOT_UNAVAILABLE"
    assert client.post(P+f"/appointments/{aid}/cancel",json={"reason":"synthetic"},headers=headers(tokens,key=uuid4())).status_code==200
    assert client.post(P+"/appointments",json=payload,headers=headers(tokens,"C",key)).json()["code"]=="SLOT_UNAVAILABLE"
    assert client.post(P+"/appointments",json=payload,headers=headers(tokens,"C",uuid4())).status_code==201

def test_stale_search_and_wrong_service(bclient,demo_credentials):
    client,sessions=bclient;tokens,_=demo_credentials;slot=new_slot(sessions)
    now=utcnow()
    r=client.get(P+"/slots",headers=headers(tokens),params={"serviceCode":"CONSULT-01",
                "from":now.isoformat(),"to":(now+timedelta(days=5)).isoformat(),"limit":100})
    assert any(x["slotId"]==str(slot) for x in r.json()["items"])
    bad=client.post(P+"/appointments",headers=headers(tokens,key=uuid4()),json={**body(slot),"serviceId":str(uuid4())})
    assert bad.status_code==409 and bad.json()["code"]=="SERVICE_NOT_ALLOWED"
    with sessions.begin() as db:db.get(PartnerAgreement,seed_id("B","agreement-A")).status="REVOKED"
    try:
        r=client.post(P+"/appointments",headers=headers(tokens,key=uuid4()),json=body(slot))
        assert r.status_code==409 and r.json()["code"]=="AGREEMENT_NOT_ACTIVE"
    finally:
        with sessions.begin() as db:db.get(PartnerAgreement,seed_id("B","agreement-A")).status="ACTIVE"
    with sessions.begin() as db:db.get(ScheduleSlot,slot).partner_access="NONE"
    r=client.post(P+"/appointments",headers=headers(tokens,key=uuid4()),json=body(slot))
    assert r.status_code==409 and r.json()["code"]=="SLOT_NOT_EXPOSED"

def test_agreement_expiry_boundary_and_unlisted_service(bclient,demo_credentials):
    client,sessions=bclient;tokens,_=demo_credentials;slot=new_slot(sessions)
    now=utcnow();p={"serviceCode":"CONSULT-01","from":now.isoformat(),"to":(now+timedelta(days=5)).isoformat()}
    assert client.get(P+"/slots",headers=headers(tokens),params={**p,"serviceCode":"MISSING"}).status_code==403
    with sessions.begin() as db:
        g=db.get(PartnerAgreement,seed_id("B","agreement-A"));old=g.valid_until;g.valid_until=now
    try:
        # Valid_until исключается из периода.
        assert client.get(P+"/slots",headers=headers(tokens),params=p).status_code==403
        assert client.post(P+"/appointments",headers=headers(tokens,key=uuid4()),json=body(slot)).json()["code"]=="AGREEMENT_NOT_ACTIVE"
    finally:
        with sessions.begin() as db:db.get(PartnerAgreement,seed_id("B","agreement-A")).valid_until=old
