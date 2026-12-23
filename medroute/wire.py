"""Форматы интеграционного контракта, в том числе обязательное смещение времени."""
from datetime import datetime
import re
from typing import Annotated
from pydantic import AwareDatetime,BeforeValidator

_DATE=re.compile(r"^\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[Zz]|[+-]\d{2}:\d{2})$")
def parse_datetime(value):
    if isinstance(value,datetime):
        if value.tzinfo is None or value.utcoffset() is None:raise ValueError("Timezone required")
        return value
    if not isinstance(value,str) or not _DATE.fullmatch(value):
        raise ValueError("RFC3339 timestamp required")
    dt=datetime.fromisoformat(value.replace("z","Z"))
    if dt.tzinfo is None or dt.utcoffset() is None:raise ValueError("Timezone required")
    return dt

WireDateTime=Annotated[AwareDatetime,BeforeValidator(parse_datetime)]
