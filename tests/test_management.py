from datetime import timedelta
from fastapi.testclient import TestClient
from medroute.app import create_app
from medroute.auth import utcnow
from medroute.seed import seed_id
from tests.test_booking import headers,body

def login(client,password,user):
    r=client.post("/local/login",json={"login":user,"password":password})
    assert r.status_code==200,r.text
    return {"X-CSRF-Token":client.cookies["medroute_csrf_b"]}

def test_agreement_admin_schedule_and_audit_scope(demo_databases,demo_credentials):
    tokens,password=demo_credentials;settings,_,sessions=demo_databases["B"]
    with TestClient(create_app(settings)) as client:
        csrf=login(client,password,"b-admin")
        data=client.get("/local/admin/agreements").json()
        assert len(data["items"])>=2
        svc=str(seed_id("B","service-B"))
        new=client.post("/local/admin/agreements",headers=csrf,json={"senderOrgCode":"MO-D",
            "status":"ACTIVE","validFrom":(utcnow()-timedelta(days=1)).isoformat(),
            "validUntil":None,"serviceIds":[svc]})
        assert new.status_code==201,new.text
        id=new.json()["id"]
        assert client.get("/local/schedule").status_code==403
        csrf=login(client,password,"b-scheduler")
        now=utcnow()+timedelta(days=8)
        slot=client.post("/local/schedule/slots",headers=csrf,json={"serviceId":svc,
                     "practitionerId":str(seed_id("B","doctor-B")),"startsAt":now.isoformat(),
                     "endsAt":(now+timedelta(minutes=30)).isoformat(),"capacity":2,"status":"OPEN",
                     "partnerAccess":"ALLOWLIST","allowedOrgCodes":["MO-D"]})
        assert slot.status_code==201,slot.text
        sid=slot.json()["id"]
        params={"serviceCode":"CONSULT-01","from":(now-timedelta(hours=1)).isoformat(),"to":(now+timedelta(hours=1)).isoformat()}
        assert client.get("/v1/organizations/MO-B/slots",headers=headers(tokens,"D"),params=params).json()["items"][0]["slotId"]==sid
        assert client.get("/v1/organizations/MO-B/slots",headers=headers(tokens,"A"),params=params).json()["items"]==[]
        changed=client.put("/local/schedule/slots/"+sid,headers=csrf,json={"status":"OPEN","capacity":2,
                     "partnerAccess":"NONE","allowedOrgCodes":["MO-D"]})
        assert changed.status_code==200
        assert client.get("/v1/organizations/MO-B/slots",headers=headers(tokens,"D"),params=params).json()["items"]==[]
        csrf=login(client,password,"b-admin")
        update=client.put("/local/admin/agreements/"+id,headers=csrf,json={"status":"REVOKED",
            "validFrom":new.json()["validFrom"],"validUntil":None,"serviceIds":[svc]})
        assert update.status_code==200
        assert client.get("/v1/organizations/MO-B/slots",headers=headers(tokens,"D"),params=params).status_code==403
        csrf=login(client,password,"b-auditor")
        audit=client.get("/local/audit").json()["items"]
        assert {"AGREEMENT_CREATE","AGREEMENT_UPDATE","SLOT_CREATE","SLOT_UPDATE"}<={x["action"] for x in audit}
        assert all("text" not in x and "password" not in x for x in audit)
        assert client.get("/local/admin/agreements").status_code==403
