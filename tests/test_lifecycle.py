from datetime import timedelta
from uuid import UUID,uuid4
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select,func
from medroute.app import create_app
from medroute.auth import utcnow
from medroute.models import Appointment,OutboundCommand,OutboxEvent,ScheduleSlot,PartnerAgreement
from medroute.settings import Settings
from medroute.seed import seed_id
from tests.test_booking import new_slot,headers
from tests.test_sender import two_mis,create,selection

def booked(two_mis):
    a,b,sa,sb,csrf,mode,calls,password=two_mis
    ref=create(a,csrf);slot=new_slot(sb)
    r=a.post(f"/local/referrals/{ref}/book",headers=csrf,json=selection(a,ref,slot))
    assert r.json()["status"]=="SCHEDULED",r.text
    return ref,slot,r.json()["appointments"][0]["appointmentId"]

@pytest.mark.parametrize("intent,final",[("CANCEL_BOOKING","AWAITING_BOOKING"),("CANCEL_REFERRAL","CANCELLED")])
def test_cancel_after_restart(two_mis,intent,final):
    a,b,sa,sb,csrf,mode,calls,password=two_mis
    ref,slot,aid=booked(two_mis)
    mode["fail"]="after"
    res=a.post(f"/local/referrals/{ref}/cancel",json={"intent":intent,"reason":"Тест отмены"},headers=csrf)
    assert res.json()["pending"] and res.json()["status"]=="SCHEDULED"
    assert a.post(f"/local/referrals/{ref}/book",headers=csrf,json={
        "slotId":str(slot),"serviceId":str(seed_id("B","service-B")),"targetOrgCode":"MO-B",
        "agreementId":str(seed_id("B","agreement-A"))}).status_code==409
    # Новый экземпляр A с той же базой, исходный intent хранится именно в БД.
    fresh=create_app(a.app.state.settings)
    fresh.state.peer_transport=a.app.state.peer_transport
    with TestClient(fresh) as restarted:
        assert restarted.post("/local/login",json={"login":"a-doctor","password":password}).status_code==200
        hdr={"X-CSRF-Token":restarted.cookies["medroute_csrf_a"]}
        r=restarted.post(f"/local/referrals/{ref}/reconcile",headers=hdr)
        assert r.status_code==200 and r.json()["status"]==final,r.text
    with sb() as db:
        assert db.get(Appointment,UUID(aid)).status=="CANCELLED"
        assert db.scalar(select(func.count()).select_from(OutboxEvent).where(OutboxEvent.appointment_id==UUID(aid)))==2
    with sa() as db:
        cmd=db.scalar(select(OutboundCommand).where(OutboundCommand.referral_id==UUID(ref),OutboundCommand.command_type=="CANCEL"))
        assert cmd.intent==intent and cmd.status=="SUCCEEDED"

def test_cancel_without_appointment(two_mis):
    a,b,sa,sb,csrf,mode,calls,password=two_mis
    ref=create(a,csrf);count=len(calls)
    r=a.post(f"/local/referrals/{ref}/cancel",json={"intent":"CANCEL_REFERRAL","reason":"Тест"},headers=csrf)
    assert r.status_code==200 and r.json()["status"]=="CANCELLED"
    assert len(calls)==count

def receiver_login(b,password,role="receiver"):
    assert b.post("/local/login",json={"login":"b-"+role,"password":password}).status_code==200
    return {"X-CSRF-Token":b.cookies["medroute_csrf_b"]}

def test_completed_and_versioned_conclusion_history(two_mis,demo_credentials,monkeypatch):
    from medroute import lifecycle
    a,b,sa,sb,csrf,mode,calls,password=two_mis
    tokens,_=demo_credentials;ref,slot,aid=booked(two_mis)
    hdr=receiver_login(b,password)
    assert b.post(f"/local/appointments/{aid}/conclusions",json={"text":"Синтетическое заключение"},headers=hdr).status_code==409
    with sb() as db:s=db.get(ScheduleSlot,slot);later=s.starts_at+timedelta(minutes=31)
    monkeypatch.setattr(lifecycle,"utcnow",lambda:later)
    r=b.post(f"/local/appointments/{aid}/outcome",json={"status":"COMPLETED"},headers=hdr)
    assert r.status_code==200 and r.json()["status"]=="COMPLETED",r.text
    for value in ("Версия один","Версия два"):
        r=b.post(f"/local/appointments/{aid}/conclusions",json={"text":value,"changeReason":"Уточнение"},headers=hdr)
        assert r.status_code==201,r.text
    path=f"/v1/organizations/MO-B/appointments/{aid}"
    h=headers(tokens)
    assert b.get(path+"/conclusions/1",headers=h).json()["text"]=="Версия один"
    assert b.get(path+"/conclusions/2",headers=h).json()["text"]=="Версия два"
    assert b.get(path+"/conclusions/1",headers=headers(tokens,"C")).status_code==404
    page=b.get(path+"/events",headers=h,params={"afterRevision":0,"limit":2}).json()
    assert [x["appointment"]["revision"] for x in page["items"]]==[1,2] and page["nextAfterRevision"]==2
    page=b.get(path+"/events",headers=h,params={"afterRevision":2}).json()
    assert [x["conclusionVersion"] for x in page["items"]]==[1,2] and page["currentRevision"]==4
    assert b.get(path+"/events",headers=h,params={"afterRevision":5}).status_code==409
    assert b.post(path+"/cancel",json={"reason":"поздно"},headers=headers(tokens,key=uuid4())).json()["code"]=="INVALID_APPOINTMENT_STATE"
    sched=receiver_login(b,password,"scheduler")
    view=b.get(f"/local/appointments/{aid}").json()
    assert "versions" not in view and "reason" not in view
    assert b.post(f"/local/appointments/{aid}/outcome",json={"status":"NO_SHOW"},headers=sched).status_code==403

def test_cancel_permitted_after_agreement_revoked(two_mis,demo_credentials):
    a,b,sa,sb,csrf,mode,calls,password=two_mis
    tokens,_=demo_credentials;ref,slot,aid=booked(two_mis)
    with sb.begin() as db:db.get(PartnerAgreement,seed_id("B","agreement-A")).status="REVOKED"
    try:
        r=a.post(f"/local/referrals/{ref}/cancel",json={"intent":"CANCEL_BOOKING","reason":"Тест"},headers=csrf)
        assert r.status_code==200 and r.json()["status"]=="AWAITING_BOOKING",r.text
    finally:
        with sb.begin() as db:db.get(PartnerAgreement,seed_id("B","agreement-A")).status="ACTIVE"

def test_awaiting_local_cancel_avoids_second_peer_command(two_mis):
    a,b,sa,sb,csrf,mode,calls,password=two_mis
    ref,slot,aid=booked(two_mis)
    r=a.post(f"/local/referrals/{ref}/cancel",headers=csrf,json={"intent":"CANCEL_BOOKING","reason":"Тест"})
    assert r.json()["status"]=="AWAITING_BOOKING"
    n=len(calls)
    r=a.post(f"/local/referrals/{ref}/cancel",headers=csrf,json={"intent":"CANCEL_REFERRAL","reason":"Тест"})
    assert r.json()["status"]=="CANCELLED" and len(calls)==n

def test_past_booked_slot_cannot_be_cancelled(two_mis,demo_credentials,monkeypatch):
    from medroute import lifecycle
    a,b,sa,sb,csrf,mode,calls,password=two_mis;tokens,_=demo_credentials
    ref,slot,aid=booked(two_mis)
    with sb() as db:later=db.get(ScheduleSlot,slot).starts_at
    monkeypatch.setattr(lifecycle,"utcnow",lambda:later)
    r=b.post(f"/v1/organizations/MO-B/appointments/{aid}/cancel",headers=headers(tokens,key=uuid4()),
            json={"reason":"Поздно"})
    assert r.status_code==409 and r.json()["code"]=="INVALID_APPOINTMENT_STATE"
    with sb() as db:assert db.get(Appointment,UUID(aid)).status=="BOOKED"
