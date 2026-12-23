"""Локальная сессия и отдельный технический контекст МИС."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256, scrypt
import hmac
import secrets
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select,delete
from sqlalchemy.orm import Session

from .audit import record as audit_record
from .models import IntegrationCredential, LocalSession, LocalUser, Organization, Practitioner

SESSION_HOURS = 8

def digest(value: str) -> str:
    return sha256(value.encode("utf-8")).hexdigest()

def password_hash(password: str, salt: bytes | None = None) -> str:
    salt = salt if salt is not None else secrets.token_bytes(16)
    result = scrypt(password.encode(), salt=salt, n=32768, r=8, p=3, dklen=32, maxmem=128*1024*1024)
    return f"scrypt$32768$8$3${salt.hex()}${result.hex()}"

def verify_password(password: str, encoded: str) -> bool:
    try:
        mode,n,r,p,salt,_ = encoded.split("$")
        if (mode,n,r,p) != ("scrypt","32768","8","3"):
            return False
        return hmac.compare_digest(password_hash(password, bytes.fromhex(salt)), encoded)
    except (ValueError, TypeError):
        return False

def utcnow():
    return datetime.now(timezone.utc)

def session_dependency(request: Request):
    with request.app.state.sessions() as session:
        yield session

def cookie_name(request: Request, kind: str) -> str:
    return f"medroute_{kind}_{request.app.state.settings.mis.lower()}"

def verify_origin(request: Request):
    origin = request.headers.get("origin")
    if origin and origin != f"{request.url.scheme}://{request.url.netloc}":
        raise HTTPException(403, "Недопустимый источник запроса")

@dataclass(frozen=True)
class Actor:
    id: UUID
    org_id: UUID
    org_code: str
    role: str
    practitioner_id: UUID | None
    login: str

def get_actor(request: Request, db: Session = Depends(session_dependency)) -> Actor:
    raw = request.cookies.get(cookie_name(request, "session"))
    if not raw or len(raw) > 256:
        raise HTTPException(401, "Войдите в МИС")
    record = db.execute(select(LocalSession, LocalUser, Organization)
        .join(LocalUser, LocalUser.id == LocalSession.user_id)
        .join(Organization, Organization.id == LocalUser.org_id)
        .where(LocalSession.token_hash == digest(raw),
               LocalSession.expires_at > utcnow(), LocalUser.active.is_(True),
               Organization.is_local.is_(True))).one_or_none()
    if record is None:
        raise HTTPException(401, "Войдите в МИС")
    session,user,org = record
    if user.practitioner_id is not None:
        practitioner = db.get(Practitioner, user.practitioner_id)
        if not practitioner or not practitioner.active:
            raise HTTPException(401, "Войдите в МИС")
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        verify_origin(request)
        csrf = request.headers.get("x-csrf-token", "")
        if not csrf or len(csrf) > 256 or not hmac.compare_digest(digest(csrf), session.csrf_hash):
            raise HTTPException(403, "Проверка CSRF не пройдена")
    return Actor(user.id, user.org_id, org.external_code, user.role, user.practitioner_id, user.login)

def roles(*allowed: str):
    def require_role(actor: Actor = Depends(get_actor)) -> Actor:
        if actor.role not in allowed:
            raise HTTPException(403, "Недостаточно прав")
        return actor
    return require_role

def require_owner(actor: Actor, org_id: UUID, practitioner_id: UUID | None = None):
    if actor.org_id != org_id or (practitioner_id is not None and
                                  actor.practitioner_id != practitioner_id):
        # Идентификатор чужого объекта не подтверждает его наличие.
        raise HTTPException(404, "Объект не найден")

@dataclass(frozen=True)
class IntegrationContext:
    source_org_id: UUID
    source_org_code: str
    target_org_id: UUID
    target_org_code: str

class IntegrationAccessError(Exception):
    def __init__(self, status: int, code: str):
        self.status = status
        self.code = code

def authorize_integration(db: Session, authorization: str | None, target_code: str) -> IntegrationContext:
    if not authorization or len(authorization) > 512:
        raise IntegrationAccessError(401, "UNAUTHENTICATED")
    scheme, sep, token = authorization.partition(" ")
    if not sep or scheme.lower() != "bearer" or not token or " " in token:
        raise IntegrationAccessError(401, "UNAUTHENTICATED")
    matches = db.scalars(select(IntegrationCredential)
                         .where(IntegrationCredential.token_hash == digest(token),
                                IntegrationCredential.active.is_(True))).all()
    if not matches:
        raise IntegrationAccessError(401, "UNAUTHENTICATED")
    target = db.scalar(select(Organization).where(Organization.external_code == target_code,
                                                  Organization.is_local.is_(True)))
    if not target:
        raise IntegrationAccessError(403, "FORBIDDEN")
    credential = next((x for x in matches if x.target_org_id == target.id), None)
    if not credential:
        raise IntegrationAccessError(403, "FORBIDDEN")
    source = db.get(Organization, credential.source_org_id)
    if source is None or source.is_local:
        raise IntegrationAccessError(403, "FORBIDDEN")
    return IntegrationContext(source.id, source.external_code, target.id, target.external_code)

class LoginInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    login: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=128)

router = APIRouter(prefix="/local")

@router.post("/login")
def login(data: LoginInput, request: Request, response: Response,
          db: Session = Depends(session_dependency)):
    verify_origin(request)
    row = db.execute(select(LocalUser, Organization)
                     .join(Organization, Organization.id == LocalUser.org_id)
                     .where(LocalUser.login == data.login, LocalUser.active.is_(True),
                            Organization.is_local.is_(True))).one_or_none()
    if not row:
        # Не раскрывать наличие логина сравнением быстрого/медленного ответа.
        password_hash(data.password, bytes(16))
        raise HTTPException(401, "Неверный логин или пароль")
    user, org = row
    if not verify_password(data.password, user.password_hash):
        raise HTTPException(401, "Неверный логин или пароль")
    if user.practitioner_id is not None:
        practitioner = db.get(Practitioner, user.practitioner_id)
        if not practitioner or not practitioner.active:
            raise HTTPException(401, "Неверный логин или пароль")
    db.execute(delete(LocalSession).where(LocalSession.expires_at<=utcnow()))
    previous = request.cookies.get(cookie_name(request, "session"))
    if previous and len(previous) <= 256:
        previous_row = db.get(LocalSession, digest(previous))
        if previous_row:
            db.delete(previous_row)
    raw, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    db.add(LocalSession(token_hash=digest(raw), csrf_hash=digest(csrf),
                        user_id=user.id, expires_at=utcnow()+timedelta(hours=SESSION_HOURS)))
    audit_record(db, scope_org_id=org.id, actor_org_id=org.id, actor_ref=user.login,
                 action="LOGIN", object_type="LOCAL_USER", object_id=user.id)
    db.commit()
    secure = request.url.scheme == "https"
    response.set_cookie(cookie_name(request,"session"), raw, max_age=SESSION_HOURS*3600,
                        httponly=True, samesite="strict", secure=secure)
    response.set_cookie(cookie_name(request,"csrf"), csrf, max_age=SESSION_HOURS*3600,
                        httponly=False, samesite="strict", secure=secure)
    response.headers["Cache-Control"] = "no-store"
    return {"login": user.login, "role": user.role, "orgCode": org.external_code}

@router.get("/me")
def me(response: Response, actor: Actor = Depends(get_actor)):
    response.headers["Cache-Control"] = "no-store"
    return {"login": actor.login,"role": actor.role, "orgCode": actor.org_code}

@router.post("/logout")
def logout(request: Request, response: Response, actor: Actor = Depends(get_actor),
           db: Session = Depends(session_dependency)):
    row = db.get(LocalSession, digest(request.cookies[cookie_name(request,"session")]))
    if row:
        db.delete(row)
        audit_record(db, scope_org_id=actor.org_id, actor_org_id=actor.org_id, actor_ref=actor.login,
                     action="LOGOUT", object_type="LOCAL_USER", object_id=actor.id)
        db.commit()
    response.delete_cookie(cookie_name(request,"session"))
    response.delete_cookie(cookie_name(request,"csrf"))
    response.headers["Cache-Control"] = "no-store"
    return {"ok": True}
