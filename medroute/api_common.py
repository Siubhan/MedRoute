from dataclasses import dataclass
from uuid import UUID, uuid4

from fastapi import Request
from fastapi.responses import JSONResponse

CODES = {
    "INVALID_REQUEST": (400,"Некорректный запрос"),
    "UNAUTHENTICATED": (401,"Требуется аутентификация"),
    "FORBIDDEN": (403,"Доступ запрещён"),
    "RESOURCE_NOT_FOUND": (404,"Ресурс не найден"),
    "AGREEMENT_NOT_ACTIVE": (409,"Соглашение не действует"),
    "SERVICE_NOT_ALLOWED": (409,"Услуга недоступна по соглашению"),
    "SLOT_NOT_EXPOSED": (409,"Слот не открыт для партнёра"),
    "SLOT_UNAVAILABLE": (409,"Свободных мест больше нет"),
    "SLOT_IN_PAST": (409,"Время начала уже прошло"),
    "PATIENT_NOT_RESOLVED": (422,"Пациент не сопоставлен"),
    "APPOINTMENT_ALREADY_BOOKED": (409,"У направления уже есть запись"),
    "INVALID_APPOINTMENT_STATE": (409,"Недопустимое состояние записи"),
    "IDEMPOTENCY_CONFLICT": (409,"Ключ уже использован для другой команды"),
    "EVENT_ID_CONFLICT": (409,"Идентификатор уже связан с другим событием"),
    "INVALID_REVISION": (409,"Недопустимая ревизия"),
    "TEMPORARILY_UNAVAILABLE": (503,"МИС временно недоступна"),
    "RATE_LIMITED": (429,"Слишком много запросов"),
}

class ApiError(Exception):
    def __init__(self, code: str):
        self.code=code
        self.status=CODES[code][0]

def problem(code: str, correlation_id: UUID):
    status,title=CODES[code]
    return {"type":"https://medroute.example/problems/"+code.lower().replace("_","-"),
            "title":title,"status":status,"code":code,"detail":title,
            "correlationId":str(correlation_id)}

def problem_response(code: str, correlation_id: UUID):
    p=problem(code,correlation_id)
    headers={"X-Correlation-ID":str(correlation_id),"Cache-Control":"no-store"}
    if p["status"]==401:
        headers["WWW-Authenticate"]="Bearer"
    if p["status"] in (429,503):
        headers["Retry-After"]="1"
    return JSONResponse(p,status_code=p["status"],media_type="application/problem+json",headers=headers)

def correlation(request: Request):
    return getattr(request.state,"correlation_id",None) or uuid4()

def response_json(payload, code=200, **headers):
    return JSONResponse(payload,status_code=code,headers={"Cache-Control":"no-store",**headers})
