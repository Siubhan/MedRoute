"""Локальные настройки партнёрства, расписание и аудит."""
from typing import Literal
from uuid import UUID,uuid4
from fastapi import APIRouter,Depends,HTTPException,Request
from pydantic import AwareDatetime,BaseModel,ConfigDict,Field,model_validator
from sqlalchemy import delete,select

from .auth import Actor,roles,require_owner,utcnow
from .audit import record as audit_record
from .booking import active_count
from .models import (AgreementService,AuditEvent,Organization,PartnerAgreement,Practitioner,
                     ScheduleSlot,Service,SlotPartner)

router=APIRouter(prefix="/local")

class AgreementUpdate(BaseModel):
    model_config=ConfigDict(extra="forbid")
    status:Literal["DRAFT","ACTIVE","REVOKED"]
    validFrom:AwareDatetime
    validUntil:AwareDatetime|None=None
    serviceIds:list[UUID]=Field(min_length=1,max_length=50)
    @model_validator(mode="after")
    def consistent(self):
        if self.validUntil and self.validFrom>=self.validUntil:raise ValueError("Invalid agreement dates")
        if len(set(self.serviceIds))!=len(self.serviceIds):raise ValueError("Duplicate service")
        return self

class AgreementCreate(AgreementUpdate):
    senderOrgCode:str=Field(min_length=1,max_length=100)

class SlotUpdate(BaseModel):
    model_config=ConfigDict(extra="forbid")
    status:Literal["OPEN","CLOSED"]
    capacity:int=Field(ge=1,le=100)
    partnerAccess:Literal["NONE","ALL_AGREED","ALLOWLIST"]
    allowedOrgCodes:list[str]|None=Field(default=None,max_length=50)

class SlotCreate(SlotUpdate):
    serviceId:UUID
    practitionerId:UUID
    startsAt:AwareDatetime
    endsAt:AwareDatetime
    @model_validator(mode="after")
    def consistent(self):
        if self.startsAt>=self.endsAt:raise ValueError("Invalid slot dates")
        return self

def remote_orgs(db):
    return [{"code":o.external_code,"name":o.name}
            for o in db.scalars(select(Organization).where(Organization.is_local.is_(False)).order_by(Organization.external_code))]

def local_services(db,org_id):
    return [{"id":str(s.id),"name":s.name,"code":s.code}
            for s in db.scalars(select(Service).where(Service.organization_id==org_id,Service.active.is_(True)).order_by(Service.name))]

def validate_services(db,actor,ids):
    rows=db.scalars(select(Service.id).where(Service.organization_id==actor.org_id,
                         Service.id.in_(ids),Service.active.is_(True))).all()
    if set(rows)!=set(ids):raise HTTPException(400,"Выберите услуги своей МО")

def agreement_view(db,row):
    return {"id":str(row.id),"senderOrgCode":db.get(Organization,row.sender_org_id).external_code,
            "status":row.status,"validFrom":row.valid_from.isoformat(),
            "validUntil":row.valid_until.isoformat() if row.valid_until else None,
            "serviceIds":[str(x) for x in db.scalars(select(AgreementService.service_id)
                                     .where(AgreementService.agreement_id==row.id).order_by(AgreementService.service_id))]}

def assign_services(db,row,ids):
    db.execute(delete(AgreementService).where(AgreementService.agreement_id==row.id))
    db.add_all([AgreementService(agreement_id=row.id,service_id=id,receiver_org_id=row.receiver_org_id) for id in ids])
    db.flush()

@router.get("/admin/agreements")
def agreements(request:Request,actor:Actor=Depends(roles("ADMIN"))):
    with request.app.state.sessions() as db:
        return {"partners":remote_orgs(db),"services":local_services(db,actor.org_id),
                "items":[agreement_view(db,x) for x in db.scalars(select(PartnerAgreement)
                   .where(PartnerAgreement.receiver_org_id==actor.org_id).order_by(PartnerAgreement.valid_from.desc()).limit(100))]}

@router.post("/admin/agreements",status_code=201)
def add_agreement(data:AgreementCreate,request:Request,actor:Actor=Depends(roles("ADMIN"))):
    with request.app.state.sessions.begin() as db:
        sender=db.scalar(select(Organization).where(Organization.external_code==data.senderOrgCode,
                                                   Organization.is_local.is_(False)))
        if not sender:raise HTTPException(400,"Выберите МО-партнёра")
        validate_services(db,actor,data.serviceIds)
        row=PartnerAgreement(id=uuid4(),sender_org_id=sender.id,receiver_org_id=actor.org_id,
                            status=data.status,valid_from=data.validFrom,valid_until=data.validUntil)
        db.add(row);db.flush();assign_services(db,row,data.serviceIds)
        audit_record(db,scope_org_id=actor.org_id,actor_org_id=actor.org_id,actor_ref=actor.login,
                     action="AGREEMENT_CREATE",object_type="AGREEMENT",object_id=row.id)
        return agreement_view(db,row)

@router.put("/admin/agreements/{agreement_id}")
def edit_agreement(agreement_id:UUID,data:AgreementUpdate,request:Request,actor:Actor=Depends(roles("ADMIN"))):
    with request.app.state.sessions.begin() as db:
        row=db.scalar(select(PartnerAgreement).where(PartnerAgreement.id==agreement_id,
                       PartnerAgreement.receiver_org_id==actor.org_id).with_for_update())
        if row is None:raise HTTPException(404,"Соглашение не найдено")
        validate_services(db,actor,data.serviceIds)
        row.status=data.status;row.valid_from=data.validFrom;row.valid_until=data.validUntil
        assign_services(db,row,data.serviceIds)
        audit_record(db,scope_org_id=actor.org_id,actor_org_id=actor.org_id,actor_ref=actor.login,
                     action="AGREEMENT_UPDATE",object_type="AGREEMENT",object_id=row.id)
        return agreement_view(db,row)

def slot_view(db,row):
    return {"id":str(row.id),"serviceId":str(row.service_id),
            "service":db.get(Service,row.service_id).name,
            "practitionerId":str(row.practitioner_id),
            "practitioner":db.get(Practitioner,row.practitioner_id).display_name,
            "startsAt":row.starts_at.isoformat(),"endsAt":row.ends_at.isoformat(),"status":row.status,
            "capacity":row.capacity,"occupied":active_count(db,row.id),"partnerAccess":row.partner_access,
            "allowedOrgCodes":list(db.scalars(select(Organization.external_code)
                .join(SlotPartner,SlotPartner.organization_id==Organization.id)
                .where(SlotPartner.slot_id==row.id).order_by(Organization.external_code)))}

def set_allowlist(db,row,codes):
    if codes is None:return
    if len(codes)!=len(set(codes)):raise HTTPException(400,"Дубли МО")
    ids=list(db.scalars(select(Organization.id).where(Organization.external_code.in_(codes),
                                                        Organization.is_local.is_(False))))
    if len(ids)!=len(codes):raise HTTPException(400,"Выберите МО-партнёров")
    db.execute(delete(SlotPartner).where(SlotPartner.slot_id==row.id))
    db.add_all([SlotPartner(slot_id=row.id,organization_id=id) for id in ids])
    db.flush()

@router.get("/schedule")
def schedule(request:Request,actor:Actor=Depends(roles("SCHEDULER"))):
    with request.app.state.sessions() as db:
        return {"partners":remote_orgs(db),"services":local_services(db,actor.org_id),
                "practitioners":[{"id":str(p.id),"name":p.display_name} for p in db.scalars(select(Practitioner)
                     .where(Practitioner.organization_id==actor.org_id,Practitioner.active.is_(True)))],
                "items":[slot_view(db,x) for x in db.scalars(select(ScheduleSlot)
                   .where(ScheduleSlot.organization_id==actor.org_id).order_by(ScheduleSlot.starts_at.desc()).limit(100))]}

@router.post("/schedule/slots",status_code=201)
def create_slot(data:SlotCreate,request:Request,actor:Actor=Depends(roles("SCHEDULER"))):
    with request.app.state.sessions.begin() as db:
        validate_services(db,actor,[data.serviceId])
        doc=db.get(Practitioner,data.practitionerId)
        if not doc or doc.organization_id!=actor.org_id or not doc.active:
            raise HTTPException(400,"Выберите врача своей МО")
        if data.startsAt<=utcnow():raise HTTPException(400,"Слот должен начинаться в будущем")
        row=ScheduleSlot(id=uuid4(),organization_id=actor.org_id,service_id=data.serviceId,
              practitioner_id=doc.id,starts_at=data.startsAt,ends_at=data.endsAt,
              capacity=data.capacity,status=data.status,partner_access=data.partnerAccess)
        db.add(row);db.flush();set_allowlist(db,row,data.allowedOrgCodes)
        audit_record(db,scope_org_id=actor.org_id,actor_org_id=actor.org_id,actor_ref=actor.login,
                     action="SLOT_CREATE",object_type="SLOT",object_id=row.id)
        return slot_view(db,row)

@router.put("/schedule/slots/{slot_id}")
def edit_slot(slot_id:UUID,data:SlotUpdate,request:Request,actor:Actor=Depends(roles("SCHEDULER"))):
    with request.app.state.sessions.begin() as db:
        row=db.scalar(select(ScheduleSlot).where(ScheduleSlot.id==slot_id,
                      ScheduleSlot.organization_id==actor.org_id).with_for_update())
        if row is None:raise HTTPException(404,"Слот не найден")
        if data.capacity<active_count(db,row.id):raise HTTPException(409,"Нельзя уменьшить вместимость ниже числа записей")
        row.status=data.status;row.capacity=data.capacity;row.partner_access=data.partnerAccess
        set_allowlist(db,row,data.allowedOrgCodes)
        audit_record(db,scope_org_id=actor.org_id,actor_org_id=actor.org_id,actor_ref=actor.login,
                     action="SLOT_UPDATE",object_type="SLOT",object_id=row.id)
        return slot_view(db,row)

@router.get("/audit")
def audit(request:Request,actor:Actor=Depends(roles("AUDITOR"))):
    with request.app.state.sessions() as db:
        items=db.scalars(select(AuditEvent).where(AuditEvent.scope_org_id==actor.org_id)
                         .order_by(AuditEvent.occurred_at.desc(),AuditEvent.id.desc()).limit(200))
        return {"items":[{"occurredAt":x.occurred_at.isoformat(),"actorRef":x.actor_ref,
                         "actorOrgCode":db.get(Organization,x.actor_org_id).external_code,
                         "action":x.action,"objectType":x.object_type,"objectId":x.object_id,
                         "outcome":x.outcome,"correlationId":str(x.correlation_id)} for x in items]}
