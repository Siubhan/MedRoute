from datetime import datetime
from uuid import UUID
from typing import Literal
from fastapi import APIRouter,Depends,HTTPException,Query,Request
from sqlalchemy import select
from .auth import Actor,roles
from .models import Patient,Service,Organization,ServiceMapping,Referral,Appointment,ScheduleSlot,RemoteAppointment,RemoteConclusion
from .sender import (ReferralInput,SelectSlotInput,create_referral,get_referral,referral_view,
                     lookup_slots,prepare_booking,pending_command,send_or_reconcile,CancelReferralInput,prepare_cancel)

from .lifecycle import (OutcomeInput,ConclusionInput,local_appointment_view,set_outcome,write_conclusion,get_local_appointment)

router=APIRouter(prefix="/local")

@router.get("/catalog")
def catalog(request:Request,actor:Actor=Depends(roles("DOCTOR"))):
    with request.app.state.sessions() as db:
        patients=db.scalars(select(Patient).where(Patient.organization_id==actor.org_id).order_by(Patient.display_name))
        services=db.scalars(select(Service).where(Service.organization_id==actor.org_id,Service.active.is_(True)).order_by(Service.name))
        mappings=db.execute(select(ServiceMapping.sender_service_id,Organization.external_code)
                .select_from(ServiceMapping).join(Service,Service.id==ServiceMapping.sender_service_id)
                .join(Organization,Organization.id==ServiceMapping.target_org_id)
                .where(Service.organization_id==actor.org_id,Service.active.is_(True),Organization.is_local.is_(False))).all()
        return {"mappings":[{"serviceId":str(service_id),"targetOrgCode":code} for service_id,code in mappings],
                "patients":[{"id":str(p.id),"name":p.display_name} for p in patients],
                "services":[{"id":str(s.id),"name":s.name} for s in services],
                "partners":[{"code":o.external_code,"name":o.name}
                    for o in db.scalars(select(Organization).where(Organization.is_local.is_(False)).order_by(Organization.external_code))]}

@router.post("/referrals",status_code=201)
def new_referral(data:ReferralInput,request:Request,actor:Actor=Depends(roles("DOCTOR"))):
    with request.app.state.sessions.begin() as db:
        ref=create_referral(db,actor,data)
        return referral_view(db,ref)

@router.get("/referrals")
def referrals(request:Request,actor:Actor=Depends(roles("DOCTOR")),
              scope:Literal["all","active","to_book","history"]="all",
              offset:int=Query(default=0,ge=0),limit:int=Query(default=100,ge=1,le=100)):
    with request.app.state.sessions() as db:
        stmt=select(Referral).where(Referral.sender_org_id==actor.org_id,
                                    Referral.author_id==actor.practitioner_id)
        if scope=="active":
            stmt=stmt.where(Referral.status.not_in(["CLOSED","CANCELLED"]))
        elif scope=="to_book":
            stmt=stmt.where(Referral.status.in_(["DRAFT","AWAITING_BOOKING"]))
        elif scope=="history":
            stmt=stmt.where(Referral.status.in_(["CLOSED","CANCELLED"]))
        refs=db.scalars(stmt.order_by(Referral.created_at.desc(),Referral.id.desc())
                       .offset(offset).limit(limit+1)).all()
        return {"items":[referral_view(db,r) for r in refs[:limit]],
                "nextOffset":offset+limit if len(refs)>limit else None}

@router.get("/outgoing-appointments")
def outgoing_appointments(request:Request,actor:Actor=Depends(roles("DOCTOR")),
                          scope:Literal["all","active","history"]="all",
                          offset:int=Query(default=0,ge=0),limit:int=Query(default=50,ge=1,le=100)):
    with request.app.state.sessions() as db:
        stmt=(select(RemoteAppointment,Referral,Patient.display_name,Service.name,Organization.name)
              .select_from(RemoteAppointment)
              .join(Referral,Referral.id==RemoteAppointment.referral_id)
              .join(Patient,Patient.id==Referral.patient_id)
              .join(Service,Service.id==Referral.service_id)
              .join(Organization,Organization.id==RemoteAppointment.receiver_org_id)
              .where(Referral.sender_org_id==actor.org_id,Referral.author_id==actor.practitioner_id))
        if scope=="active":
            stmt=stmt.where(RemoteAppointment.status=="BOOKED")
        elif scope=="history":
            stmt=stmt.where(RemoteAppointment.status!="BOOKED")
        rows=db.execute(stmt.order_by(RemoteAppointment.starts_at.desc(),RemoteAppointment.id.desc())
                        .offset(offset).limit(limit+1)).all()
        return {"items":[{"appointmentId":str(a.external_appointment_id),"referralId":str(r.id),
                          "referralStatus":r.status,"status":a.status,"patient":patient,
                          "service":service,"provider":provider,"startsAt":a.starts_at.isoformat(),
                          "endsAt":a.ends_at.isoformat()}
                         for a,r,patient,service,provider in rows[:limit]],
                "nextOffset":offset+limit if len(rows)>limit else None}

@router.get("/referrals/{ref_id}")
def referral(ref_id:UUID,request:Request,actor:Actor=Depends(roles("DOCTOR"))):
    with request.app.state.sessions() as db:
        return referral_view(db,get_referral(db,actor,ref_id))

@router.get("/referrals/{ref_id}/slots")
def referral_slots(ref_id:UUID,request:Request,targetOrgCode:str,
                   from_:datetime=Query(alias="from"),to:datetime=Query(),
                   limit:int=Query(default=50,ge=1,le=100),cursor:str|None=Query(default=None,max_length=512),
                   actor:Actor=Depends(roles("DOCTOR"))):
    return lookup_slots(request.app,actor,ref_id,targetOrgCode,from_,to,limit,cursor)

@router.post("/referrals/{ref_id}/book")
def book_referral(ref_id:UUID,data:SelectSlotInput,request:Request,actor:Actor=Depends(roles("DOCTOR"))):
    with request.app.state.sessions.begin() as db:
        key=prepare_booking(db,actor,ref_id,data)
    send_or_reconcile(request.app,key,first=True)
    with request.app.state.sessions() as db:
        return referral_view(db,get_referral(db,actor,ref_id))

@router.post("/referrals/{ref_id}/reconcile")
def reconcile_referral(ref_id:UUID,request:Request,actor:Actor=Depends(roles("DOCTOR"))):
    with request.app.state.sessions() as db:
        ref=get_referral(db,actor,ref_id)
        command=pending_command(db,ref.id)
        key=command.command_key if command else None
    if key:send_or_reconcile(request.app,key)
    with request.app.state.sessions() as db:
        return referral_view(db,get_referral(db,actor,ref_id))

@router.post("/referrals/{ref_id}/cancel")
def cancel_referral(ref_id:UUID,data:CancelReferralInput,request:Request,actor:Actor=Depends(roles("DOCTOR"))):
    with request.app.state.sessions.begin() as db:
        key=prepare_cancel(db,actor,ref_id,data)
    if key:send_or_reconcile(request.app,key,first=True)
    with request.app.state.sessions() as db:
        return referral_view(db,get_referral(db,actor,ref_id))

@router.get("/appointments")
def local_appointments(request:Request,actor:Actor=Depends(roles("RECEIVER","SCHEDULER"))):
    with request.app.state.sessions() as db:
        stmt=(select(Appointment,ScheduleSlot).join(ScheduleSlot,ScheduleSlot.id==Appointment.slot_id)
              .where(Appointment.provider_org_id==actor.org_id))
        if actor.role=="RECEIVER":
            stmt=stmt.where(ScheduleSlot.practitioner_id==actor.practitioner_id)
        return {"items":[local_appointment_view(db,a,s,actor) for a,s in
                         db.execute(stmt.order_by(ScheduleSlot.starts_at.desc()).limit(100))]}

@router.get("/appointments/{appointment_id}")
def local_appointment(appointment_id:UUID,request:Request,actor:Actor=Depends(roles("RECEIVER","SCHEDULER"))):
    with request.app.state.sessions() as db:
        appt,slot=get_local_appointment(db,actor,appointment_id)
        return local_appointment_view(db,appt,slot,actor)

@router.post("/appointments/{appointment_id}/outcome")
def outcome(appointment_id:UUID,data:OutcomeInput,request:Request,actor:Actor=Depends(roles("RECEIVER"))):
    with request.app.state.sessions.begin() as db:
        appt,slot=set_outcome(db,actor,appointment_id,data)
        return local_appointment_view(db,appt,slot,actor)

@router.post("/appointments/{appointment_id}/conclusions",status_code=201)
def create_conclusion(appointment_id:UUID,data:ConclusionInput,request:Request,actor:Actor=Depends(roles("RECEIVER"))):
    with request.app.state.sessions.begin() as db:
        appt,slot=write_conclusion(db,actor,appointment_id,data)
        return local_appointment_view(db,appt,slot,actor)

@router.get("/referrals/{ref_id}/conclusions")
def received_conclusions(ref_id:UUID,request:Request,actor:Actor=Depends(roles("DOCTOR"))):
    with request.app.state.sessions() as db:
        ref=get_referral(db,actor,ref_id)
        rows=db.execute(select(RemoteAppointment,RemoteConclusion)
                .join(RemoteConclusion,RemoteConclusion.remote_appointment_id==RemoteAppointment.id)
                .where(RemoteAppointment.referral_id==ref.id)
                .order_by(RemoteAppointment.starts_at,RemoteConclusion.version)).all()
        return {"items":[{"appointmentId":str(a.external_appointment_id),"version":c.version,
            "authorRef":c.author_ref,"createdAt":c.created_at.isoformat(),"text":c.document_text,
            **({"changeReason":c.change_reason} if c.change_reason else {})} for a,c in rows]}
