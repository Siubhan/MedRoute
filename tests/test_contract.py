"""Проверки согласованного OpenAPI v1 и фактических HTTP-тел."""
import copy
from pathlib import Path
from datetime import timedelta
from uuid import uuid4

import yaml
import pytest
from jsonschema import Draft202012Validator,RefResolver,FormatChecker

from medroute.auth import utcnow
from medroute.app import create_app
from medroute.settings import Settings
from tests.test_booking import headers,body,new_slot
from tests.test_sender import two_mis
from tests.test_lifecycle import booked,receiver_login

SPEC=yaml.safe_load((Path(__file__).resolve().parents[1]/"docs/api/openapi.yaml").read_text())
RESOLVER=RefResolver.from_schema(SPEC)
BASE="/v1/organizations/{orgCode}"
ACTUAL="/v1/organizations/MO-B"

def deref(x):
    while "$ref" in x:x=RESOLVER.resolve(x["$ref"])[1]
    return x

def validate(schema,body):
    Draft202012Validator(schema,resolver=RESOLVER,format_checker=FormatChecker()).validate(body)

def response(path,method,r):
    expected=deref(SPEC["paths"][BASE+path][method]["responses"][str(r.status_code)])
    ctype=r.headers["content-type"].split(";")[0]
    validate(expected["content"][ctype]["schema"],r.json())
    assert r.headers.get("x-correlation-id")
    if ctype=="application/problem+json":
        assert r.json()["status"]==r.status_code
        assert r.headers["x-correlation-id"]==r.json()["correlationId"]
    return r.json()

def test_contract_examples_and_route_declarations():
    n=0
    for schema in SPEC["components"]["schemas"].values():
        Draft202012Validator.check_schema(schema)
        for example in schema.get("examples",[]):
            validate(schema,example);n+=1
    app=create_app(Settings("A","postgresql+psycopg://user@127.0.0.1/test"))
    declared={(path,method) for path,item in app.openapi()["paths"].items() if path.startswith("/v1/")
              for method in item if method in {"get","post","put","patch","delete"}}
    expected=set()
    for path,item in SPEC["paths"].items():
        for method in ("get","post"):
            if method not in item:continue
            expected.add((path,method))
            op=item[method];target="https://mis-a.example" if op["operationId"]=="receiveEvent" else "https://mis-b.example"
            assert item["servers"][0]["url"]==target
            for param in [deref(p) for p in item.get("parameters",[])+op.get("parameters",[])]:
                if "example" in param:validate(param["schema"],param["example"]);n+=1
            for obj in [op.get("requestBody",{})]+[deref(s) for s in op["responses"].values()]:
                for media in obj.get("content",{}).values():
                    if "example" in media:validate(media["schema"],media["example"]);n+=1
                for header in obj.get("headers",{}).values():
                    header=deref(header)
                    if "example" in header:validate(header["schema"],header["example"]);n+=1
    assert n==124 and declared==expected and len(expected)==9

def test_invalid_contract_states():
    schemas=SPEC["components"]["schemas"]
    x=copy.deepcopy(schemas["AppointmentSnapshot"]["examples"][0]);x["latestConclusionVersion"]=1
    assert not Draft202012Validator(schemas["AppointmentSnapshot"],resolver=RESOLVER).is_valid(x)
    book=SPEC["paths"][BASE+"/appointments"]["post"]["responses"]["201"]["content"]["application/json"]
    cancel=SPEC["paths"][BASE+"/appointments/{appointmentId}/cancel"]["post"]["responses"]["200"]["content"]["application/json"]
    assert not Draft202012Validator(book["schema"],resolver=RESOLVER).is_valid(cancel["example"])
    assert not Draft202012Validator(cancel["schema"],resolver=RESOLVER).is_valid(book["example"])

def test_real_responses_for_all_nine_operations(two_mis,demo_credentials,monkeypatch):
    from medroute import lifecycle
    a,b,sa,sb,csrf,mode,calls,password=two_mis;tokens,_=demo_credentials
    catalog=response("/services","get",b.get(ACTUAL+"/services",headers=headers(tokens)))
    assert any(s["code"]=="CONSULT-01" for s in catalog["items"])
    response("/services","get",b.get(ACTUAL+"/services"))
    response("/services","get",b.get(ACTUAL+"/services",headers=headers(tokens),params={"limit":0}))
    slot=new_slot(sb);now=utcnow()
    r=b.get(ACTUAL+"/slots",headers=headers(tokens),params={"serviceCode":"CONSULT-01",
        "from":now.isoformat(),"to":(now+timedelta(days=5)).isoformat()})
    assert r.status_code==200
    response("/slots","get",r)
    key=uuid4()
    r=b.post(ACTUAL+"/appointments",headers=headers(tokens,key=key),json=body(slot))
    assert r.status_code==201
    result=response("/appointments","post",r)
    aid=result["appointment"]["appointmentId"]
    response("/commands/{commandKey}","get",b.get(ACTUAL+f"/commands/{key}",headers=headers(tokens)))
    response("/appointments/{appointmentId}","get",b.get(ACTUAL+f"/appointments/{aid}",headers=headers(tokens)))
    response("/appointments/{appointmentId}/cancel","post",b.post(ACTUAL+f"/appointments/{aid}/cancel",
        headers=headers(tokens,key=uuid4()),json={"reason":"synthetic"}))
    response("/appointments","post",b.post(ACTUAL+"/appointments",headers=headers(tokens,key=uuid4()),json={}))
    # Второй приём — сквозной, включая версию заключения и входящее событие.
    ref,slot,aid=booked(two_mis)
    from medroute.models import ScheduleSlot
    with sb() as db:later=db.get(ScheduleSlot,slot).starts_at+timedelta(minutes=31)
    monkeypatch.setattr(lifecycle,"utcnow",lambda:later)
    h=receiver_login(b,password)
    assert b.post(f"/local/appointments/{aid}/outcome",headers=h,json={"status":"COMPLETED"}).status_code==200
    assert b.post(f"/local/appointments/{aid}/conclusions",headers=h,json={"text":"Синтетическое"}).status_code==201
    events=response("/appointments/{appointmentId}/events","get",b.get(ACTUAL+f"/appointments/{aid}/events",
                            params={"afterRevision":0},headers=headers(tokens)))["items"]
    response("/appointments/{appointmentId}/conclusions/{version}","get",
             b.get(ACTUAL+f"/appointments/{aid}/conclusions/1",headers=headers(tokens)))
    for event in events:
        response("/events","post",a.post("/v1/organizations/MO-A/events",
                                  headers={"Authorization":"Bearer "+tokens["B"]},json=event))
    assert a.get(f"/local/referrals/{ref}").json()["status"]=="CLOSED"
