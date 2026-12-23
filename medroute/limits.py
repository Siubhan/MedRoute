"""Ограничение тела и скорости запросов на локальном одно-процессном стенде."""
from collections import deque
from hashlib import sha256
from threading import Lock
from time import monotonic
from uuid import UUID,uuid4
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from .api_common import problem_response

MAX_BODY=512*1024

class RateLimiter:
    def __init__(self,max_keys=2048,clock=monotonic):
        self.buckets={}
        self.max_keys=max_keys
        self.clock=clock
        self.lock=Lock()

    def allow(self,key,limit,window=60):
        with self.lock:
            now=self.clock()
            if key not in self.buckets and len(self.buckets)>=self.max_keys:
                expired=[k for k,q in self.buckets.items() if not q or q[-1]<=now-window]
                for k in expired:self.buckets.pop(k,None)
                if len(self.buckets)>=self.max_keys:return False
            q=self.buckets.setdefault(key,deque())
            while q and q[0]<=now-window:q.popleft()
            if len(q)>=limit:return False
            q.append(now)
            return True

class RequestLimits:
    def __init__(self,app):
        self.app=app
        self.limiter=RateLimiter()

    async def __call__(self,scope,receive,send):
        if scope["type"]!="http":
            return await self.app(scope,receive,send)
        path=scope.get("path","")
        api=path.startswith("/v1/")
        headers=Headers(scope=scope)
        try:cid=UUID(headers["x-correlation-id"]) if "x-correlation-id" in headers else uuid4()
        except ValueError:cid=uuid4()
        async def reject(code):
            response=problem_response(code,cid) if api else JSONResponse(
                {"detail":"Слишком много запросов" if code=="RATE_LIMITED" else "Некорректный запрос"},
                status_code=429 if code=="RATE_LIMITED" else 400,headers={"Cache-Control":"no-store"})
            if code=="RATE_LIMITED":response.headers["Retry-After"]="60"
            response.headers["X-Content-Type-Options"]="nosniff"
            await response(scope,receive,send)
        client=scope.get("client") or ("unknown",0)
        ip=client[0]
        if path=="/local/login" and scope.get("method")=="POST":
            if not self.limiter.allow(("login",ip),12):
                return await reject("RATE_LIMITED")
        if api:
            if not self.limiter.allow(("api",ip),240):
                return await reject("RATE_LIMITED")
            auth=headers.get("authorization","")
            if auth and not self.limiter.allow(("credential",sha256(auth.encode()).digest()),120):
                return await reject("RATE_LIMITED")
        if scope.get("method") in ("POST","PUT","PATCH","DELETE"):
            raw=headers.get("content-length")
            if raw is not None:
                try:
                    if int(raw)<0 or int(raw)>MAX_BODY:return await reject("INVALID_REQUEST")
                except ValueError:return await reject("INVALID_REQUEST")
            total=0;chunks=[]
            while True:
                message=await receive()
                if message["type"]=="http.disconnect":return
                chunk=message.get("body",b"");total+=len(chunk)
                if total>MAX_BODY:return await reject("INVALID_REQUEST")
                chunks.append(message)
                if not message.get("more_body",False):break
            iterator=iter(chunks)
            async def wrapped():
                try:return next(iterator)
                except StopIteration:return await receive()
            return await self.app(scope,wrapped,send)
        return await self.app(scope,receive,send)
