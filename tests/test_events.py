from datetime import timedelta
from uuid import UUID,uuid4
import copy
import httpx
from sqlalchemy import select,func

from medroute.auth import utcnow
from medroute.events import deliver_outbox,process_event,recover_gap
from medroute.models import Appointment,EventInbox,OutboxEvent,ScheduleSlot,RemoteAppointment,RemoteConclusion
from medroute.seed import seed_id
from tests.test_booking import headers,new_slot
from tests.test_lifecycle import booked,receiver_login
from tests.test_sender import two_mis,create,selection

def history(b,aid,tokens):
    return b.get(f"/v1/organizations/MO-B/appointments/{aid}/events",headers=headers(tokens),
                 params={"afterRevision":0}).json()["items"]

def event_header(tokens):
    return {"Authorization":"Bearer "+tokens["B"]}

def test_gap_recovery_keeps_both_conclusions(two_mis,demo_credentials,monkeypatch):
    from medroute import lifecycle
    a,b,sa,sb,csrf,mode,calls,password=two_mis;tokens,_=demo_credentials
    ref,slot,aid=booked(two_mis)
    with sb() as db:later=db.get(ScheduleSlot,slot).starts_at+timedelta(minutes=31)
    monkeypatch.setattr(lifecycle,"utcnow",lambda:later)
    h=receiver_login(b,password)
    assert b.post(f"/local/appointments/{aid}/outcome",headers=h,json={"status":"COMPLETED"}).status_code==200
    for text in ("Версия 1","Версия 2"):
        assert b.post(f"/local/appointments/{aid}/conclusions",headers=h,json={"text":text,"changeReason":"Уточнение"}).status_code==201
    events=history(b,aid,tokens)
    e4=events[3]
    resp=a.post("/v1/organizations/MO-A/events",headers=event_header(tokens),json=e4)
    assert resp.status_code==202 and resp.json()["state"]=="PENDING",resp.text
    assert a.get(f"/local/referrals/{ref}").json()["status"]=="SCHEDULED"
    recover_gap(a.app,seed_id("A","org-B"),UUID(e4["eventId"]))
    r=a.get(f"/local/referrals/{ref}").json()
    assert r["status"]=="CLOSED" and r["appointments"][0]["revision"]==4,r
    docs=a.get(f"/local/referrals/{ref}/conclusions").json()["items"]
    assert [(d["version"],d["text"]) for d in docs]==[(1,"Версия 1"),(2,"Версия 2")]
    assert a.post("/v1/organizations/MO-A/events",headers=event_header(tokens),json=e4).json()["state"]=="DUPLICATE"
    for old in events[:3]:
        assert a.post("/v1/organizations/MO-A/events",headers=event_header(tokens),json=old).status_code==200
    conflict=copy.deepcopy(e4);conflict["occurredAt"]=(utcnow()+timedelta(days=1)).isoformat()
    r=a.post("/v1/organizations/MO-A/events",headers=event_header(tokens),json=conflict)
    assert r.status_code==409 and r.json()["code"]=="EVENT_ID_CONFLICT"
    invalid=copy.deepcopy(e4);invalid["conclusionVersion"]=99
    assert a.post("/v1/organizations/MO-A/events",headers=event_header(tokens),json=invalid).status_code==400
    assert a.post("/v1/organizations/MO-C/events",headers=event_header(tokens),json=e4).status_code==403

def test_outbox_lost_ack_retains_event(two_mis,demo_credentials):
    a,b,sa,sb,csrf,mode,calls,password=two_mis;tokens,_=demo_credentials
    ref,slot,aid=booked(two_mis)
    event=history(b,aid,tokens)[0];eid=UUID(event["eventId"])
    loss=[True]
    def forward(request):
        r=a.request(request.method,str(request.url),content=request.content,headers=dict(request.headers))
        if loss[0]:
            loss[0]=False
            raise httpx.ReadTimeout("synthetic lost ACK",request=request)
        return httpx.Response(r.status_code,content=r.content,headers=r.headers)
    b.app.state.peer_transport=httpx.MockTransport(forward)
    deliver_outbox(b.app,eid)
    with sb.begin() as db:
        row=db.get(OutboxEvent,eid)
        assert row.delivery_status=="PENDING"
        row.next_attempt_at=utcnow()
    deliver_outbox(b.app,eid)
    with sb() as db:
        assert db.get(OutboxEvent,eid).delivery_status=="ACKED"
    with sa() as db:
        assert db.scalar(select(func.count()).select_from(EventInbox).where(EventInbox.event_id==eid))==1

def test_event_arrives_before_booking_response(two_mis,demo_credentials):
    a,b,sa,sb,csrf,mode,calls,password=two_mis;tokens,_=demo_credentials
    ref=create(a,csrf);slot=new_slot(sb);sel=selection(a,ref,slot)
    mode["fail"]="after"
    res=a.post(f"/local/referrals/{ref}/book",headers=csrf,json=sel)
    assert res.json()["pending"]
    with sb() as db:
        eid=db.scalar(select(OutboxEvent).join(Appointment,
                       Appointment.id==OutboxEvent.appointment_id)
                       .where(Appointment.slot_id==slot))
        event=eid.payload
    r=a.post("/v1/organizations/MO-A/events",headers=event_header(tokens),json=event)
    assert r.status_code==202 and r.json()["state"]=="PENDING"
    assert a.post(f"/local/referrals/{ref}/reconcile",headers=csrf).json()["status"]=="SCHEDULED"
    assert process_event(a.app,seed_id("A","org-B"),UUID(event["eventId"]))=="STALE"
    with sa() as db:
        assert db.scalar(select(func.count()).select_from(RemoteAppointment).where(RemoteAppointment.referral_id==UUID(ref)))==1

def test_early_cancel_event_does_not_change_intent(two_mis,demo_credentials):
    a,b,sa,sb,csrf,mode,calls,password=two_mis;tokens,_=demo_credentials
    ref,slot,aid=booked(two_mis);mode["fail"]="after"
    res=a.post(f"/local/referrals/{ref}/cancel",headers=csrf,json={"intent":"CANCEL_REFERRAL","reason":"Тестовый отказ"})
    assert res.json()["pending"]
    event=history(b,aid,tokens)[1]
    assert a.post("/v1/organizations/MO-A/events",headers=event_header(tokens),json=event).status_code==200
    r=a.get(f"/local/referrals/{ref}").json()
    assert r["status"]=="SCHEDULED" and r["pending"] and r["appointments"][0]["status"]=="CANCELLED"
    assert a.post(f"/local/referrals/{ref}/reconcile",headers=csrf).json()["status"]=="CANCELLED"

def test_no_show_allows_new_slot_without_old_event_regression(two_mis,demo_credentials,monkeypatch):
    from medroute import lifecycle
    a,b,sa,sb,csrf,mode,calls,password=two_mis;tokens,_=demo_credentials
    ref,slot,aid=booked(two_mis)
    with sb() as db:later=db.get(ScheduleSlot,slot).starts_at+timedelta(minutes=31)
    monkeypatch.setattr(lifecycle,"utcnow",lambda:later)
    h=receiver_login(b,password)
    assert b.post(f"/local/appointments/{aid}/outcome",headers=h,json={"status":"NO_SHOW"}).status_code==200
    e2=history(b,aid,tokens)[1]
    assert a.post("/v1/organizations/MO-A/events",headers=event_header(tokens),json=e2).status_code==200
    assert a.get(f"/local/referrals/{ref}").json()["status"]=="AWAITING_BOOKING"
    sel=selection(a,ref,new_slot(sb))
    assert a.post(f"/local/referrals/{ref}/book",headers=csrf,json=sel).json()["status"]=="SCHEDULED"
    assert a.post("/v1/organizations/MO-A/events",headers=event_header(tokens),json=e2).status_code==200
    assert a.get(f"/local/referrals/{ref}").json()["status"]=="SCHEDULED"

def test_result_after_agreement_expiry_and_late_book_reply(two_mis,demo_credentials,monkeypatch):
    from medroute import lifecycle
    from medroute.models import PartnerAgreement,OutboundCommand,Referral
    from medroute.sender import apply_book_outcome
    a,b,sa,sb,csrf,mode,calls,password=two_mis;tokens,_=demo_credentials
    ref,slot,aid=booked(two_mis)
    with sb.begin() as db:
        later=db.get(ScheduleSlot,slot).starts_at+timedelta(minutes=31)
        db.get(PartnerAgreement,seed_id("B","agreement-A")).status="REVOKED"
    monkeypatch.setattr(lifecycle,"utcnow",lambda:later)
    try:
        h=receiver_login(b,password)
        assert b.post(f"/local/appointments/{aid}/outcome",headers=h,json={"status":"COMPLETED"}).status_code==200
        assert b.post(f"/local/appointments/{aid}/conclusions",headers=h,json={"text":"Синтетическое"}).status_code==201
        for e in history(b,aid,tokens):
            assert a.post("/v1/organizations/MO-A/events",headers=event_header(tokens),json=e).status_code==200
        assert a.get(f"/local/referrals/{ref}").json()["status"]=="CLOSED"
        with sa.begin() as db:
            cmd=db.scalar(select(OutboundCommand).where(OutboundCommand.referral_id==UUID(ref)))
            apply_book_outcome(db,cmd.command_key,cmd.outcome)
            assert db.get(Referral,UUID(ref)).status=="CLOSED"
        assert a.get(f"/local/referrals/{ref}/conclusions").json()["items"][0]["text"]=="Синтетическое"
    finally:
        with sb.begin() as db:db.get(PartnerAgreement,seed_id("B","agreement-A")).status="ACTIVE"
