"""Два реальных HTTP-процесса и две независимые PostgreSQL БД."""
import os
import socket
import subprocess
import sys
import time
from contextlib import contextmanager, ExitStack
from datetime import timedelta

import httpx
from medroute.auth import utcnow
from medroute.seed import seed_id
from tests.test_booking import new_slot

def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        return sock.getsockname()[1]

@contextmanager
def server(mis,url,port,peer_port,tokens):
    env={**os.environ,"MEDROUTE_MIS":mis,"MEDROUTE_DATABASE_URL":url,
         "MEDROUTE_PEER_URL":f"http://127.0.0.1:{peer_port}",
         **{"MEDROUTE_TOKEN_"+c:t for c,t in tokens.items()}}
    process=subprocess.Popen([sys.executable,"-m","uvicorn","medroute.app:create_app","--factory",
                              "--host","127.0.0.1","--port",str(port),"--no-access-log"],
                             env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    try:
        base=f"http://127.0.0.1:{port}"
        with httpx.Client(base_url=base,trust_env=False,timeout=3.0) as client:
            for _ in range(80):
                if process.poll() is not None:raise AssertionError(f"МИС {mis} unexpectedly stopped")
                try:
                    r=client.get("/healthz")
                    if r.status_code==200:break
                except httpx.RequestError:pass
                time.sleep(.1)
            else:raise AssertionError(f"МИС {mis} not ready")
            yield client
    finally:
        process.terminate()
        try:process.wait(timeout=5)
        except subprocess.TimeoutExpired:process.kill();process.wait(timeout=5)

def test_live_http_two_mis(demo_databases,demo_credentials):
    tokens,password=demo_credentials
    pa,pb=free_port(),free_port()
    while pb==pa:pb=free_port()
    assert demo_databases["A"][0].database_url!=demo_databases["B"][0].database_url
    slot=new_slot(demo_databases["B"][2])
    with ExitStack() as stack:
        b=stack.enter_context(server("B",demo_databases["B"][0].database_url,pb,pa,tokens))
        a=stack.enter_context(server("A",demo_databases["A"][0].database_url,pa,pb,tokens))
        assert a.get("/healthz").json()["mis"]=="A" and b.get("/healthz").json()["mis"]=="B"
        assert a.post("/local/login",json={"login":"a-doctor","password":password}).status_code==200
        csrf={"X-CSRF-Token":a.cookies["medroute_csrf_a"]}
        ref=a.post("/local/referrals",headers=csrf,json={"patientId":str(seed_id("A","patient-A")),
                    "serviceId":str(seed_id("A","service-A")),"reason":"Синтетический HTTP прогон"}).json()["id"]
        now=utcnow()
        items=a.get(f"/local/referrals/{ref}/slots",params={"targetOrgCode":"MO-B","from":now.isoformat(),
                       "to":(now+timedelta(days=5)).isoformat(),"limit":100}).json()["items"]
        offer=next(x for x in items if x["slotId"]==str(slot))
        res=a.post(f"/local/referrals/{ref}/book",headers=csrf,json={"targetOrgCode":"MO-B","slotId":offer["slotId"],
                    "serviceId":offer["serviceId"],"agreementId":offer["agreementIds"][0]})
        assert res.status_code==200 and res.json()["status"]=="SCHEDULED",res.text
        id=res.json()["appointments"][0]["appointmentId"]
        assert b.get(f"/v1/organizations/MO-B/appointments/{id}",headers={"Authorization":"Bearer "+tokens["A"]}).json()["status"]=="BOOKED"
