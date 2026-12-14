from datetime import date, datetime
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.models import (
    Application,
    Athlete,
    AuditLog,
    FamilyLink,
    GroupMembership,
    JoinCode,
    Notification,
    Person,
    User,
    UserRole,
    Group,
    Hall,
)
from app.services.domain import age_on
from app.services.security import CurrentUser, get_current_user, require_roles

router = APIRouter(prefix="/applications", tags=["applications"])


class ChildIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra='forbid')
    join_code: str = Field(min_length=1, max_length=64)
    child_first_name: str = Field(min_length=1, max_length=100)
    child_last_name: str = Field(min_length=1, max_length=100)
    child_middle_name: str | None = Field(default=None, max_length=100)
    child_birth_date: date
    child_gender: str | None = Field(default=None, max_length=32)
    child_phone: str | None = Field(default=None, max_length=32)
    child_address: str | None = Field(default=None, max_length=500)

    parent_first_name: str = Field(min_length=1, max_length=100)
    parent_last_name: str = Field(min_length=1, max_length=100)
    parent_middle_name: str | None = Field(default=None, max_length=100)
    parent_phone: str | None = Field(default=None, max_length=32)
    parent_address: str | None = Field(default=None, max_length=500)
    parent_relationship: str = Field(default="parent", min_length=1, max_length=64)

    single_parent_or_guardian: bool = False
    second_parent_first_name: str | None = Field(default=None, max_length=100)
    second_parent_last_name: str | None = Field(default=None, max_length=100)
    second_parent_middle_name: str | None = Field(default=None, max_length=100)
    second_parent_phone: str | None = Field(default=None, max_length=32)
    second_parent_address: str | None = Field(default=None, max_length=500)
    second_parent_relationship: str | None = Field(default=None, max_length=64)

    notes: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def validate_second_parent(self):
        if self.single_parent_or_guardian:
            for key in type(self).model_fields:
                if key.startswith("second_parent_"):
                    setattr(self, key, None)
        else:
            if not (self.second_parent_first_name or "").strip():
                raise ValueError("Second parent first name is required")
            if not (self.second_parent_last_name or "").strip():
                raise ValueError("Second parent last name is required")
        return self


class RejectIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra='forbid')
    reason: str = Field(min_length=1, max_length=500)

class AdultIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra='forbid')
    join_code: str = Field(min_length=1,max_length=64)
    first_name: str = Field(min_length=1,max_length=100)
    last_name: str = Field(min_length=1,max_length=100)
    middle_name: str | None = Field(default=None,max_length=100)
    birth_date: date
    gender: str | None = Field(default=None,max_length=32)
    phone: str | None = Field(default=None,max_length=32)
    address: str | None = Field(default=None,max_length=500)
    notes: str | None = Field(default=None,max_length=2000)


def _clean(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    return value or None


def _resolve_invite(db: Session, code: str) -> JoinCode:
    invite = db.scalar(select(JoinCode).where(JoinCode.code == code.strip(), JoinCode.active.is_(True)))
    if not invite or not invite.group_id:
        raise HTTPException(404, "Join code not found")
    group = db.get(Group, invite.group_id)
    hall = db.get(Hall, invite.hall_id)
    trainer = db.get(User, invite.trainer_user_id)
    if not group or not hall or not trainer or trainer.status != "active":
        raise HTTPException(409, "Invitation is no longer available")
    if group.hall_id != invite.hall_id or group.trainer_user_id != invite.trainer_user_id:
        raise HTTPException(409, "Invitation is no longer available")
    if not db.scalar(select(UserRole).where(UserRole.user_id == trainer.id, UserRole.role == "trainer")):
        raise HTTPException(409, "Invitation is no longer available")
    return invite


def _lock_applicant(db: Session, user_id: str):
    user = db.scalar(select(User).where(User.id == user_id).with_for_update())
    if not user or user.status != "active":
        raise HTTPException(403, "Inactive account")


@router.post("/child")
def submit_child(
    x: ChildIn,
    c: CurrentUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if x.child_birth_date > datetime.now(ZoneInfo("Asia/Irkutsk")).date():
        raise HTTPException(400, "Birth date cannot be in the future")
    if age_on(x.child_birth_date) >= 18:
        raise HTTPException(400, "Child flow is only for users under 18")

    _lock_applicant(db, c.id)
    invite = _resolve_invite(db, x.join_code)
    pending = db.scalars(select(Application).where(Application.applicant_user_id==c.id,Application.group_id==invite.group_id,Application.status=="submitted")).all()
    for existing in pending:
        data = existing.snapshot or {}
        if data.get("application_type") == "adult":
            continue
        if all(str(data.get(key) or "").strip().casefold() == str(getattr(x,key) or "").strip().casefold() for key in ("child_first_name","child_last_name","child_middle_name","child_birth_date")):
            return {"id":existing.id,"status":existing.status,"duplicate":True}

    snapshot = x.model_dump(mode="json", exclude={"join_code"})
    snapshot["application_type"] = "child"
    application = Application(
        applicant_user_id=c.id,
        hall_id=invite.hall_id,
        trainer_user_id=invite.trainer_user_id,
        group_id=invite.group_id,
        snapshot=snapshot,
    )
    db.add(application)
    db.flush()
    db.add(
        AuditLog(
            actor_user_id=c.id,
            action="application.submit",
            entity_type="application",
            entity_id=application.id,
            metadata_json={"application_type": "child"},
        )
    )
    db.commit()
    return {"id": application.id, "status": application.status}


@router.post("/adult")
def submit_adult(x: AdultIn,c: CurrentUser=Depends(get_current_user),db: Session=Depends(get_db)):
    if x.birth_date>datetime.now(ZoneInfo("Asia/Irkutsk")).date(): raise HTTPException(400,"Birth date cannot be in the future")
    if age_on(x.birth_date)<18: raise HTTPException(400,"Adult flow is only for users 18+")
    _lock_applicant(db, c.id)
    invite = _resolve_invite(db, x.join_code)
    pending=db.scalars(select(Application).where(Application.applicant_user_id==c.id,Application.group_id==invite.group_id,Application.status=="submitted")).all()
    for existing in pending:
        if (existing.snapshot or {}).get("application_type")=="adult":
            return {"id":existing.id,"status":existing.status,"duplicate":True}
    snapshot=x.model_dump(mode="json", exclude={"join_code"});snapshot["application_type"]="adult"
    app=Application(applicant_user_id=c.id,hall_id=invite.hall_id,trainer_user_id=invite.trainer_user_id,group_id=invite.group_id,snapshot=snapshot)
    db.add(app);db.flush();db.add(AuditLog(actor_user_id=c.id,action="application.submit",entity_type="application",entity_id=app.id,metadata_json={"application_type":"adult"}));db.commit();return {"id":app.id,"status":app.status}

@router.get("/mine")
def my_applications(c:CurrentUser=Depends(get_current_user),db:Session=Depends(get_db)):
    rows=db.scalars(select(Application).where(Application.applicant_user_id==c.id).order_by(Application.id.desc())).all()
    return [{"id":a.id,"status":a.status,"group_id":a.group_id,"athlete_id":a.athlete_id,"rejection_reason":a.rejection_reason,"snapshot":a.snapshot} for a in rows]

@router.get("/trainer")
def trainer_apps(
    c: CurrentUser = Depends(require_roles("trainer", "admin")),
    db: Session = Depends(get_db),
):
    query = select(Application)
    if "admin" not in c.roles:
        query = query.where(Application.trainer_user_id == c.id)
    rows = db.scalars(query.order_by(Application.id.desc())).all()
    return [
        {
            "id": application.id,
            "status": application.status,
            "snapshot": application.snapshot,
            "group_id": application.group_id,
            "athlete_id": application.athlete_id,
            "rejection_reason": application.rejection_reason,
        }
        for application in rows
    ]


@router.post("/{application_id}/approve")
def approve(
    application_id: str,
    c: CurrentUser = Depends(require_roles("trainer", "admin")),
    db: Session = Depends(get_db),
):
    application = db.scalar(select(Application).where(Application.id == application_id).with_for_update())
    if not application:
        raise HTTPException(404, "Application not found")
    if "admin" not in c.roles and application.trainer_user_id != c.id:
        raise HTTPException(403, "Not your application")
    if application.status != "submitted":
        raise HTTPException(400, "Application already processed")

    applicant = db.scalar(select(User).where(User.id == application.applicant_user_id).with_for_update())
    if not applicant or applicant.status != "active":
        raise HTTPException(409, "Applicant account is inactive")
    group = db.get(Group, application.group_id) if application.group_id else None
    if not group or group.hall_id != application.hall_id or group.trainer_user_id != application.trainer_user_id:
        raise HTTPException(409, "Application group has changed")
    snapshot = application.snapshot or {}
    if snapshot.get("application_type")=="adult":
        birth=date.fromisoformat(snapshot["birth_date"])
        if age_on(birth)<18: raise HTTPException(400,"Adult flow is only for users 18+")
        person=db.scalar(select(Person).where(Person.user_id==application.applicant_user_id))
        if person and person.birth_date and person.birth_date != birth:
            raise HTTPException(409, "Existing profile birth date differs")
        if person and not person.birth_date:
            person.birth_date = birth
        if not person:
            person=Person(user_id=application.applicant_user_id,first_name=snapshot["first_name"].strip(),last_name=snapshot["last_name"].strip(),middle_name=_clean(snapshot.get("middle_name")),birth_date=birth,gender=_clean(snapshot.get("gender")),phone=_clean(snapshot.get("phone")),address=_clean(snapshot.get("address")));db.add(person);db.flush()
        athlete=db.scalar(select(Athlete).where(Athlete.person_id==person.id))
        if not athlete: athlete=Athlete(person_id=person.id,rating_points=100);db.add(athlete);db.flush()
        if athlete.status != "active":
            raise HTTPException(409, "Athlete profile is inactive")
        if db.scalar(select(GroupMembership).where(GroupMembership.athlete_id == athlete.id, GroupMembership.status == "active", GroupMembership.group_id != application.group_id)):
            raise HTTPException(409, "Existing group requires a transfer")
        if not db.scalar(select(UserRole).where(UserRole.user_id == applicant.id, UserRole.role == "athlete")):
            db.add(UserRole(user_id=applicant.id, role="athlete"))
        if application.group_id and not db.scalar(select(GroupMembership).where(GroupMembership.group_id==application.group_id,GroupMembership.athlete_id==athlete.id,GroupMembership.status=="active")): db.add(GroupMembership(group_id=application.group_id,athlete_id=athlete.id,status="active"))
        application.status="approved";application.athlete_id=athlete.id;db.add(Notification(user_id=application.applicant_user_id,type="application_approved",title="Заявление одобрено",body="Вы добавлены в группу."));db.add(AuditLog(actor_user_id=c.id,action="application.approve",entity_type="application",entity_id=application.id,metadata_json={"athlete_id":athlete.id,"application_type":"adult"}));db.commit();return {"id":application.id,"status":application.status,"athlete_id":athlete.id}
    required = ("child_first_name", "child_last_name", "child_birth_date", "parent_first_name", "parent_last_name")
    if any(not snapshot.get(key) for key in required):
        raise HTTPException(400, "Application snapshot is incomplete")

    child_birth_date = date.fromisoformat(snapshot["child_birth_date"])
    if child_birth_date > datetime.now(ZoneInfo("Asia/Irkutsk")).date() or age_on(child_birth_date) >= 18:
        raise HTTPException(400, "Child flow is only for users under 18")

    guardian = db.scalar(select(Person).where(Person.user_id == applicant.id))
    if guardian:
        existing_children = db.scalars(select(Person).join(Athlete, Athlete.person_id == Person.id).join(FamilyLink, FamilyLink.athlete_id == Athlete.id).where(FamilyLink.parent_person_id == guardian.id, Person.birth_date == child_birth_date)).all()
        def norm(value):
            return (value or "").strip().casefold()
        for child in existing_children:
            if all(norm(getattr(child, key)) == norm(snapshot.get("child_" + key)) for key in ("first_name", "last_name", "middle_name")):
                raise HTTPException(409, "Child already registered; use existing profile or request transfer")
    person = Person(
        first_name=snapshot["child_first_name"].strip(),
        last_name=snapshot["child_last_name"].strip(),
        middle_name=_clean(snapshot.get("child_middle_name")),
        birth_date=child_birth_date,
        gender=_clean(snapshot.get("child_gender")),
        phone=_clean(snapshot.get("child_phone")),
        address=_clean(snapshot.get("child_address")),
    )
    db.add(person)
    db.flush()

    athlete = Athlete(person_id=person.id, rating_points=100)
    db.add(athlete)
    db.flush()

    parent = db.scalar(select(Person).where(Person.user_id == application.applicant_user_id))
    if not parent:
        parent = Person(
            user_id=application.applicant_user_id,
            first_name=snapshot["parent_first_name"].strip(),
            last_name=snapshot["parent_last_name"].strip(),
            middle_name=_clean(snapshot.get("parent_middle_name")),
            phone=_clean(snapshot.get("parent_phone")),
            address=_clean(snapshot.get("parent_address")),
        )
        db.add(parent)
        db.flush()
    else:
        if parent.first_name.casefold() != snapshot["parent_first_name"].strip().casefold() or parent.last_name.casefold() != snapshot["parent_last_name"].strip().casefold():
            raise HTTPException(409, "Parent identity differs from existing profile")
    if not db.scalar(select(UserRole).where(UserRole.user_id == applicant.id, UserRole.role == "parent")):
        db.add(UserRole(user_id=applicant.id, role="parent"))

    db.add(
        FamilyLink(
            parent_person_id=parent.id,
            athlete_id=athlete.id,
            relationship=_clean(snapshot.get("parent_relationship")) or "parent",
            is_primary=True,
        )
    )

    if not snapshot.get("single_parent_or_guardian"):
        second_first = _clean(snapshot.get("second_parent_first_name"))
        second_last = _clean(snapshot.get("second_parent_last_name"))
        if not second_first or not second_last:
            raise HTTPException(400, "Second parent data is incomplete")
        second_parent = Person(
            first_name=second_first,
            last_name=second_last,
            middle_name=_clean(snapshot.get("second_parent_middle_name")),
            phone=_clean(snapshot.get("second_parent_phone")),
            address=_clean(snapshot.get("second_parent_address")),
        )
        db.add(second_parent)
        db.flush()
        db.add(
            FamilyLink(
                parent_person_id=second_parent.id,
                athlete_id=athlete.id,
                relationship=_clean(snapshot.get("second_parent_relationship")) or "parent",
                is_primary=False,
            )
        )

    if application.group_id:
        db.add(GroupMembership(group_id=application.group_id, athlete_id=athlete.id, status="active"))

    application.status = "approved"
    application.athlete_id = athlete.id
    db.add(
        Notification(
            user_id=application.applicant_user_id,
            type="application_approved",
            title="Заявление одобрено",
            body="Ребёнок добавлен в группу.",
        )
    )
    db.add(
        AuditLog(
            actor_user_id=c.id,
            action="application.approve",
            entity_type="application",
            entity_id=application.id,
            metadata_json={"athlete_id": athlete.id},
        )
    )
    db.commit()
    return {"id": application.id, "status": application.status, "athlete_id": athlete.id}


@router.post("/{application_id}/reject")
def reject(
    application_id: str,
    x: RejectIn,
    c: CurrentUser = Depends(require_roles("trainer", "admin")),
    db: Session = Depends(get_db),
):
    application = db.scalar(select(Application).where(Application.id == application_id).with_for_update())
    if not application:
        raise HTTPException(404, "Application not found")
    if "admin" not in c.roles and application.trainer_user_id != c.id:
        raise HTTPException(403, "Not your application")
    if application.status != "submitted":
        raise HTTPException(400, "Application already processed")

    reason = x.reason.strip()
    application.status = "rejected"
    application.rejection_reason = reason
    db.add(
        Notification(
            user_id=application.applicant_user_id,
            type="application_rejected",
            title="Заявление отклонено",
            body=reason,
        )
    )
    db.add(
        AuditLog(
            actor_user_id=c.id,
            action="application.reject",
            entity_type="application",
            entity_id=application.id,
            metadata_json={"reason": reason},
        )
    )
    db.commit()
    return {"id": application.id, "status": application.status}


@router.post("/{application_id}/cancel")
def cancel_application(application_id: str, c: CurrentUser = Depends(get_current_user), db: Session = Depends(get_db)):
    application = db.scalar(select(Application).where(Application.id == application_id, Application.applicant_user_id == c.id).with_for_update())
    if not application:
        raise HTTPException(404, "Application not found")
    if application.status != "submitted":
        raise HTTPException(409, "Application already processed")
    application.status = "cancelled"
    db.add(AuditLog(actor_user_id=c.id, action="application.cancel", entity_type="application", entity_id=application.id))
    db.commit()
    return {"id": application.id, "status": application.status}
