from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import os
import re
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote

from starlette.datastructures import MutableHeaders
from starlette.requests import Request

from .api_errors import error_payload
from .storage import Store, now_iso

SESSION_COOKIE = "mlstudio_session"
CSRF_HEADER = "x-csrf-token"
PUBLIC_PATHS = {
    "/api/health",
    "/api/auth/status",
    "/api/auth/login",
    "/api/auth/setup",
}
PROTECTED_PREFIXES = ("/api/", "/openapi.json", "/docs", "/redoc")
SERVICE_TOKEN_PREFIX = "mlsvc_"
SERVICE_PREDICT_RE = re.compile(r"^/api/models/([^/]+)/(?:predict|predict/csv|predict/batch)$")


def invite_signup_enabled() -> bool:
    return os.environ.get("MLSTUDIO_INVITE_SIGNUP", "").strip().lower() in ("1", "true", "yes", "on")


def is_public_invite_path(path: str, method: str) -> bool:
    parts = path.split("/")
    if method == "GET":
        return len(parts) == 4 and parts[1] == "api" and parts[2] == "invites" and bool(parts[3])
    if method == "POST":
        return (
            len(parts) == 5
            and parts[1] == "api"
            and parts[2] == "invites"
            and bool(parts[3])
            and parts[4] == "register"
        )
    return False


def _service_token_expired(expires_at: str | None) -> bool:
    if not expires_at:
        return False
    try:
        parsed = datetime.fromisoformat(str(expires_at).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed <= datetime.now(timezone.utc)
    except ValueError:
        return False
SCrypt_N = 2**14
SCrypt_R = 8
SCrypt_P = 1
SCRYPT_DKLEN = 32
MAX_PASSWORD_LEN = 256
MIN_PASSWORD_LEN = 10
USERNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{2,31}$")


def validate_username(username: str) -> str:
    value = (username or "").strip()
    if not USERNAME_RE.fullmatch(value):
        raise ValueError("Логин: от 3 до 32 символов, буквы, цифры, точка, дефис или подчёркивание")
    return value


def validate_password(password: str, username: str = "") -> str:
    if not isinstance(password, str) or len(password) < MIN_PASSWORD_LEN:
        raise ValueError(f"Пароль должен быть не короче {MIN_PASSWORD_LEN} символов")
    if len(password) > MAX_PASSWORD_LEN:
        raise ValueError(f"Пароль слишком длинный (максимум {MAX_PASSWORD_LEN} символов)")
    if username and password.lower() == username.lower():
        raise ValueError("Пароль не должен совпадать с логином")
    return password


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=SCrypt_N,
        r=SCrypt_R,
        p=SCrypt_P,
        dklen=SCRYPT_DKLEN,
    )
    return "$".join(
        [
            "scrypt",
            str(SCrypt_N),
            str(SCrypt_R),
            str(SCrypt_P),
            base64.b64encode(salt).decode("ascii"),
            base64.b64encode(digest).decode("ascii"),
        ]
    )


DUMMY_HASH = hash_password(secrets.token_urlsafe(12))


def verify_password(password: str, encoded: str) -> bool:
    try:
        scheme, n, r, p, salt_b64, digest_b64 = encoded.split("$")
        if scheme != "scrypt":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(digest_b64)
        actual = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=len(expected),
        )
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def session_hours() -> float:
    try:
        value = float(os.environ.get("MLSTUDIO_SESSION_HOURS", "12"))
    except ValueError:
        value = 12.0
    return min(max(value, 0.1), 720.0)


def create_session(
    store: Store, user_id: str, ip: str | None = None, user_agent: str | None = None
) -> tuple[str, str, str]:
    token = secrets.token_urlsafe(32)
    csrf = secrets.token_urlsafe(24)
    expires = (datetime.now(timezone.utc) + timedelta(hours=session_hours())).isoformat(timespec="seconds")
    store.purge_expired_sessions()
    ua = (user_agent or "")[:300] or None
    store.add_session(hash_token(token), user_id, csrf, expires, ip=ip or None, user_agent=ua)
    return token, csrf, expires


def set_session_cookie(response: Any, token: str, request: Request | None = None) -> None:
    secure = os.environ.get("MLSTUDIO_COOKIE_SECURE", "").strip().lower() in ("1", "true", "yes")
    if not secure and request is not None:
        proto = request.headers.get("x-forwarded-proto", request.url.scheme).split(",")[0].strip().lower()
        secure = proto == "https"
    response.set_cookie(
        key=SESSION_COOKIE,
        value=token,
        max_age=int(session_hours() * 3600),
        httponly=True,
        secure=secure,
        samesite="strict",
        path="/",
    )


def clear_session_cookie(response: Any) -> None:
    response.delete_cookie(key=SESSION_COOKIE, path="/")


def request_token(request: Request) -> tuple[str | None, str]:
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        token = header[7:].strip()
        if token:
            return token, "bearer"
    cookie = request.cookies.get(SESSION_COOKIE)
    if cookie:
        return cookie, "cookie"
    return None, ""


def ensure_bootstrap_token(store: Store) -> str:
    env_token = os.environ.get("MLSTUDIO_BOOTSTRAP_TOKEN", "").strip()
    if env_token:
        return env_token
    path = store.data_dir / "bootstrap_token"
    if path.is_file():
        token = path.read_text(encoding="utf-8").strip()
        if token:
            return token
    token = secrets.token_urlsafe(24)
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(token)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return token


def remove_bootstrap_token(store: Store) -> None:
    try:
        (store.data_dir / "bootstrap_token").unlink()
    except FileNotFoundError:
        pass
    except OSError:
        pass


class LoginLimiter:
    def __init__(self, max_failures: int = 5, window_seconds: int = 300, lock_seconds: int = 300):
        self.max_failures = max_failures
        self.window_seconds = window_seconds
        self.lock_seconds = lock_seconds
        self._entries: dict[str, list[float]] = {}
        self._locked_until: dict[str, float] = {}
        self._lock = threading.Lock()

    def retry_after(self, key: str) -> int:
        now = time.monotonic()
        with self._lock:
            until = self._locked_until.get(key, 0.0)
            if until > now:
                return max(1, int(until - now) + 1)
            self._locked_until.pop(key, None)
            return 0

    def fail(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            attempts = [t for t in self._entries.get(key, []) if now - t <= self.window_seconds]
            attempts.append(now)
            self._entries[key] = attempts
            if len(attempts) >= self.max_failures:
                self._locked_until[key] = now + self.lock_seconds
                self._entries.pop(key, None)

    def reset(self, key: str) -> None:
        with self._lock:
            self._entries.pop(key, None)
            self._locked_until.pop(key, None)


def audit_safe_path(path: str) -> str:
    """Redact one-time invite tokens from audited request paths."""
    marker = "/api/invites/"
    if path.startswith(marker):
        rest = path[len(marker):]
        segment, sep, tail = rest.partition("/")
        if segment and segment != "accept":
            return marker + "[redacted]" + (sep + tail if sep else "")
    return path


def client_ip(scope: dict[str, Any]) -> str:
    """Client IP; trusts proxy headers only when MLSTUDIO_TRUST_PROXY is enabled."""
    trust = os.environ.get("MLSTUDIO_TRUST_PROXY", "").strip().lower() in ("1", "true", "yes", "on")
    if trust:
        headers = {k.lower(): v for k, v in (scope.get("headers") or [])}
        candidates: list[str] = []
        raw_xff = headers.get(b"x-forwarded-for")
        if raw_xff:
            parts = [part.strip() for part in raw_xff.decode("latin-1").split(",")]
            candidates.extend(reversed(parts))
        raw_real = headers.get(b"x-real-ip")
        if raw_real:
            candidates.append(raw_real.decode("latin-1").strip())
        for candidate in candidates:
            try:
                return str(ipaddress.ip_address(candidate))
            except ValueError:
                continue
    client = scope.get("client") or ()
    return str(client[0]) if client else ""


async def _send_json(send: Any, status: int, detail: str, code: str | None = None) -> None:
    import json

    body = json.dumps(error_payload(status, detail, code), ensure_ascii=False).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json; charset=utf-8"),
                (b"content-length", str(len(body)).encode("ascii")),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


class AuthMiddleware:
    """ASGI auth, CSRF and audit middleware."""

    def __init__(self, app: Any, store: Store, required: bool):
        self.app = app
        self.store = store
        self.required = required

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        method = scope.get("method", "GET").upper()
        state = dict(scope.get("state") or {})
        scope["state"] = state

        if not self.required:
            state["user"] = {
                "id": "local",
                "username": "local",
                "role": "admin",
                "disabled": False,
                "created_at": None,
                "last_login_at": None,
            }
            await self._run_audited(scope, receive, send)
            return

        protected = any(path == p or path.startswith(p) for p in PROTECTED_PREFIXES)
        if not protected or path in PUBLIC_PATHS or method == "OPTIONS" or is_public_invite_path(path, method):
            await self._run_audited(scope, receive, send)
            return

        request = Request(scope)
        token, via = request_token(request)
        if via == "bearer" and token and token.startswith(SERVICE_TOKEN_PREFIX):
            await self._handle_service_token(scope, receive, send, method, path, token)
            return
        token_hash = hash_token(token) if token else ""
        session = self.store.get_session(token_hash) if token_hash else None
        if not session and token_hash and via == "bearer":
            api_token = self.store.use_api_token(token_hash)
            if api_token:
                state["user"] = api_token["user"]
                state["api_token"] = api_token
                await self._run_audited(scope, receive, send)
                return
        if not session:
            await _send_json(send, 401, "Требуется вход")
            return
        state["user"] = session["user"]
        state["session"] = session
        if method not in ("GET", "HEAD", "OPTIONS") and via == "cookie":
            provided = request.headers.get(CSRF_HEADER, "")
            if not provided or not hmac.compare_digest(provided, session["csrf_token"]):
                self._audit_permission_denied(scope, "reason=csrf")
                await _send_json(send, 403, "Неверный или отсутствующий CSRF-токен", "CSRF")
                return
        await self._run_audited(scope, receive, send)

    async def _handle_service_token(
        self, scope: dict[str, Any], receive: Any, send: Any, method: str, path: str, token: str
    ) -> None:
        state = scope["state"]
        svc = self.store.get_service_token_by_hash(hash_token(token))
        if not svc or svc.get("revoked_at") or _service_token_expired(svc.get("expires_at")):
            await _send_json(send, 401, "Неверный или просроченный сервисный токен")
            return

        async def deny(message: str, reason: str, target: str | None = None) -> None:
            try:
                self.store.add_audit(
                    actor=f"service_token:{svc['name']}",
                    action="auth.permission_denied",
                    target=(target or audit_safe_path(path))[:300],
                    detail=f"method={method} reason={reason}",
                    ip=client_ip(scope),
                )
            except Exception:
                pass
            await _send_json(send, 403, message)

        match = SERVICE_PREDICT_RE.fullmatch(path) if method == "POST" else None
        if not match:
            await deny("Сервисный токен не имеет доступа к этому ресурсу", "service_token_scope")
            return
        model_id = match.group(1)
        if svc.get("model_id") and svc["model_id"] != model_id:
            await deny("Сервисный токен не имеет доступа к этой модели", "service_token_model_mismatch", model_id)
            return
        record = self.store.get_model(model_id)
        if record is None:
            await _send_json(send, 404, "Модель не найдена")
            return
        if (record.get("team_id") or "default") != svc.get("team_id"):
            await deny("Сервисный токен не имеет доступа к этой модели", "service_token_team_mismatch", model_id)
            return
        state["service_token"] = {
            "id": svc["id"],
            "team_id": svc["team_id"],
            "model_id": svc.get("model_id"),
            "name": svc["name"],
            "created_by": svc.get("created_by"),
            "created_at": svc.get("created_at"),
            "expires_at": svc.get("expires_at"),
        }
        self.store.mark_service_token_used(svc["id"])
        try:
            self.store.add_audit(
                actor=f"service_token:{svc['name']}",
                action="service_token.used",
                target=model_id,
                detail=f"token_id={svc['id']} name={svc['name']} path={path}",
                ip=client_ip(scope),
            )
        except Exception:
            pass
        await self._run_audited(scope, receive, send)

    def _audit_permission_denied(self, scope: dict[str, Any], suffix: str = "status=403") -> None:
        try:
            state = scope.get("state") or {}
            user = state.get("user") or {}
            method = scope.get("method", "GET").upper()
            self.store.add_audit(
                actor=user.get("username") or "anonymous",
                action="auth.permission_denied",
                target=audit_safe_path(scope.get("path", ""))[:300],
                detail=f"method={method} {suffix}",
                ip=client_ip(scope),
            )
        except Exception:
            pass

    async def _run_audited(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        method = scope.get("method", "GET").upper()
        path = scope.get("path", "")
        status_holder = {"status": 0}

        async def send_wrapper(message: dict[str, Any]) -> None:
            if message.get("type") == "http.response.start":
                status_holder["status"] = int(message.get("status", 0))
            await send(message)

        await self.app(scope, receive, send_wrapper)
        status = status_holder["status"]
        if method in ("GET", "HEAD", "OPTIONS") or not path.startswith("/api/") or not status:
            return
        if status == 403:
            if path != "/api/auth/setup":
                self._audit_permission_denied(scope, f"status={status}")
            return
        if path.startswith("/api/auth/"):
            return
        state = scope.get("state") or {}
        user = state.get("user") or {}
        actor = user.get("username") or "anonymous"
        try:
            self.store.add_audit(
                actor=actor,
                action=f"api.{method.lower()}",
                target=audit_safe_path(path)[:300],
                detail=f"status={status}",
                ip=client_ip(scope),
            )
        except Exception:
            pass


class SecurityHeadersMiddleware:
    CSP = (
        "default-src 'self'; "
        "script-src 'self'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; "
        "font-src 'self' data:; "
        "connect-src 'self'; "
        "object-src 'none'; "
        "base-uri 'self'; "
        "frame-ancestors 'none'; "
        "form-action 'self'"
    )

    def __init__(self, app: Any):
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        is_api = path.startswith("/api/")
        is_docs = path in ("/docs", "/redoc", "/openapi.json")
        scheme = str(scope.get("scheme") or "http")

        async def send_wrapper(message: dict[str, Any]) -> None:
            if message.get("type") == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers.setdefault("X-Content-Type-Options", "nosniff")
                headers.setdefault("X-Frame-Options", "DENY")
                headers.setdefault("Referrer-Policy", "no-referrer")
                headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
                headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
                if not is_docs:
                    headers.setdefault("Content-Security-Policy", self.CSP)
                if is_api:
                    headers.setdefault("Cache-Control", "no-store")
                if scheme == "https":
                    headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
            await send(message)

        await self.app(scope, receive, send_wrapper)


def cleanup_temp_name(name: str) -> str:
    return quote(name, safe="")
