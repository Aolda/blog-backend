from sqlalchemy import Boolean, JSON, Column, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import relationship
from datetime import datetime
from app.db.database import Base
from app.db.models.post_user import post_users


class Post(Base):
    __tablename__ = "posts"

    id = Column(Integer, primary_key=True, index=True)
    author_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    title = Column(String(255), nullable=True)
    description = Column(Text, nullable=True)
    tags = Column(JSON, nullable=True)
    image = Column(String(2048), nullable=True)
    content = Column(Text, nullable=True)
    is_published = Column(Boolean, nullable=False, default=False)
    published_slug = Column(String(255), nullable=True)
    published_snapshot = Column(JSON, nullable=True)
    views = Column(Integer, default=0)
    created_at = Column(DateTime, default=datetime.now)

    author = relationship("User", back_populates="authored_posts", foreign_keys=[author_id])
    users = relationship("User", secondary=post_users, back_populates="posts")
    images = relationship(
        "Image",
        back_populates="post",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
