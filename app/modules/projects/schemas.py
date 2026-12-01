import uuid
from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, EmailStr, Field, StringConstraints

from app.db.models import Permission, Visibility
from app.modules.projects.github import parse_repo_url

MAX_FILENAME = 120
FILENAME_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._ -]*\.([Mm][Dd]|[Mm][Aa][Rr][Kk][Dd][Oo][Ww][Nn])$"

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Description = Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)]
GitHubUrl = Annotated[str, Field(max_length=300), AfterValidator(lambda value: parse_repo_url(value).url)]
Filename = Annotated[str, StringConstraints(strip_whitespace=True, max_length=MAX_FILENAME, pattern=FILENAME_PATTERN)]
AccessName = Literal["view", "edit", "manage"]


class ProjectCreate(BaseModel):
    name: Name
    description: Description = ""
    github_url: GitHubUrl
    visibility: Visibility = Visibility.PRIVATE


class ProjectUpdate(BaseModel):
    name: Name | None = None
    description: Description | None = None
    github_url: GitHubUrl | None = None
    visibility: Visibility | None = None


class ProjectOut(BaseModel):
    id: uuid.UUID
    owner_id: uuid.UUID
    owner_email: str
    name: str
    description: str
    github_url: str
    visibility: Visibility
    access: AccessName
    created_at: datetime
    updated_at: datetime


class MemberSet(BaseModel):
    email: EmailStr
    permission: Permission


class MemberOut(BaseModel):
    user_id: uuid.UUID
    email: str
    full_name: str
    permission: Permission
    created_at: datetime


class ReadmeCreate(BaseModel):
    filename: Filename
    content: str


class ReadmeUpdate(BaseModel):
    content: str
    version: int = Field(ge=1)


class ReadmeImport(BaseModel):
    overwrite: bool = False


class ReadmeSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    filename: str
    source: str
    version: int
    created_at: datetime
    updated_at: datetime


class ReadmeOut(ReadmeSummary):
    content: str


class ActivityTotals(BaseModel):
    """Counts are null until the repository's history has been read at least once."""

    fetched_at: datetime | None = None
    attempted_at: datetime | None = None
    error: str | None = None
    last_commit_at: datetime | None = None
    commits_total: int | None = None
    commits_7d: int | None = None
    commits_30d: int | None = None


class Contributor(BaseModel):
    email: str
    name: str
    user_id: uuid.UUID | None = None
    commits_total: int = 0
    commits_7d: int = 0
    commits_30d: int = 0
    last_commit_on: date | None = None


class PersonActivity(Contributor):
    repositories: int = 0


class ProjectActivityOut(ActivityTotals):
    contributors: list[Contributor] | None = None


class ProjectActivityRow(ActivityTotals):
    project_id: uuid.UUID
    name: str
    owner_email: str
    github_url: str
    inactive: bool


class ActivityOverview(BaseModel):
    inactive_days: int
    projects: list[ProjectActivityRow]
    people: list[PersonActivity]
