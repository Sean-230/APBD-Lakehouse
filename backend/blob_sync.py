"""Cross-instance warehouse persistence using a Private Vercel Blob store.

Vercel Functions run across ephemeral, isolated containers where /tmp is not
shared. This module snapshots the Iceberg catalog (catalog.db, iceberg/),
vectors.parquet, and ingest_log.json into Vercel Blob on every write and pulls
updates on read when a container sees a newer remote manifest version.
"""

from __future__ import annotations

import io
import json
import logging
import os
import shutil
import tarfile
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any

log = logging.getLogger("suralake.blob_sync")

MANIFEST_PATH = "state/manifest.json"
BUNDLE_PREFIX = "state/bundles/"
KEEP_BUNDLES = 3
_DATA_NAMES = ("catalog.db", "iceberg", "vectors.parquet", "ingest_log.json")
_SYNCED_NAMES = (*_DATA_NAMES, "glossary.json")
_VERSION_FILE = ".blob_version"

_state = threading.local()
_memory_versions: dict[Path, str] = {}


def is_enabled() -> bool:
    if os.environ.get("DISABLE_BLOB_SYNC") == "1":
        return False
    return bool(
        os.environ.get("BLOB_READ_WRITE_TOKEN", "").strip()
        or os.environ.get("BLOB_STORE_ID", "").strip()
    )


def reset_local_state() -> None:
    _memory_versions.clear()


def _resolve_store_id() -> str | None:
    store_id = os.environ.get("BLOB_STORE_ID", "").strip().removeprefix("store_")
    if store_id:
        return store_id
    token = os.environ.get("BLOB_READ_WRITE_TOKEN", "").strip()
    parts = token.split("_")
    # Format: vercel_blob_rw_<storeId>_<secret>
    if len(parts) >= 5 and parts[0] == "vercel" and parts[1] == "blob":
        return parts[3]
    return None


def _read_local_version(warehouse_dir: Path) -> str | None:
    if warehouse_dir in _memory_versions:
        return _memory_versions[warehouse_dir]
    marker = warehouse_dir / _VERSION_FILE
    if marker.exists():
        try:
            ver = marker.read_text(encoding="utf-8").strip()
            if ver:
                _memory_versions[warehouse_dir] = ver
                return ver
        except OSError:
            pass
    return None


def _write_local_version(warehouse_dir: Path, version: str) -> None:
    warehouse_dir.mkdir(parents=True, exist_ok=True)
    _memory_versions[warehouse_dir] = version
    try:
        (warehouse_dir / _VERSION_FILE).write_text(version, encoding="utf-8")
    except OSError:
        pass


def _blob_put(
    pathname: str,
    data: bytes,
    *,
    content_type: str = "application/octet-stream",
) -> None:
    from vercel.blob import sync as vbs

    vbs.put_blob(
        pathname,
        data,
        access="private",
        allow_overwrite=True,
        add_random_suffix=False,
        content_type=content_type,
    )


def _blob_get(pathname: str, *, no_cache: bool = False) -> bytes | None:
    from vercel.blob import BlobNotFoundError, sync as vbs

    target = pathname
    if no_cache and not pathname.startswith("https://"):
        store_id = _resolve_store_id()
        if store_id:
            clean = pathname.lstrip("/")
            target = f"https://{store_id.lower()}.private.blob.vercel-storage.com/{clean}?cache=0"
    try:
        res = vbs.get_blob(target, access="private")
        return res.body
    except BlobNotFoundError:
        return None


def _blob_list(prefix: str) -> list[str]:
    from vercel.blob import sync as vbs

    return [item.pathname for item in vbs.query_blobs(prefix=prefix)]


def _blob_delete(pathnames: list[str]) -> None:
    from vercel.blob import sync as vbs

    if pathnames:
        vbs.delete_blob(pathnames)


def _wipe_synced_files(warehouse_dir: Path, *, include_glossary: bool = False) -> None:
    targets = _SYNCED_NAMES if include_glossary else _DATA_NAMES
    for name in targets:
        p = warehouse_dir / name
        if p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
        elif p.exists():
            p.unlink(missing_ok=True)


def _safe_extract_tar(bundle_bytes: bytes, dest_dir: Path) -> None:
    dest_root = dest_dir.resolve()
    with tarfile.open(fileobj=io.BytesIO(bundle_bytes), mode="r:gz") as tf:
        for member in tf.getmembers():
            if member.islnk() or member.issym() or member.ischr() or member.isblk() or member.isfifo():
                raise ValueError(f"Unsupported tar entry type: {member.name}")
            rel = Path(member.name)
            if rel.is_absolute() or ".." in rel.parts:
                raise ValueError(f"Unsafe tar member path: {member.name}")
            if not rel.parts or rel.parts[0] not in _SYNCED_NAMES:
                raise ValueError(f"Unexpected tar member outside warehouse scope: {member.name}")
            target = (dest_root / rel).resolve()
            if target != dest_root and not target.is_relative_to(dest_root):
                raise ValueError(f"Path traversal blocked in tar: {member.name}")
        tf.extractall(dest_root, filter="data")


def _prune_old_bundles(keep_latest: int = KEEP_BUNDLES) -> None:
    try:
        paths = sorted(_blob_list(BUNDLE_PREFIX))
        if len(paths) > keep_latest:
            _blob_delete(paths[:-keep_latest])
    except Exception as exc:
        log.warning("Failed to prune old Blob bundles: %s", exc)


def pull_if_newer(force: bool = False) -> bool:
    """Download and apply the latest warehouse snapshot from Vercel Blob if newer."""
    if not is_enabled():
        return False

    import lakehouse as L
    import vector_store as V

    raw_manifest = _blob_get(MANIFEST_PATH, no_cache=True)
    if raw_manifest is None:
        with L._WAREHOUSE_LOCK, V._VECTOR_LOCK:
            wdir = L.WAREHOUSE_DIR
            local_ver = _read_local_version(wdir)
            if local_ver != "__empty__" or L.CATALOG_DB.exists():
                _wipe_synced_files(wdir)
                L.ensure_warehouse()
                _write_local_version(wdir, "__empty__")
        return False

    try:
        manifest: dict[str, Any] = json.loads(raw_manifest.decode("utf-8"))
    except Exception as exc:
        log.warning("Invalid remote Blob manifest JSON: %s", exc)
        return False

    version = str(manifest.get("version") or "")
    empty = bool(manifest.get("empty"))
    bundle_path = manifest.get("bundlePath")

    wdir = L.WAREHOUSE_DIR
    if not force and version and _read_local_version(wdir) == version:
        if empty or L.CATALOG_DB.exists():
            return False

    with L._WAREHOUSE_LOCK, V._VECTOR_LOCK:
        wdir = L.WAREHOUSE_DIR
        if not force and version and _read_local_version(wdir) == version:
            if empty or L.CATALOG_DB.exists():
                return False

        if empty or not bundle_path:
            _wipe_synced_files(wdir)
            L.ensure_warehouse()
            if version:
                _write_local_version(wdir, version)
            return True

        bundle_bytes = _blob_get(str(bundle_path), no_cache=False)
        if bundle_bytes is None:
            log.warning("Manifest %s points to missing bundle %s", version, bundle_path)
            return False

        wdir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=wdir.parent, prefix=".blob_stage_") as stage_raw:
            stage = Path(stage_raw)
            _safe_extract_tar(bundle_bytes, stage)
            for name in _SYNCED_NAMES:
                src = stage / name
                dst = wdir / name
                if name == "glossary.json" and not src.exists():
                    continue
                if dst.is_dir():
                    shutil.rmtree(dst, ignore_errors=True)
                elif dst.exists():
                    dst.unlink(missing_ok=True)
                if src.exists():
                    shutil.move(str(src), str(dst))

        L.ensure_warehouse()
        if version:
            _write_local_version(wdir, version)
        return True


def push_warehouse(empty: bool = False) -> str | None:
    """Package the local warehouse state and publish a new Blob manifest."""
    if not is_enabled():
        return None

    import lakehouse as L
    import vector_store as V

    with L._WAREHOUSE_LOCK, V._VECTOR_LOCK:
        wdir = L.WAREHOUSE_DIR
        version = f"{int(time.time() * 1000)}-{uuid.uuid4().hex[:8]}"

        glossary_file = wdir / "glossary.json"
        if empty and not glossary_file.exists():
            manifest = {
                "version": version,
                "bundlePath": None,
                "empty": True,
                "updatedAt": time.time(),
            }
            _blob_put(
                MANIFEST_PATH,
                json.dumps(manifest).encode("utf-8"),
                content_type="application/json",
            )
            _write_local_version(wdir, version)
            return version

        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz", compresslevel=1) as tf:
            candidates = (
                (L.CATALOG_DB, "catalog.db"),
                (L.ICEBERG_DIR, "iceberg"),
                (V.VECTOR_STORE_PATH, "vectors.parquet"),
                (L.INGEST_LOG_PATH, "ingest_log.json"),
                (glossary_file, "glossary.json"),
            )
            for src_path, arcname in candidates:
                if src_path.exists():
                    tf.add(src_path, arcname=arcname)

        bundle_path = f"{BUNDLE_PREFIX}{version}.tar.gz"
        _blob_put(bundle_path, buf.getvalue(), content_type="application/gzip")
        manifest = {
            "version": version,
            "bundlePath": bundle_path,
            "empty": False,
            "updatedAt": time.time(),
        }
        _blob_put(
            MANIFEST_PATH,
            json.dumps(manifest).encode("utf-8"),
            content_type="application/json",
        )
        _write_local_version(wdir, version)
        _prune_old_bundles()
        return version


@contextmanager
def synced_mutation(*, empty_after: bool = False):
    """Hold warehouse + vector locks, pull latest state on outer entry, push on commit."""
    import lakehouse as L
    import vector_store as V

    with L._WAREHOUSE_LOCK, V._VECTOR_LOCK:
        depth = getattr(_state, "depth", 0)
        _state.depth = depth + 1
        prev_empty = getattr(_state, "empty_after", False)
        _state.empty_after = bool(prev_empty or empty_after)
        try:
            if depth == 0 and is_enabled():
                pull_if_newer()
            yield
            if depth == 0 and is_enabled():
                push_warehouse(empty=_state.empty_after)
        except BaseException:
            # Local files may be half-written: forget the version so the next pull restores the saved state.
            if depth == 0 and is_enabled():
                _memory_versions.pop(L.WAREHOUSE_DIR, None)
                (L.WAREHOUSE_DIR / _VERSION_FILE).unlink(missing_ok=True)
            raise
        finally:
            _state.depth = depth
            if depth == 0:
                _state.empty_after = False


def _validate_temp_upload_pathname(pathname: str) -> str:
    clean = pathname.strip().lstrip("/")
    if not clean.startswith("uploads/") or ".." in clean.split("/") or "\\" in clean:
        raise ValueError("Pathname upload tidak valid.")
    return clean


def download_temp_blob(pathname: str) -> bytes:
    clean = _validate_temp_upload_pathname(pathname)
    data = _blob_get(clean, no_cache=True)
    if data is None:
        raise ValueError(f"Berkas upload sementara tidak ditemukan: {clean}")
    return data


def delete_temp_blob(pathname: str) -> None:
    try:
        clean = _validate_temp_upload_pathname(pathname)
        _blob_delete([clean])
    except Exception as exc:
        log.warning("Failed to delete temp blob %s: %s", pathname, exc)
