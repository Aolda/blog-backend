from typing import List

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import Response
from sqlalchemy import or_
from sqlalchemy.orm import joinedload
from sqlalchemy.orm import Session
from app.db.models import Post as PostModel, User as UserModel, Publication
from app.db.schemas.post import (
    PaginatedPostsResponse,
    PostContentUpdate,
    PostResponse,
    PostSummaryResponse,
    PostTemplateResponse,
)
from app.api.deps import get_db, get_current_user, get_optional_current_user
from app.core.config import settings

router = APIRouter()


def can_edit_post(post: PostModel, current_user: UserModel) -> bool:
    if any(user.id == current_user.id for user in post.users):
        return True
    return post.author_id == current_user.id


def can_view_post(post: PostModel, current_user: UserModel | None) -> bool:
    if post.is_published:
        return True
    return bool(current_user and can_edit_post(post, current_user))


def get_post_author_names(post: PostModel) -> List[str]:
    usernames = [user.username for user in post.users if user.username]
    if usernames:
        return sorted(set(usernames))
    if post.author and post.author.username:
        return [post.author.username]
    return []


def serialize_post(
    post: PostModel,
    include_content: bool,
    current_user: UserModel | None = None,
) -> dict:
    author_names = get_post_author_names(post)
    payload = {
        "id": post.id,
        "author_id": post.author_id,
        "authors": author_names,
        "can_edit": bool(current_user and can_edit_post(post, current_user)),
        "views": post.views or 0,
        "created_at": post.created_at,
        "is_published": post.is_published,
        "title": post.title,
        "description": post.description,
        "tags": post.tags or [],
        "image": post.image,
    }
    if include_content:
        payload["content"] = post.content
        payload["published_slug"] = post.published_slug
    if post.published_snapshot and not (current_user and can_edit_post(post, current_user)):
        for key in ("title", "description", "tags", "image", "authors"):
            payload[key] = post.published_snapshot[key]
        if include_content:
            payload["content"] = post.published_snapshot["content"]
    if post.is_published and post.published_slug:
        blog_origin = settings.FRONTEND_URL.strip().rstrip("/")
        payload["url"] = f"{blog_origin}/blog/{post.published_slug}/"
    return payload


@router.post("", response_model=PostTemplateResponse)
def create_post(
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user) # 로그인 필수
):
    """
    게시글 생성 API
    - DB에 빈 게시글 레코드를 만들고 post_id를 발급합니다.
    """
    
    # db에 ID 발급용 레코드 생성
    new_post = PostModel(
        author_id=current_user.id,
        views=0,
        users=[current_user],
    )
    
    db.add(new_post)
    db.commit()
    db.refresh(new_post)
    
    return PostTemplateResponse(post_id=new_post.id)

@router.get("", response_model=PaginatedPostsResponse)
def list_posts(
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    """
    로그인 사용자가 작성자 또는 공동 편집자인 게시글 목록. 공개 여부와 무관합니다.
    """
    skip = (page - 1) * limit
    query = (
        db.query(PostModel)
        .options(joinedload(PostModel.author), joinedload(PostModel.users))
        .filter(or_(
            PostModel.author_id == current_user.id,
            PostModel.users.any(UserModel.id == current_user.id),
        ))
        .order_by(PostModel.created_at.desc(), PostModel.id.desc())
    )
    total = query.count()
    posts = query.offset(skip).limit(limit).all()
    return PaginatedPostsResponse(
        items=[serialize_post(post, include_content=False, current_user=current_user) for post in posts],
        page=page,
        limit=limit,
        total=total,
    )

@router.get("/{post_id}", response_model=PostResponse)
def get_post_detail(
    post_id: int,
    db: Session = Depends(get_db),
    current_user: UserModel | None = Depends(get_optional_current_user),
):
    """
    게시글 상세 조회 API
    """
    post = (
        db.query(PostModel)
        .options(joinedload(PostModel.author), joinedload(PostModel.users))
        .filter(PostModel.id == post_id)
        .first()
    )
    if post is None or not can_view_post(post, current_user):
        raise HTTPException(status_code=404, detail="게시글을 찾을 수 없습니다.")
    return serialize_post(post, include_content=True, current_user=current_user)

@router.put("/{post_id}", response_model=PostResponse)
def update_post(
    post_id: int,
    post_in: PostContentUpdate,
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    """
    게시글 수정 API
    """
    post = db.query(PostModel).filter(PostModel.id == post_id).with_for_update().first()
    if post is None:
        raise HTTPException(status_code=404, detail="게시글을 찾을 수 없습니다.")
    if not can_edit_post(post, current_user):
        raise HTTPException(status_code=403, detail="공동 편집자만 게시글을 수정할 수 있습니다.")

    if post_in.is_published is not None and post_in.is_published != post.is_published:
        raise HTTPException(409, "저장은 공개 상태를 변경하지 않습니다. 발행 API를 사용하세요.")
    if post.is_published and "published_slug" in post_in.model_fields_set and post_in.published_slug != post.published_slug:
        raise HTTPException(409, "이미 발행된 글의 주소는 변경할 수 없습니다.")
    if db.query(Publication).filter(Publication.post_id == post.id, Publication.active_slot == 1).first():
        raise HTTPException(409, "발행 중인 글은 상태 동기화 완료 후 수정하세요.")

    post.title = post_in.title
    post.description = post_in.description
    post.tags = post_in.tags
    post.image = post_in.image
    post.content = post_in.content
    if "published_slug" in post_in.model_fields_set:
        post.published_slug = post_in.published_slug
    if post_in.authors is not None:
        author_usernames = list(dict.fromkeys(post_in.authors))
        authors = (
            db.query(UserModel)
            .filter(UserModel.username.in_(author_usernames))
            .all()
        )
        found_usernames = {user.username for user in authors}
        missing_usernames = [
            username for username in author_usernames if username not in found_usernames
        ]
        if missing_usernames:
            raise HTTPException(
                status_code=400,
                detail=f"존재하지 않는 작성자입니다: {', '.join(missing_usernames)}",
            )
        post.users = authors

    db.add(post)
    db.commit()
    db.refresh(post)
    post = (
        db.query(PostModel)
        .options(joinedload(PostModel.author), joinedload(PostModel.users))
        .filter(PostModel.id == post_id)
        .first()
    )
    return serialize_post(post, include_content=True, current_user=current_user)


@router.delete("/{post_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_post(
    post_id: int,
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    """
    게시글 삭제 API
    - 공동 편집자만 삭제 가능.
    """
    post = (
        db.query(PostModel)
        .options(joinedload(PostModel.users))
        .filter(PostModel.id == post_id)
        .first()
    )
    if post is None:
        raise HTTPException(status_code=404, detail="게시글을 찾을 수 없습니다.")
    if not can_edit_post(post, current_user):
        raise HTTPException(status_code=403, detail="공동 편집자만 게시글을 삭제할 수 있습니다.")

    if post.is_published or db.query(Publication).filter(Publication.post_id == post.id).first():
        raise HTTPException(409, "발행 이력이 있는 글의 삭제는 발행 취소 흐름 구현 후 지원합니다.")

    db.delete(post)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)

@router.post("/{post_id}/views")
def increase_view_count(
    post_id: int,
    db: Session = Depends(get_db)
):
    """
    게시글 조회수 증가 API
    """
    post = db.query(PostModel).filter(PostModel.id == post_id).first()
    
    if post is None:
        raise HTTPException(status_code=404, detail="게시글을 찾을 수 없습니다.")
        
    post.views += 1

    db.add(post)
    db.commit()
    
    db.refresh(post)
    
    return {"views": post.views}

@router.get("/{post_id}/views")
def get_view_count(
    post_id: int,
    db: Session = Depends(get_db)
):
    """
    게시글 조회수 조회 API
    """
    post = db.query(PostModel).filter(PostModel.id == post_id).first()
    
    if post is None:
        raise HTTPException(status_code=404, detail="게시글을 찾을 수 없습니다.")
    
    return {"views": post.views}
