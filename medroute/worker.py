"""Возобновляемые фоновые циклы; состояние полностью хранится в PostgreSQL."""
import logging
from datetime import timedelta
from threading import Event,Thread
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from .api_common import ApiError
from .auth import IntegrationContext,utcnow
from .booking import execute_command
from .events import deliver_outbox,process_event,recover_gap
from .models import CommandInbox,EventInbox,Organization,OutboxEvent,OutboundCommand
from .sender import send_or_reconcile

logger=logging.getLogger(__name__)
BATCH=4

def resume_inbound(app,source_id,key):
    with app.state.sessions.begin() as db:
        row=db.get(CommandInbox,(source_id,key))
        if row is None or row.status!="PROCESSING":return
        source=db.get(Organization,row.sender_org_id);target=db.get(Organization,row.receiver_org_id)
        if source.is_local or not target.is_local:return
        # Команда уже принята и сохранена. При повторном исполнении бизнес-права перепроверяются.
        ctx=IntegrationContext(source.id,source.external_code,target.id,target.external_code)
        execute_command(db,ctx,key)

def tick(app,stop=None):
    if stop is not None and stop.is_set():return
    now=utcnow()
    with app.state.sessions.begin() as db:
        inbound=db.execute(select(CommandInbox.sender_org_id,CommandInbox.command_key).where(
            CommandInbox.status=="PROCESSING",CommandInbox.updated_at<now-timedelta(seconds=2))
            .order_by(CommandInbox.updated_at).limit(BATCH)).all()
        outbound=list(db.scalars(select(OutboundCommand.command_key).where(
            OutboundCommand.status=="PENDING",OutboundCommand.next_attempt_at<=now)
            .order_by(OutboundCommand.next_attempt_at).limit(BATCH)))
        inbox=[]
        for row in db.scalars(select(EventInbox).where(EventInbox.status=="PENDING",
                               EventInbox.next_attempt_at<=now).order_by(EventInbox.next_attempt_at)
                              .limit(BATCH).with_for_update(skip_locked=True)):
            inbox.append((row.source_org_id,row.event_id))
            row.next_attempt_at=now+timedelta(seconds=5)
        outbox=list(db.scalars(select(OutboxEvent.id).where(OutboxEvent.delivery_status=="PENDING",
            OutboxEvent.next_attempt_at<=now).order_by(OutboxEvent.next_attempt_at).limit(BATCH)))
    def pending_event(source,id):
        if process_event(app,source,id)=="PENDING":
            recover_gap(app,source,id)
    jobs=[(resume_inbound,(app,source,key)) for source,key in inbound]
    jobs += [(send_or_reconcile,(app,key)) for key in outbound]
    jobs += [(pending_event,(source,id)) for source,id in inbox]
    jobs += [(deliver_outbox,(app,id)) for id in outbox]
    for action,args in jobs:
        if stop is not None and stop.is_set():break
        try:action(*args)
        except (ApiError,SQLAlchemyError,ValueError,TypeError):
            # В журнал попадает только тип технического сбоя, не входной payload.
            logger.debug("Integration work postponed")

def start_worker(app):
    stop=Event()
    def loop():
        while not stop.is_set():
            try:tick(app,stop)
            except Exception:
                # Не раскрывать содержимое команд из исключения. Следующий tick возобновляет работу.
                logger.warning("Integration tick interrupted")
            stop.wait(1)
    thread=Thread(target=loop,name="medroute-sync",daemon=True)
    thread.start()
    return stop,thread
