from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Header, Query, Request
from sqlalchemy.exc import OperationalError

from .api_common import ApiError, correlation, response_json, problem_response
from .auth import authorize_integration
from .booking import (BookingInput, appointment_snapshot, claim_command, command_state,
                      execute_book_command, list_slots, scoped_appointment)
from .models import CommandInbox

router=APIRouter(prefix="/v1/organizations/{orgCode}")

def context(db,request,org):
    return authorize_integration(db,request.headers.get("authorization"),org)

@router.get("/slots")
def slots(orgCode:str, request:Request, serviceCode:str=Query(min_length=1,max_length=100),
          from_:datetime=Query(alias="from"),to:datetime=Query(),
          limit:int=Query(default=50,ge=1,le=100),cursor:str|None=Query(default=None,max_length=512),
          actor:str=Header(alias="X-Actor-Ref",min_length=1,max_length=128)):
    with request.app.state.sessions() as db:
        ctx=context(db,request,orgCode)
        return response_json(list_slots(db,ctx,serviceCode,from_,to,limit,cursor))

def book_result(request, orgCode, result):
    if result["state"]=="PROCESSING":
        return response_json(result,202,**{"Retry-After":"1"})
    if result["state"]=="REJECTED":
        return problem_response(result["problem"]["code"],correlation(request))
    return response_json(result,201,Location=f"/v1/organizations/{orgCode}/appointments/{result['appointment']['appointmentId']}")

@router.post("/appointments")
def book(orgCode:str, request:Request, data:BookingInput,
         actor:str=Header(alias="X-Actor-Ref",min_length=1,max_length=128),
         key:UUID=Header(alias="Idempotency-Key")):
    with request.app.state.sessions.begin() as db:
        ctx=context(db,request,orgCode)
        command=claim_command(db,ctx,key,"BOOK",data.model_dump(mode="json"),actor,correlation(request))
        if command.status!="PROCESSING":
            return book_result(request,orgCode,command.outcome)
    try:
        with request.app.state.sessions.begin() as db:
            ctx=context(db,request,orgCode)
            result=execute_book_command(db,ctx,key)
    except OperationalError as error:
        if getattr(error.orig,"sqlstate",None)!="55P03":
            raise
        result={"commandKey":str(key),"state":"PROCESSING"}
    return book_result(request,orgCode,result)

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
