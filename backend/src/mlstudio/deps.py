from __future__ import annotations

import os
from typing import Any

from fastapi import HTTPException
from starlette.requests import Request

from .auth import LoginLimiter, client_ip
from .graph import Graph, validate_graph
from .storage import Store


def auth_required() -> bool:
    raw = os.environ.get("MLSTUDIO_AUTH_REQUIRED", "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def request_user(request: Request) -> dict[str, Any]:
    user = getattr(request.state, "user", None)
    if not user:
        raise HTTPException(401, "Требуется вход")
    return user


def require_admin(request: Request) -> dict[str, Any]:
    user = request_user(request)
    if user.get("role") != "admin":
        raise HTTPException(403, "Недостаточно прав")
    return user


class AppContext:
    """Shared dependencies and permission helpers for API routers."""

    def __init__(self, store: Store, login_limiter: LoginLimiter, require_auth: bool) -> None:
        self.store = store
        self.login_limiter = login_limiter
        self.auth_required = require_auth

    def is_admin(self, user: dict[str, Any]) -> bool:
        return user.get("role") == "admin"

    def require_session(self, request: Request) -> dict[str, Any]:
        user = request_user(request)
        if not getattr(request.state, "session", None):
            raise HTTPException(403, "Действие доступно только из сеанса входа, не из API-токена")
        return user

    def audit_event(
        self,
        request: Request,
        action: str,
        target: str | None = None,
        detail: str | None = None,
        project_id: str | None = None,
    ) -> None:
        user = getattr(request.state, "user", None) or {}
        if project_id is None and action.startswith("project."):
            project_id = target
        self.store.add_audit(
            user.get("username"),
            action,
            target=target,
            detail=detail,
            ip=client_ip(request.scope),
            project_id=project_id,
        )

    def team_role(
        self, request: Request, team_id: str, allowed: tuple[str, ...] | None = None
    ) -> str:
        user = request_user(request)
        if self.is_admin(user):
            role = "owner"
        else:
            role = self.store.user_team_roles(user["id"]).get(team_id)
        if role is None:
            raise HTTPException(403, "Нет доступа к команде")
        if allowed and role not in allowed:
            raise HTTPException(403, "Недостаточно прав в команде")
        return role

    def project_role(self, request: Request, project: dict[str, Any]) -> str:
        user = request_user(request)
        if self.is_admin(user):
            role = "owner"
        else:
            role = self.store.user_team_roles(user["id"]).get(project.get("team_id") or "default")
        if role is None:
            raise HTTPException(403, "Нет доступа к проекту")
        return role

    def require_project_role(
        self,
        request: Request,
        project: dict[str, Any],
        allowed: tuple[str, ...] = ("owner", "editor"),
    ) -> str:
        role = self.project_role(request, project)
        if role not in allowed:
            raise HTTPException(403, "Недостаточно прав: роль наблюдателя только для чтения")
        return role

    def require_contributor(self, request: Request) -> dict[str, Any]:
        user = request_user(request)
        if self.is_admin(user):
            return user
        roles = self.store.user_team_roles(user["id"]).values()
        if not any(r in ("owner", "editor") for r in roles):
            raise HTTPException(403, "Недостаточно прав: роль наблюдателя только для чтения")
        return user

    def accessible_team_ids(self, request: Request) -> set[str] | None:
        user = request_user(request)
        if self.is_admin(user):
            return None
        return set(self.store.user_team_roles(user["id"]).keys())

    def connection_for_user(
        self,
        request: Request,
        connection_id: str,
        allowed: tuple[str, ...] = ("owner", "editor", "viewer"),
    ) -> dict[str, Any]:
        conn = self.store.get_connection(connection_id)
        if not conn:
            raise HTTPException(404, "Подключение не найдено")
        self.team_role(request, conn.get("team_id") or "default", allowed)
        return conn

    def model_for_user(
        self,
        request: Request,
        model_id: str,
        allowed: tuple[str, ...] = ("owner", "editor", "viewer"),
    ) -> dict[str, Any]:
        record = self.store.get_model(model_id)
        if not record:
            raise HTTPException(404, "Модель не найдена")
        service_token = getattr(request.state, "service_token", None)
        if service_token:
            if service_token.get("model_id") and service_token["model_id"] != model_id:
                raise HTTPException(403, "Сервисный токен не имеет доступа к этой модели")
            if (record.get("team_id") or "default") != service_token.get("team_id"):
                raise HTTPException(403, "Сервисный токен не имеет доступа к этой модели")
            return record
        self.team_role(request, record.get("team_id") or "default", allowed)
        return record

    def project_view(self, project: dict[str, Any], request: Request) -> dict[str, Any]:
        data = dict(project)
        data["my_role"] = self.project_role(request, project)
        data["lock"] = self.store.get_project_lock(project["id"])
        return data

    def run_or_404(self, run_id: str) -> dict[str, Any]:
        run = self.store.get_run(run_id)
        if not run:
            raise HTTPException(404, "Запуск не найден")
        return run

    def check_run_access(
        self,
        run: dict[str, Any],
        request: Request,
        allowed: tuple[str, ...] = ("owner", "editor", "viewer"),
    ) -> dict[str, Any]:
        project = self.store.get_project(run["project_id"])
        if not project:
            if self.is_admin(request_user(request)):
                return {"my_role": "owner"}
            raise HTTPException(404, "Проект не найден")
        role = self.project_role(request, project)
        if role not in allowed:
            raise HTTPException(403, "Недостаточно прав")
        return project

    def project_or_404(self, project_id: str) -> dict[str, Any]:
        project = self.store.get_project(project_id)
        if not project:
            raise HTTPException(404, "Проект не найден")
        return project

    def validate_project(self, project: dict[str, Any]) -> dict[str, Any]:
        graph = Graph.model_validate(project["graph"])
        return validate_graph(graph, self.store, team_id=project.get("team_id") or "default")

    def model_eval_metrics(self, record: dict[str, Any]) -> dict[str, Any]:
        run_id = record.get("run_id")
        node_id = record.get("node_id")
        if not run_id or not node_id:
            return {}
        graph = self.store.get_run_graph(run_id) or {}
        nodes = {n.get("id"): n for n in graph.get("nodes") or []}
        eval_ids = [
            e.get("target")
            for e in graph.get("edges") or []
            if e.get("source") == node_id
            and e.get("sourceHandle") == "model"
            and (nodes.get(e.get("target")) or {}).get("type") == "evaluate"
        ]
        run = self.store.get_run(run_id)
        if not run:
            return {}
        metrics: dict[str, Any] = {}
        for eid in eval_ids:
            node_run = (run.get("nodes") or {}).get(eid) or {}
            if node_run.get("metrics"):
                metrics = node_run["metrics"]
                break
        return metrics
