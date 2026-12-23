"""Упорядоченная доставка событий и восстановление проекций."""
import hashlib
import json
from datetime import timedelta
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from .api_common import ApiError
from .audit import record as audit_record
from .auth import IntegrationContext,utcnow
from .models import (Appointment,EventInbox,Organization,OutboxEvent,OutboundCommand,
                     Referral,RemoteAppointment,RemoteConclusion)
from .peer import call_peer,PeerUnavailable,retry_delay
from .wire import WireDateTime
from .sender import Snapshot,pending_command,active_projection

EventKind=Literal["APPOINTMENT_BOOKED","APPOINTMENT_CANCELLED","APPOINTMENT_COMPLETED",
                  "APPOINTMENT_NO_SHOW","CONCLUSION_AVAILABLE","CONCLUSION_REVISED"]

class UpdateEvent(BaseModel):
    model_config=ConfigDict(extra="forbid")
    eventId:UUID
    type:EventKind
    occurredAt:WireDateTime
    appointment:Snapshot
    conclusionVersion:int|None=Field(default=None,ge=1)

    @model_validator(mode="after")
    def consistent(self):
        snap=self.appointment
        if self.type.startswith("CONCLUSION_"):
            if snap.status!="COMPLETED" or self.conclusionVersion is None or (
                self.conclusionVersion!=snap.latestConclusionVersion):
                raise ValueError("Invalid conclusion version")
            if (self.type=="CONCLUSION_AVAILABLE" and self.conclusionVersion!=1) or (
                self.type=="CONCLUSION_REVISED" and self.conclusionVersion<2):
                raise ValueError("Invalid conclusion type")
        else:
            if "conclusionVersion" in self.model_fields_set or snap.status!=self.type.removeprefix("APPOINTMENT_"):
                raise ValueError("Invalid event status")
            if self.type=="APPOINTMENT_BOOKED" and snap.revision!=1:
                raise ValueError("Invalid booked revision")
            if snap.latestConclusionVersion!=0:
                raise ValueError("Conclusion version is not part of status event")
        return self

class ConclusionDocument(BaseModel):
    model_config=ConfigDict(extra="forbid")
    appointmentId:UUID
    version:int=Field(ge=1)
    authorRef:str=Field(min_length=1,max_length=128)
    createdAt:WireDateTime
    text:str=Field(min_length=1,max_length=40000)
    changeReason:str|None=Field(default=None,min_length=1,max_length=1000)
    @model_validator(mode="after")
    def reason_for_revision(self):
        if "changeReason" in self.model_fields_set and self.changeReason is None:
            raise ValueError("Unexpected null change reason")
        if self.version>=2 and not (self.changeReason and self.changeReason.strip()):
            raise ValueError("A revised conclusion must include its reason")
        return self

def event_hash(payload):
    return hashlib.sha256(json.dumps(payload,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()).hexdigest()

def projection_for(db,source_id,appointment_id):
    return db.scalar(select(RemoteAppointment).where(RemoteAppointment.receiver_org_id==source_id,
                                                      RemoteAppointment.external_appointment_id==appointment_id))

def verify_snapshot(proj,snap):
    if (proj.referral_id!=snap.referralId or proj.external_slot_id!=snap.slotId
        or proj.external_service_id!=snap.serviceId or proj.starts_at!=snap.startsAt
        or proj.ends_at!=snap.endsAt):
        raise ApiError("EVENT_ID_CONFLICT")

def ingest_event(db,ctx,event):
    snap=event.appointment
    if (snap.providerOrgCode!=ctx.source_org_code or snap.referringOrgCode!=ctx.target_org_code):
        raise ApiError("FORBIDDEN")
    ref=db.scalar(select(Referral).where(Referral.id==snap.referralId,
                   Referral.sender_org_id==ctx.target_org_id).with_for_update())
    if not ref:raise ApiError("RESOURCE_NOT_FOUND")
    proj=projection_for(db,ctx.source_org_id,snap.appointmentId)
    if proj is not None:
        verify_snapshot(proj,snap)
    else:
        cmd=pending_command(db,ref.id)
        if (cmd is None or cmd.command_type!="BOOK" or cmd.target_org_id!=ctx.source_org_id
                or str(snap.slotId)!=cmd.request_payload["slotId"]
                or str(snap.serviceId)!=cmd.request_payload["serviceId"]):
            raise ApiError("RESOURCE_NOT_FOUND")
    payload=event.model_dump(mode="json",exclude_none=True)
    phash=event_hash(payload)
    db.execute(insert(EventInbox).values(source_org_id=ctx.source_org_id,event_id=event.eventId,
              referral_id=ref.id,external_appointment_id=snap.appointmentId,
              appointment_revision=snap.revision,event_type=event.type,payload=payload,
              payload_hash=phash,status="PENDING")
               .on_conflict_do_nothing(index_elements=["source_org_id","event_id"]))
    row=db.get(EventInbox,(ctx.source_org_id,event.eventId))
    if row.payload_hash!=phash or row.referral_id!=ref.id:
        raise ApiError("EVENT_ID_CONFLICT")
    return "DUPLICATE" if row.status=="APPLIED" else "STALE" if row.status=="IGNORED" else "PENDING"

def equal_projection(proj,snap):
    return proj.status==snap.status and proj.latest_conclusion_version==snap.latestConclusionVersion and proj.cancel_reason==snap.cancelReason

def apply_event(db,source_id,event_id,document=None):
    row=db.get(EventInbox,(source_id,event_id))
    if row is None:return "PENDING"
    ref=db.scalar(select(Referral).where(Referral.id==row.referral_id).with_for_update())
    row=db.scalar(select(EventInbox).where(EventInbox.source_org_id==source_id,
                  EventInbox.event_id==event_id).with_for_update().execution_options(populate_existing=True))
    if row.status!="PENDING":
        return "DUPLICATE" if row.status=="APPLIED" else "STALE"
    e=UpdateEvent.model_validate(row.payload)
    snap=e.appointment
    proj=projection_for(db,source_id,snap.appointmentId)
    if proj is None:return "PENDING"
    verify_snapshot(proj,snap)
    if snap.revision<=proj.last_revision:
        if snap.revision==proj.last_revision and not equal_projection(proj,snap):
            raise ApiError("EVENT_ID_CONFLICT")
        # Старая версия заключения допустима только если она уже сохранена.
        if e.conclusionVersion is not None and not db.get(RemoteConclusion,(proj.id,e.conclusionVersion)):
            raise ApiError("INVALID_REVISION")
        row.status="IGNORED"
        return "STALE"
    if snap.revision!=proj.last_revision+1:return "PENDING"
    if e.type.startswith("CONCLUSION_"):
        if proj.status!="COMPLETED" or snap.latestConclusionVersion!=proj.latest_conclusion_version+1:
            raise ApiError("INVALID_REVISION")
        if document is None:return "PENDING"
        if document.appointmentId!=snap.appointmentId or document.version!=e.conclusionVersion:
            raise ApiError("EVENT_ID_CONFLICT")
        old=db.get(RemoteConclusion,(proj.id,document.version))
        if old is not None:
            if (old.document_text!=document.text or old.author_ref!=document.authorRef or
                old.created_at!=document.createdAt or old.change_reason!=document.changeReason):
                raise ApiError("EVENT_ID_CONFLICT")
        else:
            db.add(RemoteConclusion(remote_appointment_id=proj.id,version=document.version,
                                    document_text=document.text,author_ref=document.authorRef,
                                    created_at=document.createdAt,change_reason=document.changeReason))
    elif proj.status!="BOOKED" or snap.status not in {"COMPLETED","CANCELLED","NO_SHOW"}:
        raise ApiError("INVALID_REVISION")
    proj.status=snap.status;proj.last_revision=snap.revision
    proj.latest_conclusion_version=snap.latestConclusionVersion;proj.cancel_reason=snap.cancelReason
    db.flush()
    other=active_projection(db,ref.id)
    if other is None or other.id==proj.id:
        pending=pending_command(db,ref.id)
        if snap.status=="CANCELLED":
            # Событие подтверждает отмену записи, не intent отмены направления.
            if not (pending and pending.command_type=="CANCEL" and pending.appointment_projection_id==proj.id):
                ref.status="AWAITING_BOOKING"
        elif snap.status=="NO_SHOW":ref.status="AWAITING_BOOKING"
        elif snap.status=="COMPLETED":ref.status="CLOSED" if snap.latestConclusionVersion>0 else "CONSULTED"
    ref.revision+=1;ref.updated_at=utcnow()
    row.status="APPLIED"
    audit_record(db,scope_org_id=ref.sender_org_id,actor_org_id=source_id,actor_ref="MIS:"+snap.providerOrgCode,
                 action=e.type,object_type="EVENT",object_id=e.eventId,outcome="APPLIED")
    return "APPLIED"

def process_event(app,source_id,event_id):
    document=None
    with app.state.sessions() as db:
        row=db.get(EventInbox,(source_id,event_id))
        if row is None:return "PENDING"
        if row.status!="PENDING":return "DUPLICATE" if row.status=="APPLIED" else "STALE"
        event=UpdateEvent.model_validate(row.payload)
        proj=projection_for(db,source_id,event.appointment.appointmentId)
        if proj is None:return "PENDING"
        version=event.conclusionVersion if event.appointment.revision==proj.last_revision+1 else None
    if version is not None:
        try:
            r=call_peer(app,"GET",event.appointment.referringOrgCode,event.appointment.providerOrgCode,
                        f"/appointments/{event.appointment.appointmentId}/conclusions/{version}")
            if r.status_code!=200:return "PENDING"
            document=ConclusionDocument.model_validate(r.json())
        except (PeerUnavailable,ValueError,TypeError):
            return "PENDING"
    with app.state.sessions.begin() as db:
        return apply_event(db,source_id,event_id,document)

def recover_gap(app,source_id,event_id):
    """Получить пропущенные ревизии без удержания транзакции на сетевом вызове."""
    with app.state.sessions() as db:
        row=db.get(EventInbox,(source_id,event_id))
        if row is None or row.status!="PENDING":return
        event=UpdateEvent.model_validate(row.payload)
        proj=projection_for(db,source_id,event.appointment.appointmentId)
        if proj is None or event.appointment.revision<=proj.last_revision+1:return
        after=proj.last_revision
        ref=db.get(Referral,row.referral_id)
        ctx=IntegrationContext(source_id,event.appointment.providerOrgCode,ref.sender_org_id,
                               event.appointment.referringOrgCode)
    # Одна итерация обрабатывает ограниченную страницу; следующий tick продолжит.
    try:
        r=call_peer(app,"GET",ctx.target_org_code,ctx.source_org_code,
                    f"/appointments/{event.appointment.appointmentId}/events",
                    params={"afterRevision":after,"limit":25})
        if r.status_code!=200:return
        page=r.json()
        if not isinstance(page,dict) or not isinstance(page.get("items"),list) or len(page["items"])>25:return
        expected=after+1
        for item in page["items"]:
            e=UpdateEvent.model_validate(item)
            if e.appointment.appointmentId!=event.appointment.appointmentId or e.appointment.revision!=expected:
                return
            with app.state.sessions.begin() as db:
                ingest_event(db,ctx,e)
            state=process_event(app,source_id,e.eventId)
            if state=="PENDING":return
            expected+=1
    except (PeerUnavailable,ValueError,TypeError,KeyError,ApiError):
        return

def deliver_outbox(app,event_id):
    with app.state.sessions.begin() as db:
        row=db.scalar(select(OutboxEvent).where(OutboxEvent.id==event_id,
                        OutboxEvent.delivery_status=="PENDING",OutboxEvent.next_attempt_at<=utcnow())
                      .with_for_update(skip_locked=True))
        if row is None:return
        appt=db.get(Appointment,row.appointment_id)
        source=db.get(Organization,appt.provider_org_id).external_code
        target=db.get(Organization,row.target_org_id).external_code
        payload=row.payload
        row.attempts+=1;row.next_attempt_at=utcnow()+timedelta(seconds=min(60,2**min(row.attempts,6)))
    try:
        reply=call_peer(app,"POST",source,target,"/events",body=payload)
        if reply.status_code!=200:
            delay=retry_delay(reply,0)
            if delay:
                with app.state.sessions.begin() as db:
                    row=db.scalar(select(OutboxEvent).where(OutboxEvent.id==event_id).with_for_update())
                    if row.delivery_status=="PENDING":
                        row.next_attempt_at=max(row.next_attempt_at,utcnow()+timedelta(seconds=delay))
            return
        ack=reply.json()
        if (not isinstance(ack,dict) or ack.get("eventId")!=str(event_id)
               or ack.get("state") not in {"APPLIED","DUPLICATE","STALE"}):return
    except (PeerUnavailable,ValueError,TypeError):
        return
    with app.state.sessions.begin() as db:
        row=db.scalar(select(OutboxEvent).where(OutboxEvent.id==event_id).with_for_update())
        if row.delivery_status=="PENDING":
            row.delivery_status="ACKED";row.acknowledged_at=utcnow()
