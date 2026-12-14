from datetime import datetime

from sqlalchemy import BigInteger, Column, DateTime, ForeignKey, Integer, JSON, String

from app.db.database import Base


class Publication(Base):
    __tablename__ = "publications"

    id = Column(String(32), primary_key=True)
    post_id = Column(Integer, ForeignKey("posts.id"), nullable=False, index=True)
    slug = Column(String(255), nullable=False)
    status = Column(String(32), nullable=False)
    # A single active deployment prevents concurrent full-site snapshots losing posts.
    active_slot = Column(Integer, unique=True, nullable=True)
    snapshot = Column(JSON, nullable=False)
    content_sha = Column(String(40), nullable=True)
    run_id = Column(BigInteger, nullable=True)
    error = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=datetime.now, nullable=False)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now, nullable=False)
