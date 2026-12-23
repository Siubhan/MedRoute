"""Клиент соседней МИС; адрес определяется только локальной конфигурацией."""
import os
from uuid import uuid4

import httpx

class PeerUnavailable(Exception):
    pass

def call_peer(app,method,source_org_code,target_org_code,path,*,params=None,body=None,
              key=None,actor_ref=None,correlation_id=None):
    if not app.state.settings.peer_url:
        raise PeerUnavailable()
    suffix=source_org_code.removeprefix("MO-")
    if suffix not in {"A","B","C","D"}:
        raise PeerUnavailable()
    token=os.environ.get("MEDROUTE_TOKEN_"+suffix)
    if not token:
        raise PeerUnavailable()
    headers={"Authorization":"Bearer "+token,
             "X-Correlation-ID":str(correlation_id or uuid4())}
    if key is not None:headers["Idempotency-Key"]=str(key)
    if actor_ref is not None:headers["X-Actor-Ref"]=actor_ref
    url=app.state.settings.peer_url.rstrip("/")+f"/v1/organizations/{target_org_code}"+path
    try:
        # Не использовать переменные внешнего прокси и не передавать секрет при redirect.
        with httpx.Client(timeout=httpx.Timeout(5.0,connect=2.0),trust_env=False,follow_redirects=False,
                          transport=getattr(app.state,"peer_transport",None)) as client:
            return client.request(method,url,params=params,json=body,headers=headers)
    except httpx.RequestError:
        raise PeerUnavailable() from None

def retry_delay(response,default=5):
    if response.status_code not in (202,429,503):
        return default
    try:return max(default,min(3600,int(response.headers.get("Retry-After","0"))))
    except (ValueError,TypeError):return default
