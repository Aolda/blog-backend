from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.api.v1.endpoints.posts import can_edit_post, get_post_author_names
from app.db.database import get_db
from app.db.models import Post, Publication, User
from app.db.schemas.publication import PublicationResponse, PublishRequest
from app.services.publishing import (
    GitHubPublisher, PublicationError, get_publisher, require_publish_settings,
)

router = APIRouter()


def editable_post(db, post_id, user):
    post = db.query(Post).filter(Post.id == post_id).with_for_update().first()
    if post is None:
        raise HTTPException(404, "게시글을 찾을 수 없습니다.")
    if not can_edit_post(post, user):
        raise HTTPException(403, "공동 편집자만 발행할 수 있습니다.")
    return post


@router.post("/posts/{post_id}/publish", response_model=PublicationResponse, status_code=202)
def publish_post(
    post_id: int,
    body: PublishRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    publisher: GitHubPublisher = Depends(get_publisher),
):
    post = editable_post(db, post_id, user)
    if user.role != "admin":
        raise HTTPException(403, "MDX 배포는 관리자만 요청할 수 있습니다.")
    require_publish_settings()
    if not post.title or not post.title.strip() or not post.content or not post.content.strip():
        raise HTTPException(422, "제목과 본문을 저장한 뒤 발행하세요.")
    if post.is_published and post.published_slug and body.slug != post.published_slug:
        raise HTTPException(409, "이미 발행된 글의 주소는 변경할 수 없습니다.")
    if db.query(Post).filter(Post.published_slug == body.slug, Post.id != post.id).first():
        raise HTTPException(409, "다른 글이 사용하는 공개 주소입니다.")
    job = Publication(
        id=uuid4().hex, post_id=post.id, slug=body.slug, status="preparing", active_slot=1,
        snapshot={
            "id": post.id, "title": post.title, "description": post.description,
            "content": post.content, "tags": post.tags or [], "image": post.image,
            "authors": get_post_author_names(post), "date": post.created_at.date().isoformat(),
        },
    )
    db.add(job)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "다른 발행이 진행 중입니다. 상태를 확인한 뒤 다시 시도하세요.")

    try:
        job.content_sha = publisher.prepare(job.id, job.slug, job.snapshot)
        db.commit()
    except PublicationError as exc:
        job.status, job.active_slot, job.error = "failed", None, str(exc)
        db.commit()
        return job
    try:
        job.run_id = publisher.dispatch(job.content_sha)
        job.status = "running"
    except PublicationError as exc:
        # A dispatch timeout may still have started a deployment; never blindly retry.
        job.status, job.error = "needs_attention", str(exc)
    db.commit()
    return job


@router.get("/publications/{publication_id}", response_model=PublicationResponse)
def publication_status(
    publication_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    job = db.get(Publication, publication_id)
    if job is None:
        raise HTTPException(404, "발행 작업을 찾을 수 없습니다.")
    editable_post(db, job.post_id, user)
    return job


@router.post("/publications/{publication_id}/sync", response_model=PublicationResponse)
def sync_publication(
    publication_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    publisher: GitHubPublisher = Depends(get_publisher),
):
    job = db.query(Publication).filter(Publication.id == publication_id).with_for_update().first()
    if job is None:
        raise HTTPException(404, "발행 작업을 찾을 수 없습니다.")
    post = editable_post(db, job.post_id, user)
    if job.status != "running":
        return job
    require_publish_settings()
    try:
        run = publisher.run(job.run_id)
    except PublicationError as exc:
        raise HTTPException(502, str(exc))
    if run.get("id") != job.run_id:
        raise HTTPException(502, "배포 실행 ID가 일치하지 않습니다.")
    if run.get("status") != "completed":
        return job
    if run.get("conclusion") != "success":
        job.status, job.active_slot = "failed", None
        job.error = f"배포가 완료되지 않았습니다: {run.get('conclusion')}"
    else:
        try:
            publisher.promote(job.content_sha)
        except PublicationError as exc:
            job.status, job.error = "needs_attention", str(exc)
            db.commit()
            return job
        post.is_published = True
        post.published_slug = job.slug
        post.published_snapshot = job.snapshot
        job.status, job.active_slot = "succeeded", None
    db.commit()
    return job
