"""Приём, отмена и версии заключений в МИС владельца записи."""
from uuid import UUID
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, func
from fastapi import HTTPException

from .api_common import ApiError
from .audit import record as audit_record
from .auth import require_owner, utcnow
from .booking import add_outbox, appointment_snapshot, scoped_appointment
from .models import Appointment, ConclusionVersion, InboundReferral, Patient, Practitioner, ScheduleSlot

class CancellationInput(BaseModel):
    model_config=ConfigDict(extra="forbid")
    reason:str=Field(min_length=1,max_length=1000)

class OutcomeInput(BaseModel):
    model_config=ConfigDict(extra="forbid")
    status:Literal["COMPLETED","NO_SHOW"]

class ConclusionInput(BaseModel):
    model_config=ConfigDict(extra="forbid")
    text:str=Field(min_length=1,max_length=40000)
    changeReason:str|None=Field(default=None,min_length=1,max_length=1000)

def locked_appointment(db,appt):
    slot=db.scalar(select(ScheduleSlot).where(ScheduleSlot.id==appt.slot_id).with_for_update())
    current=db.scalar(select(Appointment).where(Appointment.id==appt.id)
                      .with_for_update().execution_options(populate_existing=True))
    return current,slot

def cancel_partner(db,ctx,appointment_id,data):
    # Для прежней записи действует техническая авторизация, не текущее право новой записи.
    appt,slot=locked_appointment(db,scoped_appointment(db,ctx,appointment_id))
    if appt.status!="BOOKED" or slot.starts_at<=utcnow():
        raise ApiError("INVALID_APPOINTMENT_STATE")
    if not data.reason.strip():
        raise ApiError("INVALID_REQUEST")
    appt.status="CANCELLED"
    appt.cancel_reason=data.reason.strip()
    appt.cancelled_at=utcnow()
    appt.revision+=1
    db.flush()
    add_outbox(db,appt,"APPOINTMENT_CANCELLED")
    return appt

def get_local_appointment(db,actor,appointment_id):
    appt=db.get(Appointment,appointment_id)
    if appt is None:
        raise HTTPException(404,"Приём не найден")
    slot=db.get(ScheduleSlot,appt.slot_id)
    require_owner(actor,appt.provider_org_id,slot.practitioner_id if actor.role=="RECEIVER" else None)
    return appt,slot

def local_appointment_view(db,appt,slot,actor):
    result={"id":str(appt.id),"startsAt":slot.starts_at.isoformat(),"endsAt":slot.ends_at.isoformat(),
            "status":appt.status,"revision":appt.revision,"partner":appt.inbound_referral_id is not None}
    if actor.role=="RECEIVER":
        result["patient"]=db.get(Patient,appt.patient_id).display_name
        result["reason"]=(appt.referral_snapshot or {}).get("reason","")
        result["versions"]=[{"version":v.version,"createdAt":v.created_at.isoformat(),"text":v.document_text,
                             **({"changeReason":v.change_reason} if v.change_reason else {})}
                    for v in db.scalars(select(ConclusionVersion).where(ConclusionVersion.appointment_id==appt.id)
                                         .order_by(ConclusionVersion.version))]
    return result

def set_outcome(db,actor,appointment_id,data):
    if actor.role!="RECEIVER":
        raise HTTPException(403,"Недостаточно прав")
    appt,_=get_local_appointment(db,actor,appointment_id)
    appt,slot=locked_appointment(db,appt)
    require_owner(actor,appt.provider_org_id,slot.practitioner_id)
    if appt.status!="BOOKED" or slot.starts_at>utcnow():
        raise HTTPException(409,"Нельзя зафиксировать этот исход приёма")
    appt.status=data.status
    appt.revision+=1
    db.flush()
    add_outbox(db,appt,"APPOINTMENT_"+appt.status)
    audit_record(db,scope_org_id=actor.org_id,actor_org_id=actor.org_id,actor_ref=actor.login,
                 action="APPOINTMENT_"+appt.status,object_type="APPOINTMENT",object_id=appt.id)
    return appt,slot

def write_conclusion(db,actor,appointment_id,data):
    if actor.role!="RECEIVER":
        raise HTTPException(403,"Недостаточно прав")
    appt,_=get_local_appointment(db,actor,appointment_id)
    appt,slot=locked_appointment(db,appt)
    require_owner(actor,appt.provider_org_id,slot.practitioner_id)
    if appt.status!="COMPLETED":
        raise HTTPException(409,"Заключение доступно после состоявшегося приёма")
    if not data.text.strip():
        raise HTTPException(400,"Введите заключение")
    version=db.scalar(select(func.coalesce(func.max(ConclusionVersion.version),0))
                     .where(ConclusionVersion.appointment_id==appt.id))+1
    if version>=2 and not (data.changeReason and data.changeReason.strip()):
        raise HTTPException(400,"Укажите причину исправления заключения")
    db.add(ConclusionVersion(appointment_id=appt.id,version=version,author_id=actor.practitioner_id,
                             document_text=data.text,change_reason=data.changeReason))
    appt.revision+=1; db.flush()
    add_outbox(db,appt,"CONCLUSION_AVAILABLE" if version==1 else "CONCLUSION_REVISED",version)
    audit_record(db,scope_org_id=actor.org_id,actor_org_id=actor.org_id,actor_ref=actor.login,
                 action="WRITE_CONCLUSION",object_type="APPOINTMENT",object_id=appt.id)
    return appt,slot

def conclusion_document(db,ctx,appointment_id,version):
    scoped_appointment(db,ctx,appointment_id)
    doc=db.get(ConclusionVersion,(appointment_id,version))
    if doc is None:raise ApiError("RESOURCE_NOT_FOUND")
    out={"appointmentId":str(appointment_id),"version":version,"authorRef":db.get(Practitioner,doc.author_id).reference,
         "createdAt":doc.created_at.isoformat(),"text":doc.document_text}
    if doc.change_reason:out["changeReason"]=doc.change_reason
    return out
