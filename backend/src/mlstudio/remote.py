from __future__ import annotations

import base64
import binascii
import os
import re
import shlex
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

MAX_FILE_BYTES = 16 * 1024 * 1024
MAX_SCRIPT_BYTES = 64 * 1024 * 1024
MAX_OUTPUT = 64 * 1024
_SAFE_HOST = re.compile(r"^[A-Za-z0-9._:\[\]-]+$")
_SAFE_USER = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]*$")
_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_SAFE_REMOTE_DIR = re.compile(r"^/[A-Za-z0-9._/-]+$")


class RemoteError(Exception):
    pass


def validate_remote_dir(remote_dir: str) -> str:
    value = str(remote_dir or "").strip()
    if (
        not value
        or not _SAFE_REMOTE_DIR.match(value)
        or ".." in value.split("/")
        or len(value) > 500
    ):
        raise RemoteError("Удалённый каталог должен быть абсолютным путём без пробелов и спецсимволов")
    return value


def validate_host_fields(fields: dict[str, Any]) -> dict[str, Any]:
    name = str(fields.get("name") or "").strip()
    if not name or len(name) > 100:
        raise RemoteError("Укажите имя машины (до 100 символов)")
    host = str(fields.get("host") or "").strip()
    if not host or host.startswith("-") or len(host) > 255 or not _SAFE_HOST.match(host):
        raise RemoteError("Некорректный адрес машины")
    try:
        port = int(fields.get("port") or 22)
    except (TypeError, ValueError):
        raise RemoteError("Порт должен быть числом 1..65535")
    if not 1 <= port <= 65535:
        raise RemoteError("Порт должен быть числом 1..65535")
    username = str(fields.get("username") or "").strip()
    if not _SAFE_USER.match(username):
        raise RemoteError("Некорректное имя пользователя SSH")
    remote_dir = validate_remote_dir(fields.get("remote_dir") or "")
    identity_file = str(fields.get("identity_file") or "").strip() or None
    if identity_file is not None:
        path = Path(identity_file)
        if not path.is_absolute() or not path.is_file():
            raise RemoteError("Файл ключа должен существовать и иметь абсолютный путь")
        try:
            mode = path.stat().st_mode & 0o777
        except OSError as exc:
            raise RemoteError(f"Нет доступа к файлу ключа: {exc}") from exc
        if mode & 0o077:
            raise RemoteError("Права файла ключа слишком широкие: нужно chmod 600")
    description = str(fields.get("description") or "").strip()[:500]
    return {
        "name": name,
        "host": host,
        "port": port,
        "username": username,
        "identity_file": identity_file,
        "remote_dir": remote_dir,
        "description": description,
    }


def validate_filename(filename: str) -> str:
    name = str(filename or "").strip()
    if not _SAFE_NAME.match(name) or len(name) > 150 or name in (".", ".."):
        raise RemoteError("Недопустимое имя файла (разрешены буквы, цифры, точка, дефис, подчёркивание)")
    return name


def safe_remote_path(remote_dir: str, filename: str) -> str:
    base = validate_remote_dir(remote_dir)
    name = validate_filename(filename)
    path = base.rstrip("/") + "/" + name
    if ".." in path.split("/") or path.split("/")[0] != "":
        raise RemoteError("Путь выходит за пределы удалённого каталога")
    return path


def known_hosts_path() -> Path:
    env = os.environ.get("MLSTUDIO_SSH_KNOWN_HOSTS")
    if env:
        return Path(env)
    return Path(os.environ.get("MLSTUDIO_DATA_DIR", "data")) / "known_hosts"


class SshTransport:
    """Safe fixed-argument SSH/SCP transport: no shell, strict host key checking, key/agent only."""

    def __init__(self, host: dict[str, Any], known_hosts: Path | None = None, timeout: int = 30):
        self.host = host
        self.known_hosts = known_hosts or known_hosts_path()
        self.timeout = timeout

    def _common_opts(self) -> list[str]:
        if not self.known_hosts.is_file():
            raise RemoteError(
                f"Нет файла known_hosts ({self.known_hosts}). Добавьте ключ машины через ssh-keyscan вручную."
            )
        opts = [
            "-o", "BatchMode=yes",
            "-o", "StrictHostKeyChecking=yes",
            "-o", f"UserKnownHostsFile={self.known_hosts}",
            "-o", "ConnectTimeout=10",
            "-o", "ServerAliveInterval=15",
            "-o", "LogLevel=ERROR",
        ]
        identity = self.host.get("identity_file")
        if identity:
            opts += ["-i", str(identity), "-o", "IdentitiesOnly=yes"]
        return opts

    def destination(self) -> str:
        return f"{self.host['username']}@{self.host['host']}"

    def ssh_args(self, remote_command: list[str]) -> list[str]:
        return ["ssh", *self._common_opts(), "-p", str(self.host["port"]), self.destination(), "--", *remote_command]

    def scp_args(self, direction: str, local_path: str, remote_path: str) -> list[str]:
        target = f"{self.destination()}:{remote_path}"
        opts = self._common_opts()
        base = ["scp", "-q", "-P", str(self.host["port"]), *opts]
        if direction == "upload":
            return [*base, local_path, target]
        return [*base, target, local_path]

    def _exec(self, args: list[str], timeout: int | None = None) -> tuple[int, str, str]:
        try:
            proc = subprocess.run(
                args,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=timeout or self.timeout,
                check=False,
                shell=False,
            )
        except FileNotFoundError as exc:
            raise RemoteError("SSH-клиент не установлен на сервере ML Studio") from exc
        except subprocess.TimeoutExpired:
            return 124, "", f"Операция превысила лимит времени ({timeout or self.timeout} с)"
        return proc.returncode, (proc.stdout or "")[:MAX_OUTPUT], (proc.stderr or "")[:MAX_OUTPUT]

    def test(self) -> dict[str, Any]:
        rc, out, err = self._exec(self.ssh_args(["true"]), timeout=15)
        return {"ok": rc == 0, "exit_code": rc, "stdout": out, "stderr": err}

    def list_files(self) -> list[str]:
        base = validate_remote_dir(self.host.get("remote_dir") or "")
        cmd = ["ls", "-1", "--", base]
        rc, out, err = self._exec(self.ssh_args(cmd), timeout=15)
        if rc != 0:
            raise RemoteError(f"Не удалось получить список файлов: {err.strip() or 'код ' + str(rc)}")
        names = []
        for line in out.splitlines():
            line = line.strip()
            if _SAFE_NAME.match(line) and line not in (".", ".."):
                names.append(line)
        return names[:500]

    def upload_file(self, local_path: Path, filename: str) -> None:
        remote = safe_remote_path(self.host.get("remote_dir") or "", filename)
        rc, _out, err = self._exec(self.scp_args("upload", str(local_path), remote), timeout=60)
        if rc != 0:
            raise RemoteError(f"Загрузка не удалась: {err.strip() or 'код ' + str(rc)}")

    def download_file(self, filename: str, local_path: Path) -> None:
        remote = safe_remote_path(self.host.get("remote_dir") or "", filename)
        rc, _out, err = self._exec(self.scp_args("download", str(local_path), remote), timeout=60)
        if rc != 0:
            raise RemoteError(f"Скачивание не удалось: {err.strip() or 'код ' + str(rc)}")
    def remove_file(self, filename: str) -> None:
        remote = safe_remote_path(self.host.get("remote_dir") or "", filename)
        rc, _out, err = self._exec(self.ssh_args(["rm", "-f", "--", remote]), timeout=30)
        if rc != 0:
            raise RemoteError(f"Не удалось удалить файл: {err.strip() or 'код ' + str(rc)}")

    def run_python_file(self, filename: str, args: list[str] | None = None, timeout: int = 300) -> dict[str, Any]:
        remote = safe_remote_path(self.host.get("remote_dir") or "", filename)
        remote_command = ["python3", remote, *[str(a) for a in (args or [])]]
        started = time.monotonic()
        rc, out, err = self._exec(self.ssh_args(remote_command), timeout=timeout)
        return {
            "exit_code": rc,
            "stdout": out,
            "stderr": err,
            "duration_seconds": round(time.monotonic() - started, 3),
        }


def decode_upload(content_base64: str) -> bytes:
    try:
        data = base64.b64decode(content_base64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise RemoteError("Содержимое файла должно быть в base64") from exc
    if len(data) > MAX_FILE_BYTES:
        raise RemoteError("Файл больше 16 МБ")
    return data


def shell_join_safe(command: list[str]) -> str:
    """Only for logging; transport uses argument lists, never a shell."""
    return " ".join(shlex.quote(part) for part in command)
