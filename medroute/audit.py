"""Журнал бизнес-действий: только идентификаторы, код действия и результат."""
from uuid import uuid4
from .models import AuditEvent

def record(db, *, scope_org_id, actor_org_id, actor_ref, action, object_type,
           object_id=None, outcome="OK", correlation_id=None):
    # Не передавать сюда тело запроса, документ или секрет; object_id — ID сущности.
    db.add(AuditEvent(scope_org_id=scope_org_id, actor_org_id=actor_org_id,
                     actor_ref=actor_ref, action=action, object_type=object_type,
                     object_id=str(object_id) if object_id is not None else None,
                     outcome=outcome, correlation_id=correlation_id or uuid4()))
