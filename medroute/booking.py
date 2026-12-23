"""Бронирование на стороне владельца расписания; общая ёмкость для всех записей."""
from datetime import datetime
import base64
import hashlib
import json
import re
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, exists, func, or_, select, tuple_
from sqlalchemy.dialects.postgresql import insert

from .api_common import ApiError, problem
from .audit import record as audit_record
from .auth import IntegrationContext, utcnow
from .models import (AgreementService, Appointment, CommandInbox, ConclusionVersion,
    InboundReferral, Organization, OutboxEvent, PartnerAgreement, Patient, PatientMapping,
    Practitioner, ScheduleSlot, Service, SlotPartner)

class BookingInput(BaseModel):
    model_config=ConfigDict(extra="forbid")
    referralId: UUID
    patientRef: str=Field(min_length=1,max_length=128)
    referringPractitionerRef: str=Field(min_length=1,max_length=128)
    reason: str=Field(min_length=1,max_length=4000)
    serviceId: UUID
    slotId: UUID
    agreementId: UUID

def canonical_hash(kind, target, payload, resource=None):
    value={"type":kind,"targetOrgCode":target,"resource":str(resource) if resource else None,"body":payload}
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()).hexdigest()

def safe_actor(value):
    if re.fullmatch(r"[a-zA-Z0-9_.:@-]{1,128}",value):
        return value
    return "sha256:"+hashlib.sha256(value.encode()).hexdigest()

def valid_agreement_expr(now):
    return and_(PartnerAgreement.status=="ACTIVE",PartnerAgreement.valid_from<=now,
                or_(PartnerAgreement.valid_until.is_(None),PartnerAgreement.valid_until>now))

def active_count(db,slot_id):
    return db.scalar(select(func.count()).select_from(Appointment)
                     .where(Appointment.slot_id==slot_id,Appointment.status=="BOOKED"))

def visible(db,slot,source):
    if slot.partner_access=="ALL_AGREED":
        return True
    if slot.partner_access=="ALLOWLIST":
        return db.get(SlotPartner,(slot.id,source)) is not None
    return False

def decode_cursor(cursor):
    if not cursor:
        return None
    if len(cursor)>512:
        raise ApiError("INVALID_REQUEST")
    try:
        raw=base64.b64decode(cursor.encode(),altchars=b"-_",validate=True)
        ts,id=json.loads(raw)
        dt=datetime.fromisoformat(ts)
        if dt.tzinfo is None or dt.utcoffset() is None:
            raise ValueError
        return dt,UUID(id)
    except (ValueError,TypeError,UnicodeError):
        raise ApiError("INVALID_REQUEST") from None

def encode_cursor(slot):
    return base64.urlsafe_b64encode(json.dumps([slot.starts_at.isoformat(),str(slot.id)]).encode()).decode()

def list_slots(db,ctx,service_code,start,end,limit,cursor=None):
    if start.tzinfo is None or end.tzinfo is None or start>=end:
        raise ApiError("INVALID_REQUEST")
    now=utcnow()
    service=db.scalar(select(Service).where(Service.organization_id==ctx.target_org_id,
                     Service.code==service_code,Service.active.is_(True)))
    if service is None:
        raise ApiError("FORBIDDEN")
    agreement_ids=list(db.scalars(select(PartnerAgreement.id)
        .join(AgreementService,AgreementService.agreement_id==PartnerAgreement.id)
        .where(PartnerAgreement.sender_org_id==ctx.source_org_id,
               PartnerAgreement.receiver_org_id==ctx.target_org_id,
               valid_agreement_expr(now),AgreementService.service_id==service.id)
        .order_by(PartnerAgreement.id)))
    if not agreement_ids:
        raise ApiError("FORBIDDEN")
    count=(select(func.count(Appointment.id)).where(Appointment.slot_id==ScheduleSlot.id,
                Appointment.status=="BOOKED").correlate(ScheduleSlot).scalar_subquery())
    availability=ScheduleSlot.capacity-count
    allowed=or_(ScheduleSlot.partner_access=="ALL_AGREED",
                and_(ScheduleSlot.partner_access=="ALLOWLIST",
                     exists(select(SlotPartner.slot_id).where(SlotPartner.slot_id==ScheduleSlot.id,
                        SlotPartner.organization_id==ctx.source_org_id))))
    stmt=(select(ScheduleSlot,Practitioner.reference,availability.label("free_places"))
          .join(Practitioner,Practitioner.id==ScheduleSlot.practitioner_id)
          .where(ScheduleSlot.organization_id==ctx.target_org_id,ScheduleSlot.service_id==service.id,
                 ScheduleSlot.status=="OPEN",Practitioner.active.is_(True),
                 ScheduleSlot.starts_at>=start,ScheduleSlot.starts_at<end,ScheduleSlot.starts_at>now,
                 allowed,availability>0))
    after=decode_cursor(cursor)
    if after:
        if not (start<=after[0]<end):
            raise ApiError("INVALID_REQUEST")
        stmt=stmt.where(tuple_(ScheduleSlot.starts_at,ScheduleSlot.id)>after)
    rows=db.execute(stmt.order_by(ScheduleSlot.starts_at,ScheduleSlot.id).limit(limit+1)).all()
    result={"items":[{"slotId":str(s.id),"serviceId":str(s.service_id),"serviceCode":service.code,
         "practitionerRef":ref,"startsAt":s.starts_at.isoformat(),"endsAt":s.ends_at.isoformat(),
         "freePlaces":places,"agreementIds":[str(x) for x in agreement_ids]} for s,ref,places in rows[:limit]]}
    if len(rows)>limit:
        result["nextCursor"]=encode_cursor(rows[limit-1][0])
    return result

def lock_slot(db,slot_id,organization_id,source_org_id=None,service_id=None):
    slot=db.scalar(select(ScheduleSlot).where(ScheduleSlot.id==slot_id,
        ScheduleSlot.organization_id==organization_id).with_for_update())
    if slot is None:
        raise ApiError("SLOT_NOT_EXPOSED")
    if service_id is not None and slot.service_id!=service_id:
        raise ApiError("SERVICE_NOT_ALLOWED")
    if source_org_id is not None and not visible(db,slot,source_org_id):
        raise ApiError("SLOT_NOT_EXPOSED")
    if slot.starts_at<=utcnow():
        raise ApiError("SLOT_IN_PAST")
    if slot.status!="OPEN":
        raise ApiError("SLOT_UNAVAILABLE")
    practitioner=db.get(Practitioner,slot.practitioner_id)
    service=db.get(Service,slot.service_id)
    if not practitioner.active or not service.active:
        raise ApiError("SLOT_UNAVAILABLE")
    return slot

def check_capacity(db,slot):
    if active_count(db,slot.id)>=slot.capacity:
        raise ApiError("SLOT_UNAVAILABLE")

def appointment_snapshot(db,appt):
    r=db.get(InboundReferral,appt.inbound_referral_id)
    if r is None:
        raise ValueError("Internal appointment has no external snapshot")
    slot=db.get(ScheduleSlot,appt.slot_id)
    latest=db.scalar(select(func.coalesce(func.max(ConclusionVersion.version),0))
                     .where(ConclusionVersion.appointment_id==appt.id))
    body={"appointmentId":str(appt.id),"referralId":str(r.external_referral_id),
          "providerOrgCode":db.get(Organization,appt.provider_org_id).external_code,
          "referringOrgCode":db.get(Organization,r.sender_org_id).external_code,
          "slotId":str(slot.id),"serviceId":str(slot.service_id),
          "startsAt":slot.starts_at.isoformat(),"endsAt":slot.ends_at.isoformat(),
          "status":appt.status,"revision":appt.revision,"latestConclusionVersion":latest}
    if appt.status=="CANCELLED":
        body["cancelReason"]=appt.cancel_reason
    return body

def add_outbox(db,appt,kind,conclusion_version=None):
    if appt.inbound_referral_id is None:
        return
    r=db.get(InboundReferral,appt.inbound_referral_id)
    event_id=uuid4()
    body={"eventId":str(event_id),"type":kind,"occurredAt":utcnow().isoformat(),
          "appointment":appointment_snapshot(db,appt)}
    if conclusion_version is not None:
        body["conclusionVersion"]=conclusion_version
    db.add(OutboxEvent(id=event_id,appointment_id=appt.id,target_org_id=r.sender_org_id,
                       appointment_revision=appt.revision,event_type=kind,payload=body,
                       delivery_status="PENDING"))

def book_partner(db,ctx,data):
    # SHARE конфликтует с отзывом договора; строка слота сериализует занятость.
    agreement=db.scalar(select(PartnerAgreement).where(PartnerAgreement.id==data.agreementId,
                          PartnerAgreement.sender_org_id==ctx.source_org_id,
                          PartnerAgreement.receiver_org_id==ctx.target_org_id).with_for_update(read=True))
    if agreement is None or agreement.status!="ACTIVE" or agreement.valid_from>utcnow() or (
            agreement.valid_until is not None and agreement.valid_until<=utcnow()):
        raise ApiError("AGREEMENT_NOT_ACTIVE")
    service=db.get(Service,data.serviceId)
    if service is None or service.organization_id!=ctx.target_org_id or not service.active or (
           db.get(AgreementService,(agreement.id,data.serviceId)) is None):
        raise ApiError("SERVICE_NOT_ALLOWED")
    slot=lock_slot(db,data.slotId,ctx.target_org_id,ctx.source_org_id,data.serviceId)
    mapping=db.get(PatientMapping,(ctx.source_org_id,ctx.target_org_id,data.patientRef))
    if mapping is None:
        raise ApiError("PATIENT_NOT_RESOLVED")
    # Все запросы для одного направления фиксируют единственную входящую запись,
    # в том числе если выбирают разные слоты.
    identity={"sender_org_id":ctx.source_org_id,"receiver_org_id":ctx.target_org_id,
              "external_referral_id":data.referralId}
    db.execute(insert(InboundReferral).values(id=uuid4(),**identity,patient_id=mapping.patient_id,
        sender_patient_ref=data.patientRef,sender_doctor_ref=data.referringPractitionerRef)
        .on_conflict_do_nothing(index_elements=["sender_org_id","receiver_org_id","external_referral_id"]))
    referral=db.scalar(select(InboundReferral).filter_by(**identity).with_for_update())
    if referral.patient_id!=mapping.patient_id or referral.sender_patient_ref!=data.patientRef:
        raise ApiError("PATIENT_NOT_RESOLVED")
    if referral.sender_doctor_ref!=data.referringPractitionerRef:
        raise ApiError("INVALID_REQUEST")
    previous=db.scalar(select(Appointment.referral_snapshot).where(Appointment.inbound_referral_id==referral.id).limit(1))
    if previous and previous.get("serviceId")!=str(data.serviceId):
        raise ApiError("SERVICE_NOT_ALLOWED")
    if db.scalar(select(Appointment.id).where(Appointment.inbound_referral_id==referral.id,
                                            Appointment.status.in_(("BOOKED","COMPLETED"))).limit(1)) is not None:
        raise ApiError("APPOINTMENT_ALREADY_BOOKED")
    # Дата могла измениться за время ожидания блокировок.
    if agreement.valid_until is not None and agreement.valid_until<=utcnow():
        raise ApiError("AGREEMENT_NOT_ACTIVE")
    if slot.starts_at<=utcnow():
        raise ApiError("SLOT_IN_PAST")
    check_capacity(db,slot)
    appointment=Appointment(id=uuid4(),provider_org_id=ctx.target_org_id,patient_id=mapping.patient_id,
                            slot_id=slot.id,inbound_referral_id=referral.id,agreement_id=agreement.id,
                            referral_snapshot=data.model_dump(mode="json"),status="BOOKED",revision=1)
    db.add(appointment);db.flush()
    add_outbox(db,appointment,"APPOINTMENT_BOOKED")
    return appointment

def book_internal(db,org_id,slot_id,patient_id):
    """Внутренняя запись использует ту же блокировку, но без договора/outbox."""
    slot=lock_slot(db,slot_id,org_id)
    patient=db.get(Patient,patient_id)
    if patient is None or patient.organization_id!=org_id:
        raise ApiError("PATIENT_NOT_RESOLVED")
    check_capacity(db,slot)
    appointment=Appointment(id=uuid4(),provider_org_id=org_id,slot_id=slot.id,
                            patient_id=patient_id,status="BOOKED",revision=1)
    db.add(appointment);db.flush()
    return appointment

def scoped_appointment(db,ctx,appointment_id):
    appt=db.scalar(select(Appointment).join(InboundReferral,InboundReferral.id==Appointment.inbound_referral_id)
         .where(Appointment.id==appointment_id,Appointment.provider_org_id==ctx.target_org_id,
                InboundReferral.sender_org_id==ctx.source_org_id))
    if appt is None:
        raise ApiError("RESOURCE_NOT_FOUND")
    return appt

def claim_command(db,ctx,key,kind,payload,actor_ref,correlation_id,resource=None):
    payload_hash=canonical_hash(kind,ctx.target_org_code,payload,resource)
    stored={"body":payload,"resource":str(resource) if resource else None,
            "actor_ref":safe_actor(actor_ref),"correlation_id":str(correlation_id)}
    db.execute(insert(CommandInbox).values(sender_org_id=ctx.source_org_id,receiver_org_id=ctx.target_org_id,
        command_key=key,command_type=kind,request_payload=stored,payload_hash=payload_hash,status="PROCESSING")
        .on_conflict_do_nothing(index_elements=["sender_org_id","command_key"]))
    command=db.get(CommandInbox,(ctx.source_org_id,key))
    if command.receiver_org_id!=ctx.target_org_id or command.payload_hash!=payload_hash:
        raise ApiError("IDEMPOTENCY_CONFLICT")
    return command

def command_state(command):
    if command.status=="PROCESSING":
        return {"commandKey":str(command.command_key),"state":"PROCESSING"}
    return command.outcome

def execute_command(db,ctx,key):
    command=db.scalar(select(CommandInbox).where(CommandInbox.sender_org_id==ctx.source_org_id,
            CommandInbox.receiver_org_id==ctx.target_org_id,CommandInbox.command_key==key).with_for_update(nowait=True))
    if command is None:
        raise ApiError("RESOURCE_NOT_FOUND")
    if command.status!="PROCESSING":
        return command.outcome
    req=command.request_payload
    kind=command.command_type
    actor=req["actor_ref"]; cid=UUID(req["correlation_id"])
    # Savepoint откатывает частично созданный объект при определённом отказе.
    try:
        with db.begin_nested():
            if kind=="BOOK":
                appt=book_partner(db,ctx,BookingInput.model_validate(req["body"]))
            elif kind=="CANCEL":
                from .lifecycle import cancel_partner, CancellationInput
                appt=cancel_partner(db,ctx,UUID(req["resource"]),CancellationInput.model_validate(req["body"]))
            else:
                raise ApiError("INVALID_REQUEST")
            outcome={"commandKey":str(key),"state":"SUCCEEDED","appointment":appointment_snapshot(db,appt)}
            command.status="SUCCEEDED";command.outcome=outcome;command.appointment_id=appt.id
            command.updated_at=utcnow()
            audit_record(db,scope_org_id=ctx.target_org_id,actor_org_id=ctx.source_org_id,actor_ref=actor,
                action=kind,object_type="APPOINTMENT",object_id=appt.id,outcome="SUCCEEDED",correlation_id=cid)
            db.flush()
    except ApiError as error:
        outcome={"commandKey":str(key),"state":"REJECTED","problem":problem(error.code,cid)}
        command.status="REJECTED";command.outcome=outcome;command.updated_at=utcnow()
        audit_record(db,scope_org_id=ctx.target_org_id,actor_org_id=ctx.source_org_id,actor_ref=actor,
                action=kind,object_type="COMMAND",object_id=key,outcome=error.code,correlation_id=cid)
    return outcome
