"""Детерминированные синтетические записи; секреты поступают из локального окружения."""
import os
from datetime import timedelta, timezone
from uuid import uuid5, NAMESPACE_URL

from sqlalchemy import select, text

from .auth import digest, password_hash, utcnow
from .db import make_engine, make_session_factory
from .models import (AgreementService, DemoSeed, IntegrationCredential, LocalUser,
                     Organization, PartnerAgreement, Patient, PatientMapping, Practitioner,
                     ScheduleSlot, Service, ServiceMapping, SlotPartner)
from .settings import Settings

CODES = ("A", "B", "C", "D")

def seed_id(mis, name):
    return uuid5(NAMESPACE_URL, f"medroute-demo/{mis}/{name}")

def seed_demo(db, mis: str, tokens: dict[str, str], password: str):
    if mis not in {"A","B"} or set(tokens) != set(CODES):
        raise ValueError("Invalid demo configuration")
    if len(set(tokens.values())) != 4 or any(len(x) < 32 for x in tokens.values()) or len(password) < 24:
        raise ValueError("Generate distinct local credentials before seeding")
    db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": 879451})
    if db.get(DemoSeed, "initial") is not None:
        return False
    if db.scalar(select(Organization.id).limit(1)) is not None:
        raise ValueError("Seed allowed only on a fresh demo database")
    local = ("A","C","D") if mis == "A" else ("B",)
    remote = ("B",) if mis == "A" else ("A","C","D")
    orgs = {c: Organization(id=seed_id(mis, "org-"+c), external_code="MO-"+c,
                            name="Тестовая МО "+c, is_local=c in local) for c in CODES}
    db.add_all(orgs.values())
    db.flush()
    patients = {}
    docs = {}
    services = {}
    for c in local:
        patients[c] = Patient(id=seed_id(mis,"patient-"+c), organization_id=orgs[c].id,
                              reference=f"PATIENT-{c}-001", display_name=f"Тестовый пациент {c}01")
        docs[c] = Practitioner(id=seed_id(mis,"doctor-"+c), organization_id=orgs[c].id,
                               reference=f"PRACTITIONER-{c}-01", display_name=f"Врач {c}01", active=True)
        services[c] = Service(id=seed_id(mis,"service-"+c), organization_id=orgs[c].id,
                              code="CONSULT-01", name="Консультация", active=True)
    db.add_all([*patients.values(), *docs.values(), *services.values()])
    db.flush()
    for c in local:
        for role in ("DOCTOR", "RECEIVER", "SCHEDULER", "ADMIN", "AUDITOR"):
            db.add(LocalUser(id=seed_id(mis,f"user-{c}-{role}"), org_id=orgs[c].id,
                             practitioner_id=docs[c].id if role in {"DOCTOR","RECEIVER"} else None,
                             login=c.lower()+"-"+role.lower(), role=role, active=True,
                             password_hash=password_hash(password)))
        for s in remote:
            db.add(IntegrationCredential(id=seed_id(mis,f"credential-{s}-{c}"), source_org_id=orgs[s].id,
                                         target_org_id=orgs[c].id, token_hash=digest(tokens[s]), active=True))
            db.add(ServiceMapping(sender_service_id=services[c].id, target_org_id=orgs[s].id,
                                  external_code="CONSULT-01",external_service_id=seed_id("B" if s=="B" else "A","service-"+s)))
    now = utcnow()
    if mis == "B":
        for c in ("A","C","D"):
            patient = Patient(id=seed_id(mis,"mapped-patient-"+c), organization_id=orgs["B"].id,
                              reference=f"PATIENT-B-FROM-{c}", display_name=f"Тестовый пациент {c}01")
            db.add(patient); db.flush()
            db.add(PatientMapping(source_org_id=orgs[c].id,target_org_id=orgs["B"].id,
                                  external_ref=f"PATIENT-{c}-001",patient_id=patient.id))
        for c in ("A","C"):
            agreement=PartnerAgreement(id=seed_id(mis,"agreement-"+c), sender_org_id=orgs[c].id,
                                        receiver_org_id=orgs["B"].id,status="ACTIVE",
                                        valid_from=now-timedelta(days=1),valid_until=now+timedelta(days=365))
            db.add(agreement);db.flush()
            db.add(AgreementService(agreement_id=agreement.id,service_id=services["B"].id,
                                    receiver_org_id=orgs["B"].id))
    for c in local:
        start=(now+timedelta(days=2)).replace(hour=10,minute=0,second=0,microsecond=0)
        for i,(mode,capacity) in enumerate((("ALL_AGREED",1),("ALLOWLIST",2),("NONE",1),("ALLOWLIST",1))):
            slot=ScheduleSlot(id=seed_id(mis,f"slot-{c}-{i}"),organization_id=orgs[c].id,
                              service_id=services[c].id,practitioner_id=docs[c].id,
                              starts_at=start+timedelta(hours=i),ends_at=start+timedelta(hours=i,minutes=30),
                              capacity=capacity,status="OPEN",partner_access=mode)
            db.add(slot);db.flush()
            if mis=="B" and i==1:
                db.add(SlotPartner(slot_id=slot.id,organization_id=orgs["A"].id))
    db.add(DemoSeed(name="initial"))
    db.flush()
    return True

def main():
    settings=Settings.from_env()
    # Секреты из конфигурации никогда не выводятся в stderr или stdout.
    tokens={c:os.environ[f"MEDROUTE_TOKEN_{c}"] for c in CODES}
    password=os.environ["MEDROUTE_DEMO_PASSWORD"]
    engine=make_engine(settings.database_url)
    try:
        with make_session_factory(engine).begin() as db:
            changed=seed_demo(db,settings.mis,tokens,password)
        print(f"МИС {settings.mis}: {'тестовые данные созданы' if changed else 'тестовые данные уже существуют'}")
    finally:
        engine.dispose()

if __name__=="__main__":
    main()
