from datetime import timedelta
from uuid import UUID,uuid4
import json

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select,func
from medroute.app import create_app
from medroute.auth import utcnow
from medroute.models import OutboundCommand,RemoteAppointment,Appointment,Referral
from medroute.settings import Settings
from medroute.seed import seed_id
from tests.test_booking import new_slot

@pytest.fixture
def two_mis(demo_databases,demo_credentials,monkeypatch):
    tokens,password=demo_credentials
    for c,t in tokens.items():monkeypatch.setenv("MEDROUTE_TOKEN_"+c,t)
    aset,_,a_sessions=demo_databases["A"];bset,_,b_sessions=demo_databases["B"]
    a_app=create_app(Settings("A",aset.database_url,"http://mis-b.test"))
    b_app=create_app(Settings("B",bset.database_url,"http://mis-a.test"))
    with TestClient(b_app) as b,TestClient(a_app) as a:
        calls=[]
        mode={"fail":None}
        def handler(req):
            key=req.headers.get("Idempotency-Key")
            calls.append((req.method,req.url.path,key,req.content))
            if req.method=="POST" and mode["fail"]=="before":
                mode["fail"]=None
                raise httpx.ReadTimeout("synthetic transport loss",request=req)
            r=b.request(req.method,str(req.url),content=req.content,headers=dict(req.headers))
            if req.method=="POST" and mode["fail"]=="after":
                mode["fail"]=None
                raise httpx.ReadTimeout("synthetic lost reply",request=req)
            return httpx.Response(r.status_code,content=r.content,headers=r.headers)
        a_app.state.peer_transport=httpx.MockTransport(handler)
        r=a.post("/local/login",json={"login":"a-doctor","password":password})
        assert r.status_code==200,r.text
        csrf={"X-CSRF-Token":a.cookies["medroute_csrf_a"]}
        yield a,b,a_sessions,b_sessions,csrf,mode,calls,password

def create(a,csrf):
    r=a.post("/local/referrals",headers=csrf,json={"patientId":str(seed_id("A","patient-A")),
             "serviceId":str(seed_id("A","service-A")),"reason":"Тестовый запрос"})
    assert r.status_code==201,r.text
    return r.json()["id"]

def selection(a,ref,slot):
    now=utcnow()
    r=a.get(f"/local/referrals/{ref}/slots",params={"targetOrgCode":"MO-B","from":now.isoformat(),
                   "to":(now+timedelta(days=5)).isoformat(),"limit":100})
    assert r.status_code==200,r.text
    selected=next(x for x in r.json()["items"] if x["slotId"]==str(slot))
    return {"targetOrgCode":"MO-B","slotId":selected["slotId"],"serviceId":selected["serviceId"],
            "agreementId":selected["agreementIds"][0]}

def test_referral_booking_both_databases(two_mis):
    a,b,sa,sb,csrf,mode,calls,_=two_mis
    ref=create(a,csrf);slot=new_slot(sb)
    sel=selection(a,ref,slot)
    r=a.post(f"/local/referrals/{ref}/book",headers=csrf,json=sel)
    assert r.status_code==200 and r.json()["status"]=="SCHEDULED",r.text
    aid=r.json()["appointments"][0]["appointmentId"]
    with sa() as db:
        projection=db.scalar(select(RemoteAppointment).where(RemoteAppointment.referral_id==UUID(ref)))
        assert projection.external_appointment_id==UUID(aid)
        assert db.scalar(select(OutboundCommand).where(OutboundCommand.referral_id==UUID(ref))).status=="SUCCEEDED"
    with sb() as db:
        assert db.get(Appointment,UUID(aid)).status=="BOOKED"

@pytest.mark.parametrize("loss",["after","before"])
def test_sender_recovery_same_key_and_no_second_booking(two_mis,loss):
    a,b,sa,sb,csrf,mode,calls,_=two_mis
    ref=create(a,csrf);slot=new_slot(sb);sel=selection(a,ref,slot)
    mode["fail"]=loss
    r=a.post(f"/local/referrals/{ref}/book",headers=csrf,json=sel)
    assert r.json()["status"]=="BOOKING_PENDING" and r.json()["pending"]
    attempt=a.post(f"/local/referrals/{ref}/book",headers=csrf,json={**sel,"slotId":str(new_slot(sb))})
    assert attempt.status_code==409
    resume=a.post(f"/local/referrals/{ref}/reconcile",headers=csrf)
    assert resume.status_code==200 and resume.json()["status"]=="SCHEDULED",resume.text
    posts=[c for c in calls if c[0]=="POST"]
    assert len(posts)==(1 if loss=="after" else 2)
    if len(posts)==2:assert posts[0][2:]==posts[1][2:]
    with sa() as db:
        assert db.scalar(select(func.count()).select_from(OutboundCommand).where(OutboundCommand.referral_id==UUID(ref)))==1
    with sb() as db:
        assert db.scalar(select(func.count()).select_from(Appointment).where(Appointment.slot_id==slot))==1

def test_local_role_and_other_org_cannot_use_referral(two_mis):
    a,b,sa,sb,csrf,mode,calls,password=two_mis
    ref=create(a,csrf)
    a.post("/local/login",json={"login":"c-doctor","password":password})
    assert a.get(f"/local/referrals/{ref}").status_code==404
    assert a.post(f"/local/referrals/{ref}/reconcile",headers={"X-CSRF-Token":a.cookies["medroute_csrf_a"]}).status_code==404
    a.post("/local/login",json={"login":"a-admin","password":password})
    assert a.get("/local/referrals").status_code==403

def test_service_tampering_and_csrf(two_mis):
    a,b,sa,sb,csrf,mode,calls,_=two_mis
    ref=create(a,csrf);slot=new_slot(sb);sel=selection(a,ref,slot)
    assert a.post(f"/local/referrals/{ref}/book",json=sel).status_code==403
    r=a.post(f"/local/referrals/{ref}/book",headers=csrf,json={**sel,"serviceId":str(uuid4())})
    assert r.status_code==409
    assert a.get(f"/local/referrals/{ref}").json()["status"]=="DRAFT"

def test_processing_worker_and_auth_failure_during_reconciliation(two_mis,demo_credentials):
    from medroute.booking import claim_command,BookingInput
    from medroute.auth import authorize_integration
    from medroute.worker import resume_inbound
    from medroute.models import IntegrationCredential,CommandInbox
    a,b,sa,sb,csrf,mode,calls,password=two_mis;tokens,_=demo_credentials
    ref=create(a,csrf);slot=new_slot(sb);sel=selection(a,ref,slot)
    mode["fail"]="before"
    assert a.post(f"/local/referrals/{ref}/book",headers=csrf,json=sel).json()["pending"]
    with sa() as db:
        cmd=db.scalar(select(OutboundCommand).where(OutboundCommand.referral_id==UUID(ref)))
        key=cmd.command_key;payload=cmd.request_payload
    with sb.begin() as db:
        ctx=authorize_integration(db,"Bearer "+tokens["A"],"MO-B")
        claim_command(db,ctx,key,"BOOK",BookingInput.model_validate(payload).model_dump(mode="json"),
                     "PRACTITIONER-A-01",uuid4())
        db.get(IntegrationCredential,seed_id("B","credential-A-B")).active=False
    try:
        # 401 не означает отрицательный результат ранее принятой команды.
        assert a.post(f"/local/referrals/{ref}/reconcile",headers=csrf).json()["status"]=="BOOKING_PENDING"
        resume_inbound(b.app,seed_id("B","org-A"),key)
        with sb() as db:assert db.get(CommandInbox,(seed_id("B","org-A"),key)).status=="SUCCEEDED"
    finally:
        with sb.begin() as db:db.get(IntegrationCredential,seed_id("B","credential-A-B")).active=True
    assert a.post(f"/local/referrals/{ref}/reconcile",headers=csrf).json()["status"]=="SCHEDULED"

def test_direction_required_fields_and_reverse_access(two_mis,demo_credentials):
    a,b,sa,sb,csrf,mode,calls,password=two_mis;tokens,_=demo_credentials
    assert a.post("/local/referrals",headers=csrf,json={"patientId":str(seed_id("A","patient-A")),
             "serviceId":str(seed_id("A","service-A"))}).status_code==400
    now=utcnow()
    reverse=a.get("/v1/organizations/MO-A/slots",headers={"Authorization":"Bearer "+tokens["B"],
            "X-Actor-Ref":"PRACTITIONER-B-01"},params={"serviceCode":"CONSULT-01",
             "from":now.isoformat(),"to":(now+timedelta(days=7)).isoformat()})
    assert reverse.status_code==403


def test_outgoing_worklists_keep_referral_and_appointment_separate(two_mis):
    a,b,sa,sb,csrf,mode,calls,password=two_mis
    ref=create(a,csrf)
    def referrals(scope):
        return {r["id"] for r in a.get("/local/referrals",params={"scope":scope}).json()["items"]}
    def appointments(scope):
        return {item["appointmentId"]:item for item in
                a.get("/local/outgoing-appointments",params={"scope":scope,"limit":100}).json()["items"]}
    assert ref in referrals("active") and ref in referrals("to_book")
    assert not any(item["referralId"]==ref for item in appointments("all").values())
    sel=selection(a,ref,new_slot(sb))
    booked=a.post(f"/local/referrals/{ref}/book",headers=csrf,json=sel)
    assert booked.status_code==200,booked.text
    aid=booked.json()["appointments"][0]["appointmentId"]
    assert ref in referrals("active") and ref not in referrals("to_book")
    assert appointments("active")[aid]["referralId"]==ref
    page=a.get("/local/outgoing-appointments",params={"limit":1}).json()
    assert len(page["items"])==1
    if page["nextOffset"] is not None:
        second=a.get("/local/outgoing-appointments",params={"limit":1,"offset":page["nextOffset"]}).json()
        assert second["items"][0]["appointmentId"]!=page["items"][0]["appointmentId"]
    cancelled=a.post(f"/local/referrals/{ref}/cancel",headers=csrf,
                     json={"intent":"CANCEL_BOOKING","reason":"Перенос"})
    assert cancelled.status_code==200,cancelled.text
    assert ref in referrals("to_book") and aid not in appointments("active")
    assert appointments("history")[aid]["status"]=="CANCELLED"
    cancelled_ref=a.post(f"/local/referrals/{ref}/cancel",headers=csrf,
                         json={"intent":"CANCEL_REFERRAL","reason":"Услуга не требуется"})
    assert cancelled_ref.status_code==200,cancelled_ref.text
    assert ref in referrals("history") and ref not in referrals("active")
    assert appointments("history")[aid]["referralStatus"]=="CANCELLED"
    assert a.post("/local/login",json={"login":"c-doctor","password":password}).status_code==200
    assert ref not in referrals("history") and aid not in appointments("all")
    assert a.post("/local/login",json={"login":"a-admin","password":password}).status_code==200
    assert a.get("/local/outgoing-appointments").status_code==403


def test_catalog_mapping_lifecycle_and_scope(two_mis,demo_credentials):
    from medroute.models import Service,ServiceMapping
    tokens,password=demo_credentials
    a,b,sa,sb,csrf,mode,calls,_=two_mis
    local_id=uuid4()
    with sa.begin() as db:
        db.add(Service(id=local_id,organization_id=seed_id("A","org-A"),
                       code="LOCAL-"+str(local_id),name="Отдельная тестовая услуга",active=True))
    def login(user):
        assert a.post("/local/login",json={"login":user,"password":password}).status_code==200
        return {"X-CSRF-Token":a.cookies["medroute_csrf_a"]}
    url="/local/admin/service-mappings"
    payload={"serviceId":str(local_id),"targetOrgCode":"MO-B","externalCode":"CONSULT-01",
             "externalServiceId":str(seed_id("B","service-B"))}
    try:
        # Каталог существует независимо от слотов и не раскрывает услуги МО без договора.
        response=b.get("/v1/organizations/MO-B/services",headers={"Authorization":"Bearer "+tokens["D"],
                       "X-Actor-Ref":"d-admin"})
        assert response.status_code==200 and response.json()["items"]==[]
        assert a.get(url).status_code==403
        assert a.put(url,headers=csrf,json=payload).status_code==403
        wrong=login("c-admin")
        assert a.put(url,headers=wrong,json=payload).status_code==404
        assert a.delete(f"{url}/{local_id}/MO-B",headers=wrong).status_code==404
        admin=login("a-admin")
        catalog=a.get("/local/admin/partner-services",params={"targetOrgCode":"MO-B"}).json()
        assert {x["serviceId"] for x in catalog["items"]}>={payload["externalServiceId"]}
        assert a.put(url,json=payload).status_code==403
        assert a.put(url,headers=admin,json={**payload,"externalServiceId":str(uuid4())}).status_code==409
        assert a.put(url,headers=admin,json={**payload,"externalCode":"UNKNOWN"}).status_code==409
        assert a.put(url,headers=admin,json=payload).status_code==200
        entries=a.get(url).json()["items"]
        assert any(x["serviceId"]==str(local_id) and x["externalCode"]=="CONSULT-01" for x in entries)
        doctor=login("a-doctor")
        ref=a.post("/local/referrals",headers=doctor,json={"patientId":str(seed_id("A","patient-A")),
                    "serviceId":str(local_id),"reason":"Сопоставление разных кодов"}).json()["id"]
        slot=new_slot(sb)
        sel=selection(a,ref,slot)
        admin=login("a-admin")
        assert a.delete(f"{url}/{local_id}/MO-B",headers=admin).status_code==200
        doctor=login("a-doctor")
        # Выбранный до отключения слот не может создать новую запись.
        rejected=a.post(f"/local/referrals/{ref}/book",headers=doctor,json=sel)
        assert rejected.status_code==404,rejected.text
        admin=login("a-admin")
        assert a.put(url,headers=admin,json=payload).status_code==200
        doctor=login("a-doctor")
        sel=selection(a,ref,slot)
        booked=a.post(f"/local/referrals/{ref}/book",headers=doctor,json=sel)
        assert booked.status_code==200 and booked.json()["status"]=="SCHEDULED",booked.text
        admin=login("a-admin")
        assert a.delete(f"{url}/{local_id}/MO-B",headers=admin).status_code==200
        doctor=login("a-doctor")
        assert a.get(f"/local/referrals/{ref}").json()["status"]=="SCHEDULED"
        cancelled=a.post(f"/local/referrals/{ref}/cancel",headers=doctor,json={"intent":"CANCEL_BOOKING","reason":"Перенос"})
        assert cancelled.status_code==200 and cancelled.json()["status"]=="AWAITING_BOOKING"
        auditor=login("a-auditor")
        assert {"SERVICE_MAPPING_SET","SERVICE_MAPPING_REMOVE"}<={x["action"] for x in a.get("/local/audit").json()["items"]}
        assert a.get(url).status_code==403
    finally:
        with sa.begin() as db:
            row=db.get(ServiceMapping,(local_id,seed_id("A","org-B")))
            if row is not None:db.delete(row)
            db.get(Service,local_id).active=False


def test_schedule_errors_preserve_referral_and_validate_response(two_mis,monkeypatch):
    from medroute import sender
    from medroute.peer import PeerUnavailable
    a,b,sa,sb,csrf,mode,calls,_=two_mis
    ref=create(a,csrf);slot=new_slot(sb)
    now=utcnow()
    params={"targetOrgCode":"MO-B","from":now.isoformat(),
            "to":(now+timedelta(days=5)).isoformat()}
    url=f"/local/referrals/{ref}/slots"
    original=sender.call_peer
    def unavailable(*args,**kwargs):raise PeerUnavailable()
    monkeypatch.setattr(sender,"call_peer",unavailable)
    r=a.get(url,params=params)
    assert r.status_code==503 and "недоступна" in r.json()["detail"]
    assert a.get(f"/local/referrals/{ref}").json()["status"]=="DRAFT"
    monkeypatch.setattr(sender,"call_peer",lambda *args,**kwargs:httpx.Response(200,json={"items":[
        {"serviceId":str(seed_id("B","service-B")),"serviceCode":"CONSULT-01"}]}))
    r=a.get(url,params=params)
    assert r.status_code==503 and "некорректное расписание" in r.json()["detail"]
    monkeypatch.setattr(sender,"call_peer",original)
    sel=selection(a,ref,slot)
    assert sel["slotId"]==str(slot)
    with sa() as db:
        assert db.scalar(select(func.count()).select_from(OutboundCommand).where(OutboundCommand.referral_id==UUID(ref)))==0


def test_remapping_after_cancellation_preserves_service_identity(two_mis):
    from medroute.models import Service,ServiceMapping,AgreementService,RemoteAppointment
    a,b,sa,sb,csrf,mode,calls,_=two_mis
    ref=create(a,csrf);slot=new_slot(sb)
    sel=selection(a,ref,slot)
    booked=a.post(f"/local/referrals/{ref}/book",headers=csrf,json=sel)
    assert booked.status_code==200 and booked.json()["status"]=="SCHEDULED",booked.text
    aid=booked.json()["appointments"][0]["appointmentId"]
    assert a.post(f"/local/referrals/{ref}/cancel",headers=csrf,json={"intent":"CANCEL_BOOKING","reason":"Перенос"}).json()["status"]=="AWAITING_BOOKING"
    aid2=uuid4()
    code="ALT-"+str(aid2)
    with sb.begin() as db:
        db.add(Service(id=aid2,organization_id=seed_id("B","org-B"),code=code,name="Другая услуга",active=True))
        db.flush()
        db.add(AgreementService(agreement_id=seed_id("B","agreement-A"),service_id=aid2,receiver_org_id=seed_id("B","org-B")))
    other_slot=new_slot(sb,service_id=aid2)
    with sa.begin() as db:
        m=db.get(ServiceMapping,(seed_id("A","service-A"),seed_id("A","org-B")))
        old=(m.external_code,m.external_service_id)
        m.external_code=code;m.external_service_id=aid2
    try:
        now=utcnow()
        rejected=a.get(f"/local/referrals/{ref}/slots",params={"targetOrgCode":"MO-B","from":now.isoformat(),
                     "to":(now+timedelta(days=5)).isoformat()})
        assert rejected.status_code==409 and "Услуга партнёра изменилась" in rejected.json()["detail"]
        direct=a.post(f"/local/referrals/{ref}/book",headers=csrf,json={**sel,"slotId":str(other_slot),"serviceId":str(aid2)})
        assert direct.status_code==409 and "Услуга партнёра изменилась" in direct.json()["detail"]
        state=a.get(f"/local/referrals/{ref}").json()
        assert state["status"]=="AWAITING_BOOKING" and state["appointments"][0]["appointmentId"]==aid
        assert state["appointments"][0]["status"]=="CANCELLED"
        # Новый независимый referral вправе пользоваться новым соответствием.
        another=create(a,csrf);new_sel=selection(a,another,other_slot)
        new=a.post(f"/local/referrals/{another}/book",headers=csrf,json=new_sel)
        assert new.status_code==200 and new.json()["status"]=="SCHEDULED",new.text
        assert a.post(f"/local/referrals/{another}/cancel",headers=csrf,json={"intent":"CANCEL_BOOKING","reason":"Тест"}).status_code==200
    finally:
        with sa.begin() as db:
            m=db.get(ServiceMapping,(seed_id("A","service-A"),seed_id("A","org-B")))
            m.external_code,m.external_service_id=old
        with sb.begin() as db:
            db.get(Service,aid2).active=False
    restored=selection(a,ref,new_slot(sb))
    again=a.post(f"/local/referrals/{ref}/book",headers=csrf,json=restored)
    assert again.status_code==200 and again.json()["status"]=="SCHEDULED",again.text
    assert {x["status"] for x in again.json()["appointments"]}=={"BOOKED","CANCELLED"}
