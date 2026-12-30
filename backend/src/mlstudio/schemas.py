from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class ProjectCreate(BaseModel):
    name: str = "Новый проект"
    team_id: str | None = None


class RenameBody(BaseModel):
    name: str


class ProjectTransferBody(BaseModel):
    team_id: str


class DuplicateBody(BaseModel):
    name: str = ""


class RunBody(BaseModel):
    target_node_id: str | None = None
    refresh_sources: bool = False
    refresh_checkpoints: list[str] = Field(default_factory=list)


class ModelUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    tags: list[str] | None = None


class ConnectionCreate(BaseModel):
    name: str
    kind: str = "sqlite"
    host: str | None = None
    port: Any = None
    database: str | None = None
    username: str | None = None
    password_env: str | None = None
    options: Any = None
    team_id: str | None = None


class SetupBody(BaseModel):
    username: str
    password: str
    bootstrap_token: str


class LoginBody(BaseModel):
    username: str
    password: str


class ApiTokenCreate(BaseModel):
    name: str
    expires_days: int | None = None


class ChangePasswordBody(BaseModel):
    current_password: str
    new_password: str


class UserCreateBody(BaseModel):
    username: str
    password: str
    role: str = "member"
    team_id: str | None = None
    team_role: str = "editor"


class TeamCreateBody(BaseModel):
    name: str


class TeamMemberBody(BaseModel):
    user_id: str
    role: str = "editor"


class TeamRoleBody(BaseModel):
    role: str


class CommentBody(BaseModel):
    text: str


class HostBody(BaseModel):
    name: str
    host: str
    port: int = 22
    username: str
    identity_file: str | None = None
    remote_dir: str
    description: str = ""
    team_id: str | None = None


class HostFileBody(BaseModel):
    filename: str
    content_base64: str


class HostRunBody(BaseModel):
    project_id: str
    timeout_seconds: int = 300


class UserUpdateBody(BaseModel):
    role: str | None = None
    disabled: bool | None = None
    password: str | None = None
