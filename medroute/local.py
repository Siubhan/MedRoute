from datetime import datetime
from uuid import UUID
from fastapi import APIRouter,Depends,HTTPException,Query,Request
from sqlalchemy import select
from .auth import Actor,roles
from .models import Patient,Service,Organization,ServiceMapping,Referral
from .sender import (ReferralInput,SelectSlotInput,create_referral,get_referral,referral_view,
                     lookup_slots,prepare_booking,pending_command,send_or_reconcile)

router=APIRouter(prefix="/local")

@router.get("/catalog")
def catalog(request:Request,actor:Actor=Depends(roles("DOCTOR"))):
    with request.app.state.sessions() as db:
        patients=db.scalars(select(Patient).where(Patient.organization_id==actor.org_id).order_by(Patient.display_name))
        services=db.scalars(select(Service).where(Service.organization_id==actor.org_id,Service.active.is_(True)).order_by(Service.name))
        return {"patients":[{"id":str(p.id),"name":p.display_name} for p in patients],
                "services":[{"id":str(s.id),"name":s.name} for s in services],
                "partners":[{"code":o.external_code,"name":o.name}
                    for o in db.scalars(select(Organization).where(Organization.is_local.is_(False)).order_by(Organization.external_code))]}

@router.post("/referrals",status_code=201)
def new_referral(data:ReferralInput,request:Request,actor:Actor=Depends(roles("DOCTOR"))):
    with request.app.state.sessions.begin() as db:
        ref=create_referral(db,actor,data)
        return referral_view(db,ref)

@router.get("/referrals")
def referrals(request:Request,actor:Actor=Depends(roles("DOCTOR"))):
    with request.app.state.sessions() as db:
        refs=db.scalars(select(Referral).where(Referral.sender_org_id==actor.org_id,
               Referral.author_id==actor.practitioner_id).order_by(Referral.created_at.desc()).limit(100))
        return {"items":[referral_view(db,r) for r in refs]}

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
