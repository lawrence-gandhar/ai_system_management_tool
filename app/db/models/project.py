import uuid
from datetime import date, datetime
from enum import StrEnum

from sqlalchemy import CheckConstraint, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.types import utcnow
from app.db.base import Base, TimestampMixin
from app.db.models.user import User


class Visibility(StrEnum):
    PRIVATE = "private"
    STAFF = "staff"


class Permission(StrEnum):
    VIEW = "view"
    EDIT = "edit"


class ReadmeSource(StrEnum):
    MANUAL = "manual"
    UPLOAD = "upload"
    GITHUB = "github"


class Project(TimestampMixin, Base):
    __tablename__ = "projects"
    __table_args__ = (
        UniqueConstraint("owner_id", "name", name="uq_projects_owner_id_name"),
        CheckConstraint("visibility in ('private','staff')", name="visibility"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(String(1000), default="")
    github_url: Mapped[str] = mapped_column(String(300))
    visibility: Mapped[str] = mapped_column(String(16), default=Visibility.PRIVATE)
    owner: Mapped[User] = relationship(lazy="selectin")


class ProjectMember(Base):
    __tablename__ = "project_members"
    __table_args__ = (CheckConstraint("permission in ('view','edit')", name="permission"),)

    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True, index=True)
    permission: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    user: Mapped[User] = relationship(lazy="selectin")


class ProjectReadme(TimestampMixin, Base):
    __tablename__ = "project_readmes"
    __table_args__ = (
        UniqueConstraint("project_id", "filename", name="uq_project_readmes_project_id_filename"),
        CheckConstraint("source in ('manual','upload','github')", name="source"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    filename: Mapped[str] = mapped_column(String(120))
    content: Mapped[str] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(16))
    version: Mapped[int] = mapped_column()

    __mapper_args__ = {"version_id_col": version}


class ProjectActivity(Base):
    """State of the last commit history refresh of a project's repository."""

    __tablename__ = "project_activity"

    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True)
    repository_url: Mapped[str] = mapped_column(String(300))
    last_commit_at: Mapped[datetime | None]
    fetched_at: Mapped[datetime | None]
    attempted_at: Mapped[datetime]
    error: Mapped[str | None] = mapped_column(String(300))


class ProjectCommitDay(Base):
    """Non-merge commits by one author on one UTC day."""

    __tablename__ = "project_commit_days"

    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True)
    author_email: Mapped[str] = mapped_column(String(320), primary_key=True)
    day: Mapped[date] = mapped_column(primary_key=True, index=True)
    author_name: Mapped[str] = mapped_column(String(200))
    commits: Mapped[int]
