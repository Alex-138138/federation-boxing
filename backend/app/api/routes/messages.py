from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.models import AuditLog, Group, Message, MessageReceipt, Notification
from app.services.domain import group_recipient_user_ids
from app.services.push import push_to_user
from app.services.security import CurrentUser, get_current_user, require_roles

router = APIRouter(prefix="/messages", tags=["messages"])


class MessageIn(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


@router.post("/group/{group_id}")
def send_group(
    group_id: str,
    x: MessageIn,
    c: CurrentUser = Depends(require_roles("trainer", "admin")),
    db: Session = Depends(get_db),
):
    group = db.get(Group, group_id)
    if not group:
        raise HTTPException(404, "Group not found")
    if "admin" not in c.roles and group.trainer_user_id != c.id:
        raise HTTPException(403, "Not your group")

    text = x.text.strip()
    if not text:
        raise HTTPException(400, "Message cannot be empty")

    message = Message(author_user_id=c.id, group_id=group_id, text=text)
    db.add(message)
    db.flush()

    recipients = set(group_recipient_user_ids(db, group_id))
    recipients.discard(c.id)
    pushed = 0
    for uid in recipients:
        db.add(
            MessageReceipt(
                message_id=message.id,
                user_id=uid,
                delivered_at=datetime.now(timezone.utc),
            )
        )
        db.add(
            Notification(
                user_id=uid,
                type="coach_message",
                title="Сообщение тренера",
                body=text[:1000],
            )
        )
        pushed += push_to_user(db, uid, "Сообщение тренера", "Откройте приложение, чтобы прочитать сообщение.")

    db.add(
        AuditLog(
            actor_user_id=c.id,
            action="message.group.send",
            entity_type="group",
            entity_id=group_id,
            metadata_json={"recipients": len(recipients), "push": pushed},
        )
    )
    db.commit()
    return {
        "id": message.id,
        "recipients": len(recipients),
        "web_push_sent": pushed,
    }


@router.get("/mine")
def mine(
    c: CurrentUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    rows = db.execute(
        select(MessageReceipt, Message)
        .join(Message, MessageReceipt.message_id == Message.id)
        .where(MessageReceipt.user_id == c.id)
        .order_by(Message.created_at.desc())
    ).all()
    return [
        {
            "message_id": message.id,
            "text": message.text,
            "group_id": message.group_id,
            "created_at": message.created_at,
            "read": receipt.read_at is not None,
        }
        for receipt, message in rows
    ]

@router.post("/{message_id}/read")
def read_message(message_id: str, c: CurrentUser = Depends(get_current_user), db: Session = Depends(get_db)):
    receipt=db.scalar(select(MessageReceipt).where(MessageReceipt.message_id==message_id,MessageReceipt.user_id==c.id))
    if not receipt: raise HTTPException(404,"Message not found")
    if receipt.read_at is None: receipt.read_at=datetime.now(timezone.utc); db.commit()
    return {"ok":True,"read_at":receipt.read_at}

@router.post("/read-all")
def read_all_messages(c: CurrentUser = Depends(get_current_user), db: Session = Depends(get_db)):
    rows=db.scalars(select(MessageReceipt).where(MessageReceipt.user_id==c.id,MessageReceipt.read_at.is_(None))).all()
    now=datetime.now(timezone.utc)
    for row in rows: row.read_at=now
    db.commit(); return {"ok":True,"updated":len(rows)}

@router.get("/unread-count")
def unread_messages(c: CurrentUser = Depends(get_current_user), db: Session = Depends(get_db)):
    rows=db.scalars(select(MessageReceipt).where(MessageReceipt.user_id==c.id,MessageReceipt.read_at.is_(None))).all()
    return {"count":len(rows)}
