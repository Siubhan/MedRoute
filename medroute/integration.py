from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Header, Query, Request
from sqlalchemy.exc import OperationalError

from .api_common import ApiError, correlation, response_json, problem_response
from .auth import authorize_integration, utcnow
from .booking import (BookingInput, appointment_snapshot, claim_command, command_state,
                      execute_command, list_slots, scoped_appointment, valid_agreement_expr)
from .models import CommandInbox, OutboxEvent, Service, AgreementService, PartnerAgreement
from .lifecycle import CancellationInput, conclusion_document
from .events import UpdateEvent, ingest_event, process_event
from .wire import parse_datetime
from sqlalchemy import select, exists

router=APIRouter(prefix="/v1/organizations/{orgCode}")

def context(db,request,org):
    return authorize_integration(db,request.headers.get("authorization"),org)

@router.get("/services")
def partner_services(orgCode:str,request:Request,
                     serviceCode:str|None=Query(default=None,min_length=1,max_length=100),
                     offset:int=Query(default=0,ge=0),limit:int=Query(default=50,ge=1,le=100),
                     actor:str=Header(alias="X-Actor-Ref",min_length=1,max_length=128)):
    with request.app.state.sessions() as db:
        ctx=context(db,request,orgCode)
        allowed=exists(select(AgreementService.service_id)
            .join(PartnerAgreement,PartnerAgreement.id==AgreementService.agreement_id)
            .where(AgreementService.service_id==Service.id,
                   PartnerAgreement.sender_org_id==ctx.source_org_id,
                   PartnerAgreement.receiver_org_id==ctx.target_org_id,
                   valid_agreement_expr(utcnow())))
        stmt=select(Service).where(Service.organization_id==ctx.target_org_id,Service.active.is_(True),allowed)
        if serviceCode is not None:
            stmt=stmt.where(Service.code==serviceCode)
        rows=db.scalars(stmt.order_by(Service.code,Service.id).offset(offset).limit(limit+1)).all()
        return response_json({"items":[{"serviceId":str(s.id),"code":s.code,"name":s.name} for s in rows[:limit]],
                              "nextOffset":offset+limit if len(rows)>limit else None})

@router.get("/slots")
def slots(orgCode:str, request:Request, serviceCode:str=Query(min_length=1,max_length=100),
          from_:str=Query(alias="from",max_length=60),to:str=Query(max_length=60),
          limit:int=Query(default=50,ge=1,le=100),cursor:str|None=Query(default=None,max_length=512),
          actor:str=Header(alias="X-Actor-Ref",min_length=1,max_length=128)):
    with request.app.state.sessions() as db:
        ctx=context(db,request,orgCode)
        try:start,end=parse_datetime(from_),parse_datetime(to)
        except ValueError:raise ApiError("INVALID_REQUEST") from None
        return response_json(list_slots(db,ctx,serviceCode,start,end,limit,cursor))

def command_result(request, orgCode, result,kind="BOOK"):
    if result["state"]=="PROCESSING":
        return response_json(result,202,**{"Retry-After":"1"})
    if result["state"]=="REJECTED":
        return problem_response(result["problem"]["code"],correlation(request))
    if kind=="CANCEL":return response_json(result)
    return response_json(result,201,Location=f"/v1/organizations/{orgCode}/appointments/{result['appointment']['appointmentId']}")

@router.post("/appointments")
def book(orgCode:str, request:Request, data:BookingInput,
         actor:str=Header(alias="X-Actor-Ref",min_length=1,max_length=128),
         key:UUID=Header(alias="Idempotency-Key")):
    with request.app.state.sessions.begin() as db:
        ctx=context(db,request,orgCode)
        command=claim_command(db,ctx,key,"BOOK",data.model_dump(mode="json"),actor,correlation(request))
        if command.status!="PROCESSING":
            return command_result(request,orgCode,command.outcome)
    try:
        with request.app.state.sessions.begin() as db:
            ctx=context(db,request,orgCode)
            result=execute_command(db,ctx,key)
    except OperationalError as error:
        if getattr(error.orig,"sqlstate",None)!="55P03":
            raise
        result={"commandKey":str(key),"state":"PROCESSING"}
    return command_result(request,orgCode,result)

@router.get("/commands/{commandKey}")
def command(orgCode:str,commandKey:UUID,request:Request):
    with request.app.state.sessions() as db:
        ctx=context(db,request,orgCode)
        row=db.get(CommandInbox,(ctx.source_org_id,commandKey))
        if row is None or row.receiver_org_id!=ctx.target_org_id:
            raise ApiError("RESOURCE_NOT_FOUND")
        return response_json(command_state(row))

@router.get("/appointments/{appointmentId}")
def appointment(orgCode:str,appointmentId:UUID,request:Request):
    with request.app.state.sessions() as db:
        ctx=context(db,request,orgCode)
        appt=scoped_appointment(db,ctx,appointmentId)
        return response_json(appointment_snapshot(db,appt))

@router.post("/appointments/{appointmentId}/cancel")
def cancel(orgCode:str,appointmentId:UUID,request:Request,data:CancellationInput,
           actor:str=Header(alias="X-Actor-Ref",min_length=1,max_length=128),
           key:UUID=Header(alias="Idempotency-Key")):
    with request.app.state.sessions.begin() as db:
        ctx=context(db,request,orgCode)
        # Скрытые/чужие UUID не создают новую бизнес-команду.
        scoped_appointment(db,ctx,appointmentId)
        command=claim_command(db,ctx,key,"CANCEL",data.model_dump(mode="json"),actor,
                              correlation(request),appointmentId)
        if command.status!="PROCESSING":
            return command_result(request,orgCode,command.outcome,"CANCEL")
    try:
        with request.app.state.sessions.begin() as db:
            ctx=context(db,request,orgCode)
            result=execute_command(db,ctx,key)
    except OperationalError as error:
        if getattr(error.orig,"sqlstate",None)!="55P03":
            raise
        result={"commandKey":str(key),"state":"PROCESSING"}
    return command_result(request,orgCode,result,"CANCEL")

@router.get("/appointments/{appointmentId}/conclusions/{version}")
def conclusion(orgCode:str,appointmentId:UUID,version:int,request:Request):
    if version<1:raise ApiError("INVALID_REQUEST")
    with request.app.state.sessions() as db:
        ctx=context(db,request,orgCode)
        return response_json(conclusion_document(db,ctx,appointmentId,version))

@router.get("/appointments/{appointmentId}/events")
def events_history(orgCode:str,appointmentId:UUID,request:Request,
                   afterRevision:int=Query(ge=0),limit:int=Query(default=50,ge=1,le=100)):
    with request.app.state.sessions() as db:
        ctx=context(db,request,orgCode)
        appt=scoped_appointment(db,ctx,appointmentId)
        if afterRevision>appt.revision:raise ApiError("INVALID_REVISION")
        rows=db.scalars(select(OutboxEvent).where(OutboxEvent.appointment_id==appt.id,
                  OutboxEvent.appointment_revision>afterRevision,OutboxEvent.appointment_revision<=appt.revision)
                  .order_by(OutboxEvent.appointment_revision).limit(limit+1)).all()
        result={"items":[row.payload for row in rows[:limit]],"currentRevision":appt.revision}
        if len(rows)>limit:result["nextAfterRevision"]=rows[limit-1].appointment_revision
        return response_json(result)

@router.post("/events")
def receive_event(orgCode:str,request:Request,event:UpdateEvent):
    with request.app.state.sessions.begin() as db:
        ctx=context(db,request,orgCode)
        state=ingest_event(db,ctx,event)
    if state=="PENDING":
        state=process_event(request.app,ctx.source_org_id,event.eventId)
    return response_json({"eventId":str(event.eventId),"state":state},202 if state=="PENDING" else 200)
