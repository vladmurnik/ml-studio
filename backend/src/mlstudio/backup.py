from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import sys
import tarfile
import tempfile
import uuid
from pathlib import Path, PurePosixPath
from typing import Any

from . import __version__
from .migrations import MIGRATIONS
from .storage import Store, now_iso

BACKUP_FORMAT = "mlstudio-backup"
BACKUP_FORMAT_VERSION = 1
MANIFEST_NAME = "manifest.json"
DB_NAME = "app.db"
MODELS_PREFIX = "artifacts/models"
CHECKPOINTS_PREFIX = "checkpoints"
MAX_SUPPORTED_SCHEMA = max(version for version, _name, _fn in MIGRATIONS)


class BackupError(RuntimeError):
    pass


def default_data_dir() -> Path:
    root = Path(__file__).resolve().parents[3]
    return Path(os.environ.get("MLSTUDIO_DATA_DIR", root / "data"))


def _snapshot_db(source_path: Path, dest_path: Path) -> None:
    source = sqlite3.connect(source_path, timeout=30)
    try:
        dest = sqlite3.connect(dest_path)
        try:
            source.backup(dest)
        finally:
            dest.close()
    finally:
        source.close()


def _query_schema_version(db_path: Path) -> int:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        row = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()
    except sqlite3.Error as exc:
        raise BackupError(f"Не удалось прочитать версию схемы БД: {exc}") from exc
    finally:
        conn.close()
    return int(row[0] or 0) if row else 0


def _verify_db(db_path: Path) -> None:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        row = conn.execute("PRAGMA quick_check").fetchone()
    except sqlite3.Error as exc:
        raise BackupError(f"Повреждённый файл БД: {exc}") from exc
    finally:
        conn.close()
    if not row or row[0] != "ok":
        raise BackupError("Проверка целостности БД не пройдена")


def _copy_regular_files(src_dir: Path, dst_dir: Path) -> None:
    dst_dir.mkdir(parents=True, exist_ok=True)
    if not src_dir.is_dir():
        return
    for root, dirs, files in os.walk(src_dir, followlinks=False):
        root_path = Path(root)
        dirs[:] = sorted(d for d in dirs if not (root_path / d).is_symlink())
        for name in sorted(files):
            source = root_path / name
            if source.is_symlink() or not source.is_file():
                continue
            target = dst_dir / source.relative_to(src_dir)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)


def _add_tree(tar: tarfile.TarFile, source_dir: Path, arc_prefix: str) -> None:
    if not source_dir.is_dir():
        return
    for root, dirs, files in os.walk(source_dir, followlinks=False):
        root_path = Path(root)
        dirs[:] = sorted(d for d in dirs if not (root_path / d).is_symlink())
        for name in sorted(files):
            path = root_path / name
            if path.is_symlink() or not path.is_file():
                continue
            arcname = f"{arc_prefix}/{path.relative_to(source_dir).as_posix()}"
            tar.add(path, arcname=arcname, recursive=False)


def _validate_member(member: tarfile.TarInfo) -> str:
    name = member.name
    if not name or "\x00" in name or "\\" in name:
        raise BackupError(f"Недопустимое имя в архиве: {name!r}")
    path = PurePosixPath(name)
    if path.is_absolute():
        raise BackupError(f"Абсолютный путь в архиве запрещён: {name!r}")
    if not path.parts or any(part in ("", ".", "..") for part in path.parts):
        raise BackupError(f"Недопустимый путь в архиве: {name!r}")
    if member.issym() or member.islnk() or not (member.isfile() or member.isdir()):
        raise BackupError(f"Недопустимый тип элемента архива: {name!r}")
    normalized = path.as_posix()
    if normalized in (MANIFEST_NAME, DB_NAME):
        return normalized
    if normalized.startswith(MODELS_PREFIX + "/") or normalized.startswith(CHECKPOINTS_PREFIX + "/"):
        return normalized
    if member.isdir() and normalized in ("artifacts", MODELS_PREFIX, CHECKPOINTS_PREFIX):
        return normalized
    raise BackupError(f"Недопустимый путь в архиве: {name!r}")


def create_backup(
    out_path: str | Path,
    *,
    data_dir: str | Path | None = None,
    with_checkpoints: bool = False,
) -> dict[str, Any]:
    out = Path(out_path).expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    store = Store(data_dir) if data_dir is not None else Store()
    store.add_audit(
        "cli",
        "backup.create",
        target=str(out),
        detail=f"with_checkpoints={str(bool(with_checkpoints)).lower()}",
    )

    with tempfile.TemporaryDirectory(prefix="mlstudio-backup-") as tmp:
        staging = Path(tmp) / "stage"
        staging.mkdir()
        db_copy = staging / DB_NAME
        _snapshot_db(store.db_path, db_copy)
        schema_version = _query_schema_version(db_copy)
        if schema_version > MAX_SUPPORTED_SCHEMA:
            raise BackupError(
                f"Схема БД новее поддерживаемой: {schema_version} > {MAX_SUPPORTED_SCHEMA}"
            )
        _copy_regular_files(store.artifacts_root / "models", staging / "artifacts" / "models")
        includes = [DB_NAME, MODELS_PREFIX]
        if with_checkpoints:
            _copy_regular_files(store.checkpoint_root, staging / CHECKPOINTS_PREFIX)
            includes.append(CHECKPOINTS_PREFIX)
        manifest = {
            "format": BACKUP_FORMAT,
            "format_version": BACKUP_FORMAT_VERSION,
            "app_version": __version__,
            "created_at": now_iso(),
            "schema_version": schema_version,
            "with_checkpoints": bool(with_checkpoints),
            "includes": includes,
        }
        (staging / MANIFEST_NAME).write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        fd, tmp_name = tempfile.mkstemp(prefix=".mlstudio-backup-", suffix=".tmp", dir=out.parent)
        os.close(fd)
        try:
            with tarfile.open(tmp_name, "w:gz") as tar:
                tar.add(staging / MANIFEST_NAME, arcname=MANIFEST_NAME)
                tar.add(db_copy, arcname=DB_NAME)
                _add_tree(tar, staging / "artifacts" / "models", MODELS_PREFIX)
                if with_checkpoints:
                    _add_tree(tar, staging / CHECKPOINTS_PREFIX, CHECKPOINTS_PREFIX)
            os.replace(tmp_name, out)
        except Exception:
            Path(tmp_name).unlink(missing_ok=True)
            raise

    return {
        "archive": str(out),
        "schema_version": schema_version,
        "with_checkpoints": bool(with_checkpoints),
        "created_at": manifest["created_at"],
    }


def _load_manifest(path: Path) -> dict[str, Any]:
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BackupError(f"Некорректный manifest.json: {exc}") from exc
    if not isinstance(manifest, dict):
        raise BackupError("manifest.json должен быть объектом")
    if manifest.get("format") != BACKUP_FORMAT:
        raise BackupError("Неизвестный формат резервной копии")
    if manifest.get("format_version") != BACKUP_FORMAT_VERSION:
        raise BackupError(f"Неподдерживаемая версия формата: {manifest.get('format_version')!r}")
    schema_version = manifest.get("schema_version")
    if not isinstance(schema_version, int) or isinstance(schema_version, bool) or schema_version < 0:
        raise BackupError("manifest.json: некорректная schema_version")
    if schema_version > MAX_SUPPORTED_SCHEMA:
        raise BackupError(
            f"Схема БД в копии новее поддерживаемой: {schema_version} > {MAX_SUPPORTED_SCHEMA}"
        )
    if not isinstance(manifest.get("created_at"), str) or not manifest["created_at"]:
        raise BackupError("manifest.json: отсутствует created_at")
    if not isinstance(manifest.get("with_checkpoints"), bool):
        raise BackupError("manifest.json: некорректный with_checkpoints")
    return manifest


def _replace_file_atomic(source: Path, dest: Path) -> None:
    tmp = dest.parent / f".{dest.name}.restore-{uuid.uuid4().hex[:8]}"
    try:
        shutil.copy2(source, tmp)
        os.replace(tmp, dest)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def _replace_dir(source: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    stage = dest.parent / f".{dest.name}.restore-{uuid.uuid4().hex[:8]}"
    old = dest.parent / f".{dest.name}.old-{uuid.uuid4().hex[:8]}"
    try:
        if source.is_dir():
            shutil.copytree(source, stage)
        else:
            stage.mkdir(parents=True)
        had_old = dest.exists() or dest.is_symlink()
        if had_old:
            os.replace(dest, old)
        try:
            os.replace(stage, dest)
        except Exception:
            if had_old and old.exists() and not dest.exists():
                os.replace(old, dest)
            raise
        if had_old:
            if old.is_dir() and not old.is_symlink():
                shutil.rmtree(old, ignore_errors=True)
            else:
                old.unlink(missing_ok=True)
    finally:
        if stage.exists():
            shutil.rmtree(stage, ignore_errors=True)


def _remove_sqlite_sidecars(data_dir: Path) -> None:
    for name in ("app.db-wal", "app.db-shm"):
        (data_dir / name).unlink(missing_ok=True)


def restore_backup(archive_path: str | Path, *, data_dir: str | Path | None = None) -> dict[str, Any]:
    archive = Path(archive_path).expanduser().resolve()
    if not archive.is_file():
        raise BackupError(f"Архив не найден: {archive}")
    target_dir = Path(data_dir) if data_dir is not None else default_data_dir()

    with tempfile.TemporaryDirectory(prefix="mlstudio-restore-") as tmp:
        staging = Path(tmp) / "stage"
        staging.mkdir()
        try:
            with tarfile.open(archive, "r:*") as tar:
                entries: list[tuple[tarfile.TarInfo, str]] = []
                seen: set[str] = set()
                for member in tar.getmembers():
                    name = _validate_member(member)
                    if name in seen:
                        raise BackupError(f"Дублирующийся элемент архива: {name!r}")
                    seen.add(name)
                    entries.append((member, name))
                if MANIFEST_NAME not in seen or DB_NAME not in seen:
                    raise BackupError("В архиве отсутствуют manifest.json или app.db")
                for member, name in entries:
                    dest = staging / name
                    if member.isdir():
                        dest.mkdir(parents=True, exist_ok=True)
                        continue
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    source = tar.extractfile(member)
                    if source is None:
                        raise BackupError(f"Не удалось прочитать элемент архива: {name!r}")
                    with source, open(dest, "wb") as output:
                        shutil.copyfileobj(source, output)
        except tarfile.TarError as exc:
            raise BackupError(f"Повреждённый архив: {exc}") from exc

        manifest = _load_manifest(staging / MANIFEST_NAME)
        db_stage = staging / DB_NAME
        _verify_db(db_stage)
        actual_schema = _query_schema_version(db_stage)
        if actual_schema != manifest["schema_version"]:
            raise BackupError(
                f"Версия схемы БД ({actual_schema}) не совпадает с manifest ({manifest['schema_version']})"
            )

        target_dir.mkdir(parents=True, exist_ok=True)
        _remove_sqlite_sidecars(target_dir)
        _replace_file_atomic(db_stage, target_dir / DB_NAME)
        _remove_sqlite_sidecars(target_dir)
        _replace_dir(staging / "artifacts" / "models", target_dir / "artifacts" / "models")
        checkpoints_restored = False
        if manifest["with_checkpoints"]:
            _replace_dir(staging / CHECKPOINTS_PREFIX, target_dir / CHECKPOINTS_PREFIX)
            checkpoints_restored = True

        store = Store(target_dir)
        store.add_audit(
            "cli",
            "backup.restore",
            target=str(archive),
            detail=(
                f"schema_version={manifest['schema_version']} "
                f"checkpoints={str(checkpoints_restored).lower()}"
            ),
        )

    return {
        "archive": str(archive),
        "data_dir": str(target_dir),
        "schema_version": manifest["schema_version"],
        "checkpoints_restored": checkpoints_restored,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m mlstudio.backup", description="Резервное копирование ML Studio")
    sub = parser.add_subparsers(dest="command", required=True)
    create_parser = sub.add_parser("create", help="Создать архив данных")
    create_parser.add_argument("--out", required=True, help="Путь к итоговому .tar.gz")
    create_parser.add_argument(
        "--with-checkpoints",
        action="store_true",
        help="Включить каталог checkpoints (по умолчанию не включается)",
    )
    create_parser.add_argument("--data-dir", default=None, help="Каталог данных (по умолчанию MLSTUDIO_DATA_DIR или data/)")
    restore_parser = sub.add_parser("restore", help="Восстановить данные из архива")
    restore_parser.add_argument("archive", help="Путь к архиву .tar.gz")
    restore_parser.add_argument("--data-dir", default=None, help="Каталог данных (по умолчанию MLSTUDIO_DATA_DIR или data/)")
    args = parser.parse_args(argv)

    try:
        if args.command == "create":
            result = create_backup(
                args.out,
                data_dir=args.data_dir,
                with_checkpoints=args.with_checkpoints,
            )
            print(
                f"Backup created: {result['archive']} "
                f"(schema v{result['schema_version']}, "
                f"checkpoints={'yes' if result['with_checkpoints'] else 'no'})"
            )
        else:
            result = restore_backup(args.archive, data_dir=args.data_dir)
            print(
                f"Backup restored: {result['archive']} -> {result['data_dir']} "
                f"(schema v{result['schema_version']}, "
                f"checkpoints={'yes' if result['checkpoints_restored'] else 'no'})"
            )
    except BackupError as exc:
        print(f"Backup error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
