"""Направления и долговечное состояние команд в МИС отправителя."""
from datetime import timedelta
from uuid import UUID,uuid4

from fastapi import HTTPException, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator
from typing import Literal
from sqlalchemy import select

from .audit import record as audit_record
from .auth import Actor, require_owner, utcnow
from .booking import canonical_hash
from .peer import call_peer, PeerUnavailable, retry_delay
from .wire import WireDateTime
from .models import (Organization,Patient,Practitioner,Service,ServiceMapping,Referral,
                    RemoteAppointment,RemoteConclusion,OutboundCommand)

class Snapshot(BaseModel):
    model_config=ConfigDict(extra="forbid")
    appointmentId:UUID
    referralId:UUID
    providerOrgCode:str=Field(min_length=1,max_length=100)
    referringOrgCode:str=Field(min_length=1,max_length=100)
    slotId:UUID
    serviceId:UUID
    startsAt:WireDateTime
    endsAt:WireDateTime
    status:Literal["BOOKED","COMPLETED","CANCELLED","NO_SHOW"]
    revision:int=Field(ge=1)
    latestConclusionVersion:int=Field(ge=0)
    cancelReason:str|None=Field(default=None,min_length=1,max_length=1000)
    @model_validator(mode="after")
    def consistent(self):
        if self.startsAt>=self.endsAt:
            raise ValueError("Invalid appointment period")
        if self.status!="CANCELLED" and "cancelReason" in self.model_fields_set:
            raise ValueError("Unexpected cancellation reason")
        if (self.status=="CANCELLED") != (self.cancelReason is not None):
            raise ValueError("Inconsistent cancellation")
        if self.status!="COMPLETED" and self.latestConclusionVersion!=0:
            raise ValueError("Conclusion before completed")
        return self

class ReferralInput(BaseModel):
    model_config=ConfigDict(extra="forbid")
    patientId:UUID
    serviceId:UUID
    reason:str=Field(min_length=1,max_length=4000)

class SelectSlotInput(BaseModel):
    model_config=ConfigDict(extra="forbid")
    targetOrgCode:str=Field(min_length=1,max_length=100)
    slotId:UUID
    serviceId:UUID
    agreementId:UUID

class PartnerSlot(BaseModel):
    model_config=ConfigDict(extra="forbid")
    slotId:UUID
    serviceId:UUID
    serviceCode:str=Field(min_length=1,max_length=100)
    practitionerRef:str=Field(min_length=1,max_length=128)
    startsAt:WireDateTime
    endsAt:WireDateTime
    freePlaces:int=Field(strict=True,ge=1)
    agreementIds:list[UUID]=Field(min_length=1)
    @model_validator(mode="after")
    def consistent(self):
        if self.startsAt>=self.endsAt or len(set(self.agreementIds))!=len(self.agreementIds):
            raise ValueError("Invalid partner slot")
        return self

class PartnerSlots(BaseModel):
    model_config=ConfigDict(extra="forbid")
    items:list[PartnerSlot]=Field(max_length=100)
    nextCursor:str|None=Field(default=None,min_length=1,max_length=512)

def get_referral(db,actor,referral_id,lock=False):
    stmt=select(Referral).where(Referral.id==referral_id)
    if lock:stmt=stmt.with_for_update()
    ref=db.scalar(stmt)
    if ref is None:
        raise HTTPException(404,"Направление не найдено")
    require_owner(actor,ref.sender_org_id,ref.author_id)
    return ref

def create_referral(db,actor,data):
    if actor.role!="DOCTOR" or actor.practitioner_id is None:
        raise HTTPException(403,"Недостаточно прав")
    patient=db.get(Patient,data.patientId)
    service=db.get(Service,data.serviceId)
    if not patient or patient.organization_id!=actor.org_id or not service or service.organization_id!=actor.org_id:
        raise HTTPException(404,"Пациент или услуга не найдены")
    if not service.active or not data.reason.strip():
        raise HTTPException(400,"Заполните сведения направления")
    ref=Referral(id=uuid4(),sender_org_id=actor.org_id,patient_id=patient.id,
        author_id=actor.practitioner_id,service_id=service.id,reason=data.reason.strip(),status="DRAFT",revision=1)
    db.add(ref);db.flush()
    audit_record(db,scope_org_id=actor.org_id,actor_org_id=actor.org_id,actor_ref=actor.login,
                 action="CREATE_REFERRAL",object_type="REFERRAL",object_id=ref.id)
    return ref

def pending_command(db,referral_id):
    return db.scalar(select(OutboundCommand).where(OutboundCommand.referral_id==referral_id,
                                                   OutboundCommand.status=="PENDING"))
def active_projection(db,referral_id):
    return db.scalar(select(RemoteAppointment).where(RemoteAppointment.referral_id==referral_id,
                                                     RemoteAppointment.status=="BOOKED"))
def partner_mapping(db,ref,code,lock=False):
    org=db.scalar(select(Organization).where(Organization.external_code==code,
                                            Organization.is_local.is_(False)))
    mapping=db.get(ServiceMapping,(ref.service_id,org.id),with_for_update={"read":True} if lock else None) if org else None
    if not mapping:
        raise HTTPException(404,"Услуга МИС партнёра не сопоставлена")
    return org,mapping

def check_previous_service(db,ref_id,target_id,service_id):
    # Повторный приём у той же МО по существующему входящему направлению
    # должен относиться к той же услуге получателя. История не переписывается.
    if service_id is not None and db.scalar(select(RemoteAppointment.id)
            .where(RemoteAppointment.referral_id==ref_id,RemoteAppointment.receiver_org_id==target_id,
                   RemoteAppointment.external_service_id!=service_id).limit(1)) is not None:
        raise HTTPException(409,"Услуга партнёра изменилась после предыдущей записи. "
                            "Обратитесь к администратору для сверки соответствия "
                            "или выберите другого партнёра.")

def referral_view(db,ref):
    rows=db.scalars(select(RemoteAppointment).where(RemoteAppointment.referral_id==ref.id)
                    .order_by(RemoteAppointment.starts_at.desc(),RemoteAppointment.id)).all()
    appointments=[]
    for a in rows:
        appointments.append({"appointmentId":str(a.external_appointment_id),"providerOrgCode":db.get(Organization,a.receiver_org_id).external_code,
            "startsAt":a.starts_at.isoformat(),"endsAt":a.ends_at.isoformat(),"status":a.status,
            "revision":a.last_revision,"latestConclusionVersion":a.latest_conclusion_version})
    pending=pending_command(db,ref.id)
    last=db.scalar(select(OutboundCommand).where(OutboundCommand.referral_id==ref.id)
                   .order_by(OutboundCommand.created_at.desc(),OutboundCommand.command_key.desc()).limit(1))
    return {"id":str(ref.id),"status":ref.status,"revision":ref.revision,
            "patient":db.get(Patient,ref.patient_id).display_name,"service":db.get(Service,ref.service_id).name,
            "serviceId":str(ref.service_id),
            "reason":ref.reason,"pending":pending is not None,"pendingAction":pending.intent if pending else None,
            "appointments":appointments,
            "lastError":(last.outcome or {}).get("problem",{}).get("code") if last and last.status=="REJECTED" else None}

def lookup_slots(app,actor,ref_id,target_code,start,end,limit,cursor=None):
    if start.tzinfo is None or end.tzinfo is None or start>=end:
        raise HTTPException(400,"Некорректный период")
    with app.state.sessions() as db:
        ref=get_referral(db,actor,ref_id)
        if ref.status not in {"DRAFT","AWAITING_BOOKING"} or pending_command(db,ref.id):
            raise HTTPException(409,"Нельзя начать новую запись")
        target,mapping=partner_mapping(db,ref,target_code)
        target_id=target.id;service_id=ref.service_id;code=mapping.external_code
        check_previous_service(db,ref.id,target_id,mapping.external_service_id)
        doctor_ref=db.get(Practitioner,ref.author_id).reference
    query={"serviceCode":code,"from":start.isoformat(),"to":end.isoformat(),"limit":limit}
    if cursor:query["cursor"]=cursor
    try:
        reply=call_peer(app,"GET",actor.org_code,target_code,"/slots",params=query,actor_ref=doctor_ref)
    except PeerUnavailable:
        raise HTTPException(503,"МИС партнёра недоступна. Повторите поиск позже.") from None
    if reply.status_code in (401,403):
        raise HTTPException(403,"Партнёр не разрешает поиск этой услуги. Выберите другую МО или обратитесь к администратору.")
    if reply.status_code==429:
        raise HTTPException(429,"Партнёр ограничил частоту запросов. Повторите поиск позже.")
    if reply.status_code!=200:
        raise HTTPException(503,"МИС партнёра временно недоступна. Повторите поиск позже.")
    try:
        payload=reply.json()
        page=PartnerSlots.model_validate(payload)
        ids={item.serviceId for item in page.items}
        if (len(page.items)>limit or len(ids)>1 or len({item.slotId for item in page.items})!=len(page.items)
            or any(item.serviceCode!=code or not start<=item.startsAt<end for item in page.items)
            or ("nextCursor" in payload and page.nextCursor is None)):
            raise ValueError
    except (ValueError,TypeError,KeyError):
        raise HTTPException(503,"МИС партнёра вернула некорректное расписание. Повторите поиск позже.") from None
    # Не сохранять результат старого поиска, если администратор изменил соответствие.
    with app.state.sessions.begin() as db:
        current_ref=get_referral(db,actor,ref_id,lock=True)
        if current_ref.status not in {"DRAFT","AWAITING_BOOKING"} or pending_command(db,ref_id):
            raise HTTPException(409,"Состояние направления изменилось. Обновите его.")
        cur=db.scalar(select(ServiceMapping).where(ServiceMapping.sender_service_id==service_id,
                      ServiceMapping.target_org_id==target_id).with_for_update())
        if cur is None or cur.external_code!=code:
            raise HTTPException(409,"Соответствие услуг изменилось. Повторите поиск расписания.")
        if ids:
            actual=ids.pop()
            if cur.external_service_id is not None and actual!=cur.external_service_id:
                raise HTTPException(409,"Требуется сверка справочника услуг")
            check_previous_service(db,ref_id,target_id,actual)
            cur.external_service_id=actual
    return payload

def prepare_booking(db,actor,ref_id,selection):
    ref=get_referral(db,actor,ref_id,lock=True)
    if ref.status not in {"DRAFT","AWAITING_BOOKING"} or pending_command(db,ref.id) or active_projection(db,ref.id):
        raise HTTPException(409,"Нельзя начать новую запись")
    target,mapping=partner_mapping(db,ref,selection.targetOrgCode,lock=True)
    check_previous_service(db,ref.id,target.id,selection.serviceId)
    if not mapping.external_service_id or mapping.external_service_id!=selection.serviceId:
        raise HTTPException(409,"Выберите слот для указанной услуги из расписания")
    patient=db.get(Patient,ref.patient_id)
    doctor=db.get(Practitioner,ref.author_id)
    payload={"referralId":str(ref.id),"patientRef":patient.reference,"referringPractitionerRef":doctor.reference,
             "reason":ref.reason,"serviceId":str(selection.serviceId),"slotId":str(selection.slotId),
             "agreementId":str(selection.agreementId)}
    key=uuid4()
    cmd=OutboundCommand(command_key=key,referral_id=ref.id,target_org_id=target.id,
                        command_type="BOOK",intent="BOOK",request_payload=payload,
                        payload_hash=canonical_hash("BOOK",target.external_code,payload),status="PENDING",
                        next_attempt_at=utcnow()+timedelta(seconds=5))
    db.add(cmd);ref.status="BOOKING_PENDING";ref.revision+=1;ref.updated_at=utcnow()
    audit_record(db,scope_org_id=actor.org_id,actor_org_id=actor.org_id,actor_ref=actor.login,
                 action="BOOK_REQUEST",object_type="COMMAND",object_id=key)
    db.flush()
    return key

class CancelReferralInput(BaseModel):
    model_config=ConfigDict(extra="forbid")
    intent:Literal["CANCEL_BOOKING","CANCEL_REFERRAL"]
    reason:str=Field(min_length=1,max_length=1000)

def prepare_cancel(db,actor,ref_id,data):
    ref=get_referral(db,actor,ref_id,lock=True)
    if pending_command(db,ref.id):
        raise HTTPException(409,"Сначала дождитесь исхода предыдущей команды")
    if not data.reason.strip():
        raise HTTPException(400,"Укажите причину")
    projection=active_projection(db,ref.id)
    if projection is None:
        if data.intent=="CANCEL_REFERRAL" and ref.status in {"DRAFT","AWAITING_BOOKING"}:
            ref.status="CANCELLED";ref.revision+=1;ref.updated_at=utcnow()
            audit_record(db,scope_org_id=actor.org_id,actor_org_id=actor.org_id,actor_ref=actor.login,
                action="CANCEL_REFERRAL",object_type="REFERRAL",object_id=ref.id)
            return None
        raise HTTPException(409,"Нет действующей записи для отмены")
    if ref.status!="SCHEDULED":
        raise HTTPException(409,"Неизвестный исход записи")
    key=uuid4()
    target=db.get(Organization,projection.receiver_org_id)
    body={"reason":data.reason.strip()}
    db.add(OutboundCommand(command_key=key,referral_id=ref.id,target_org_id=target.id,
             appointment_projection_id=projection.id,command_type="CANCEL",intent=data.intent,
             request_payload=body,payload_hash=canonical_hash("CANCEL",target.external_code,body,projection.external_appointment_id),
             status="PENDING",next_attempt_at=utcnow()+timedelta(seconds=5)))
    audit_record(db,scope_org_id=actor.org_id,actor_org_id=actor.org_id,actor_ref=actor.login,
                 action="CANCEL_REQUEST",object_type="COMMAND",object_id=key)
    db.flush()
    return key

def command_info(db,cmd):
    ref=db.get(Referral,cmd.referral_id)
    source=db.get(Organization,ref.sender_org_id).external_code
    target=db.get(Organization,cmd.target_org_id).external_code
    actor_ref=db.get(Practitioner,ref.author_id).reference
    return source,target,actor_ref,cmd.request_payload

def apply_book_outcome(db,key,result):
    cmd=db.get(OutboundCommand,key)
    ref=db.scalar(select(Referral).where(Referral.id==cmd.referral_id).with_for_update())
    cmd=db.scalar(select(OutboundCommand).where(OutboundCommand.command_key==key).with_for_update().execution_options(populate_existing=True))
    if cmd.status!="PENDING" or result.get("state")=="PROCESSING":
        return
    if result.get("commandKey")!=str(key):
        raise ValueError("Different command key")
    source,target,_,payload=command_info(db,cmd)
    if result.get("state")=="SUCCEEDED":
        snap=Snapshot.model_validate(result["appointment"])
        if (snap.referralId!=ref.id or snap.providerOrgCode!=target or snap.referringOrgCode!=source
            or snap.slotId!=UUID(payload["slotId"]) or snap.serviceId!=UUID(payload["serviceId"])
            or snap.status!="BOOKED" or snap.revision!=1):
            raise ValueError("Different booking snapshot")
        projection=db.scalar(select(RemoteAppointment).where(
            RemoteAppointment.receiver_org_id==cmd.target_org_id,
            RemoteAppointment.external_appointment_id==snap.appointmentId))
        if projection and projection.referral_id!=ref.id:
            raise ValueError("Conflicting appointment projection")
        if projection is None:
            projection=RemoteAppointment(referral_id=ref.id,receiver_org_id=cmd.target_org_id,
                external_appointment_id=snap.appointmentId,external_slot_id=snap.slotId,
                external_service_id=snap.serviceId,starts_at=snap.startsAt,ends_at=snap.endsAt,
                status=snap.status,last_revision=snap.revision,latest_conclusion_version=0)
            db.add(projection)
            ref.status="SCHEDULED"
        elif projection.last_revision<=snap.revision and ref.status=="BOOKING_PENDING":
            ref.status="SCHEDULED"
        # Более новая ревизия никогда не откатывается исходным ответом.
        cmd.status="SUCCEEDED"
    elif result.get("state")=="REJECTED":
        error=result.get("problem")
        if not isinstance(error,dict) or error.get("code") not in DEFINITIVE_CODES:
            raise ValueError("Unconfirmed rejection")
        ref.status="AWAITING_BOOKING";cmd.status="REJECTED"
    else:
        raise ValueError("Unknown command state")
    cmd.outcome=result;cmd.updated_at=utcnow();ref.revision+=1;ref.updated_at=utcnow()
    audit_record(db,scope_org_id=ref.sender_org_id,actor_org_id=ref.sender_org_id,
                 actor_ref=db.get(Practitioner,ref.author_id).reference,action="BOOK_RESULT",
                 object_type="COMMAND",object_id=key,outcome=cmd.status)

def apply_cancel_outcome(db,key,result):
    cmd=db.get(OutboundCommand,key)
    ref=db.scalar(select(Referral).where(Referral.id==cmd.referral_id).with_for_update())
    cmd=db.scalar(select(OutboundCommand).where(OutboundCommand.command_key==key)
                  .with_for_update().execution_options(populate_existing=True))
    if cmd.status!="PENDING" or result.get("state")=="PROCESSING":return
    if result.get("commandKey")!=str(key):raise ValueError("Different command key")
    source,target,_,payload=command_info(db,cmd)
    projection=db.get(RemoteAppointment,cmd.appointment_projection_id)
    if result.get("state")=="SUCCEEDED":
        snap=Snapshot.model_validate(result["appointment"])
        if (snap.appointmentId!=projection.external_appointment_id or snap.referralId!=ref.id
            or snap.providerOrgCode!=target or snap.referringOrgCode!=source
            or snap.slotId!=projection.external_slot_id or snap.serviceId!=projection.external_service_id
            or snap.startsAt!=projection.starts_at or snap.endsAt!=projection.ends_at
            or snap.status!="CANCELLED" or snap.revision<2):
            raise ValueError("Different cancellation result")
        if snap.revision>=projection.last_revision:
            projection.status=snap.status;projection.last_revision=snap.revision
            projection.cancel_reason=snap.cancelReason
        elif projection.status!="CANCELLED":
            raise ValueError("Newer non-cancelled appointment")
        ref.status="CANCELLED" if cmd.intent=="CANCEL_REFERRAL" else "AWAITING_BOOKING"
        cmd.status="SUCCEEDED"
    elif result.get("state")=="REJECTED":
        error=result.get("problem")
        if not isinstance(error,dict) or error.get("code") not in DEFINITIVE_CODES:
            raise ValueError("Unconfirmed rejection")
        # Если независимое событие уже сообщило об отмене, оно не является
        # подтверждением именно нашей команды и не меняет intent на CANCEL_REFERRAL.
        if projection.status in {"CANCELLED","NO_SHOW"}:
            ref.status="AWAITING_BOOKING"
        cmd.status="REJECTED"
    else:raise ValueError("Unknown command state")
    cmd.outcome=result;cmd.updated_at=utcnow();ref.revision+=1;ref.updated_at=utcnow()
    audit_record(db,scope_org_id=ref.sender_org_id,actor_org_id=ref.sender_org_id,
          actor_ref=db.get(Practitioner,ref.author_id).reference,action="CANCEL_RESULT",
          object_type="COMMAND",object_id=key,outcome=cmd.status)

DEFINITIVE_CODES={"AGREEMENT_NOT_ACTIVE","SERVICE_NOT_ALLOWED","SLOT_NOT_EXPOSED",
                  "SLOT_UNAVAILABLE","SLOT_IN_PAST","PATIENT_NOT_RESOLVED",
                  "APPOINTMENT_ALREADY_BOOKED","INVALID_REQUEST","INVALID_APPOINTMENT_STATE"}

def parse_result(reply,key,expected_action,*,is_query=False):
    try:
        payload=reply.json()
        if not isinstance(payload,dict):return None
        state=payload.get("state")
        if payload.get("commandKey")==str(key):
            if is_query and reply.status_code==200 and state in {"SUCCEEDED","PROCESSING","REJECTED"}:
                return payload
            if not is_query and reply.status_code==202 and state=="PROCESSING":
                return payload
            if not is_query and reply.status_code==(201 if expected_action=="BOOK" else 200) and state=="SUCCEEDED":
                return payload
        if not is_query and reply.status_code in (400,409,422) and payload.get("status")==reply.status_code and payload.get("code") in DEFINITIVE_CODES:
            return {"commandKey":str(key),"state":"REJECTED","problem":payload}
    except (ValueError,TypeError):
        pass
    return None

def send_or_reconcile(app,key,*,first=False):
    with app.state.sessions() as db:
        cmd=db.get(OutboundCommand,key)
        if cmd is None or cmd.status!="PENDING":return
        source,target,actor,payload=command_info(db,cmd)
        kind=cmd.command_type
        path="/appointments"
        if kind=="CANCEL":
            projection=db.get(RemoteAppointment,cmd.appointment_projection_id)
            path+=f"/{projection.external_appointment_id}/cancel"
        elif kind!="BOOK":raise ValueError("Unsupported command type")
    result=None
    delay=5
    try:
        if first:
            reply=call_peer(app,"POST",source,target,path,body=payload,key=key,actor_ref=actor)
            result=parse_result(reply,key,kind)
        else:
            reply=call_peer(app,"GET",source,target,f"/commands/{key}")
            if reply.status_code==404:
                # Только тот же ключ и исходное тело.
                reply=call_peer(app,"POST",source,target,path,body=payload,key=key,actor_ref=actor)
                result=parse_result(reply,key,kind)
            else:
                result=parse_result(reply,key,kind,is_query=True)
        delay=retry_delay(reply,5)
        if result is not None and result.get("state")!="PROCESSING":
            with app.state.sessions.begin() as db:
                (apply_book_outcome if kind=="BOOK" else apply_cancel_outcome)(db,key,result)
            return
    except (PeerUnavailable,ValueError,KeyError,TypeError):
        pass
    with app.state.sessions.begin() as db:
        cmd=db.scalar(select(OutboundCommand).where(OutboundCommand.command_key==key).with_for_update().execution_options(populate_existing=True))
        if cmd and cmd.status=="PENDING":
            cmd.next_attempt_at=utcnow()+timedelta(seconds=delay)
            cmd.updated_at=utcnow()
