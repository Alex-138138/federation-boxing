import re
import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError

from app.db.session import get_db
from app.models import AuditLog, Page, PageVersion
from app.services.security import CurrentUser, require_roles

router = APIRouter(tags=["cms"])


class PageSave(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    blocks: list[dict] = Field(default_factory=list, max_length=200)


def validate_blocks(blocks):
    for index, block in enumerate(blocks, 1):
        def invalid(reason):
            raise HTTPException(422, f"Block {index}: {reason}")
        if not isinstance(block.get("type"), str) or not re.fullmatch(r"[a-z0-9_-]{1,60}", block["type"]):
            invalid("invalid type")
        if "visible" in block and not isinstance(block["visible"], bool):
            invalid("visible must be boolean")
        for key in ("content", "style"):
            if key in block and not isinstance(block[key], dict):
                invalid(f"{key} must be an object")
        content = block.get("content", {})
        for key in ("title", "text", "caption", "alt", "image", "url", "button_url", "button_text", "label"):
            if key in content and not isinstance(content[key], str):
                invalid(f"{key} must be text")
        images = content.get("images", [])
        if not isinstance(images, list) or len(images) > 40:
            invalid("gallery must contain at most 40 images")
        for image in images:
            if not isinstance(image, str) and not (isinstance(image, dict) and isinstance(image.get("url"), str) and isinstance(image.get("alt", ""), str)):
                invalid("invalid gallery image")


@router.get("/public/pages/{page_key}")
def public_page(page_key: str, db: Session = Depends(get_db)):
    page = db.scalar(select(Page).where(Page.page_key == page_key))
    if not page or not page.published_version_id:
        raise HTTPException(404, "Published page not found")
    version = db.get(PageVersion, page.published_version_id)
    if not version or version.page_id != page.id:
        raise HTTPException(404, "Published version not found")
    return version.snapshot


@router.get("/cms/pages/{page_key}")
def admin_page(
    page_key: str,
    c: CurrentUser = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
):
    page = db.scalar(select(Page).where(Page.page_key == page_key))
    if not page:
        return {
            "page_key": page_key,
            "title": "",
            "blocks": [],
            "published_version_id": None,
            "versions": [],
        }

    versions = db.scalars(
        select(PageVersion)
        .where(PageVersion.page_id == page.id)
        .order_by(PageVersion.version_no.desc())
    ).all()
    return {
        "page_key": page.page_key,
        "title": page.title,
        "published_version_id": page.published_version_id,
        "versions": [
            {
                "id": v.id,
                "version_no": v.version_no,
                "snapshot": v.snapshot,
                "created_at": v.created_at,
                "published_at": v.published_at,
                "is_published": v.id == page.published_version_id,
            }
            for v in versions
        ],
    }


@router.post("/cms/pages/{page_key}/save")
def save(
    page_key: str,
    x: PageSave,
    c: CurrentUser = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
):
    normalized_key = page_key.strip()
    if not re.fullmatch(r"[a-z0-9_-]{1,120}", normalized_key):
        raise HTTPException(400, "page_key is required")

    if not x.title.strip() or len(json.dumps(x.blocks, ensure_ascii=False).encode("utf-8")) > 2_000_000:
        raise HTTPException(400, "Invalid title or oversized page")
    validate_blocks(x.blocks)
    page = db.scalar(select(Page).where(Page.page_key == normalized_key).with_for_update())
    if not page:
        page = Page(page_key=normalized_key, title=x.title.strip())
        db.add(page)
        try:
            db.flush()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, "Page created concurrently; reload and retry")

    page.title = x.title.strip()
    max_v = (
        db.scalar(
            select(func.max(PageVersion.version_no)).where(PageVersion.page_id == page.id)
        )
        or 0
    )
    snapshot = {
        "page_key": normalized_key,
        "title": page.title,
        "blocks": x.blocks,
    }
    version = PageVersion(
        page_id=page.id,
        version_no=max_v + 1,
        snapshot=snapshot,
        created_by=c.id,
    )
    db.add(version)
    db.flush()
    db.add(
        AuditLog(
            actor_user_id=c.id,
            action="cms.save",
            entity_type="page",
            entity_id=page.id,
            metadata_json={"version_id": version.id, "version_no": version.version_no},
        )
    )
    db.commit()
    return {"version_id": version.id, "version_no": version.version_no}


@router.post("/cms/pages/{page_key}/publish/{version_id}")
def publish(
    page_key: str,
    version_id: str,
    c: CurrentUser = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
):
    page = db.scalar(select(Page).where(Page.page_key == page_key).with_for_update())
    version = db.get(PageVersion, version_id)
    if not page or not version or version.page_id != page.id:
        raise HTTPException(404, "Version not found")

    validate_blocks(version.snapshot.get("blocks", []))
    if page.published_version_id == version.id:
        return {"ok": True, "published_version_id": version.id}
    page.title = version.snapshot.get("title", page.title)
    page.published_version_id = version.id
    version.published_at = datetime.now(timezone.utc)
    db.add(
        AuditLog(
            actor_user_id=c.id,
            action="cms.publish",
            entity_type="page",
            entity_id=page.id,
            metadata_json={"version_id": version.id, "version_no": version.version_no},
        )
    )
    db.commit()
    return {"ok": True, "published_version_id": version.id}


@router.post("/cms/pages/{page_key}/restore/{version_id}")
def restore(page_key: str, version_id: str, c: CurrentUser = Depends(require_roles("admin")), db: Session = Depends(get_db)):
    page = db.scalar(select(Page).where(Page.page_key == page_key).with_for_update())
    version = db.get(PageVersion, version_id)
    if not page or not version or version.page_id != page.id:
        raise HTTPException(404, "Version not found")
    result = save(page_key, PageSave(title=version.snapshot["title"], blocks=version.snapshot.get("blocks", [])), c, db)
    return result
