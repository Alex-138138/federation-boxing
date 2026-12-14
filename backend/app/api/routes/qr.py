from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.db.session import get_db
from app.models import JoinCode, Hall, Group, User, Person

from app.services.security import CurrentUser, get_current_user

router = APIRouter(prefix="/qr", tags=["qr"])

@router.get("/resolve/{code}")
def resolve(code: str, db: Session = Depends(get_db), c: CurrentUser = Depends(get_current_user)):
    invite = db.scalar(select(JoinCode).where(JoinCode.code == code, JoinCode.active.is_(True)))
    if not invite: raise HTTPException(404, "Join code not found")
    hall=db.get(Hall,invite.hall_id); group=db.get(Group,invite.group_id) if invite.group_id else None
    trainer=db.get(User,invite.trainer_user_id); trainer_person=db.scalar(select(Person).where(Person.user_id==invite.trainer_user_id))
    if not hall or not group or not trainer or trainer.status != "active" or group.hall_id != invite.hall_id or group.trainer_user_id != invite.trainer_user_id:
        raise HTTPException(404, "Join code not found")
    return {"valid":True,"code":code,"hall":{"id":hall.id,"name":hall.name,"address":hall.address,"phone":hall.phone} if hall else None,"group":{"id":group.id,"name":group.name} if group else None,"trainer":{"name":" ".join(x for x in [trainer_person.last_name,trainer_person.first_name,trainer_person.middle_name] if x)} if trainer and trainer_person else {"name":"Тренер"},"application_paths":{"child":"/applications/child","adult":"/applications/adult"}}
