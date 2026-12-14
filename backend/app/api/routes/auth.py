import os
import re
import hmac
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.db.session import get_db
from app.models import User, UserRole
from app.services.auth import DEMO_CODE, create_token

router = APIRouter(prefix="/auth", tags=["auth"])

class PhoneIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra='forbid')
    phone: str = Field(min_length=8, max_length=32)

class VerifyIn(PhoneIn):
    code: str = Field(min_length=4, max_length=12, pattern=r'^[0-9]+

def ensure_demo(phone: str):
    if os.getenv("ALLOW_DEMO_AUTH", "").lower() != "true":
        raise HTTPException(503, "SMS authentication is not configured")
    if not re.fullmatch(r"\+7900000000[1-4]", phone):
        raise HTTPException(400, "Demo account required")

@router.post("/request-code")
def request_code(x: PhoneIn):
    ensure_demo(x.phone)
    return {"ok": True, "demo_code": DEMO_CODE}

@router.post("/verify-code")
def verify(x: VerifyIn, db: Session = Depends(get_db)):
    ensure_demo(x.phone)
    if not hmac.compare_digest(x.code, str(DEMO_CODE)):
        raise HTTPException(400, "Invalid code")
    user = db.scalar(select(User).where(User.phone == x.phone))
    if not user or user.status != "active":
        raise HTTPException(401, "Invalid credentials")
    roles = list(db.scalars(select(UserRole.role).where(UserRole.user_id == user.id)))
    if not roles:
        raise HTTPException(403, "No assigned roles")
    return {"access_token": create_token(user.id), "token_type": "bearer", "roles": sorted(set(roles))}
)

def ensure_demo(phone: str):
    if os.getenv("ALLOW_DEMO_AUTH", "").lower() != "true":
        raise HTTPException(503, "SMS authentication is not configured")
    if not re.fullmatch(r"\+7900000000[1-4]", phone):
        raise HTTPException(400, "Demo account required")

@router.post("/request-code")
def request_code(x: PhoneIn):
    ensure_demo(x.phone)
    return {"ok": True, "demo_code": DEMO_CODE}

@router.post("/verify-code")
def verify(x: VerifyIn, db: Session = Depends(get_db)):
    ensure_demo(x.phone)
    if x.code != DEMO_CODE:
        raise HTTPException(400, "Invalid code")
    user = db.scalar(select(User).where(User.phone == x.phone))
    if not user or user.status != "active":
        raise HTTPException(401, "Invalid credentials")
    roles = list(db.scalars(select(UserRole.role).where(UserRole.user_id == user.id)))
    return {"access_token": create_token(user.id), "token_type": "bearer", "roles": roles}
