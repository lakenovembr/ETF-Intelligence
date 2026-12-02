"""Encrypted, immutable snapshots of the native ETF workspace. Keys come from the runtime."""
import argparse
import base64
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import tempfile
import uuid
import zipfile

from cloud_state import NativeState, native_root

FORMAT = b"ETF-INTELLIGENCE-BACKUP/1\n"
RESEARCH = ("config/control.json", "memory/research.sqlite", "inputs/packet.json",
            "memory/synthetic-probes.sqlite")
TRADES = ("trades/manual-fills.sqlite",)
MAX_BYTES = 128 * 1024 * 1024


def cipher():
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    try:
        key = base64.b64decode(os.environ.get("ETF_BACKUP_KEY", ""), altchars=b"-_", validate=True)
        if len(key) != 32:
            raise ValueError
    except ValueError:
        raise ValueError("ETF_BACKUP_KEY requires 32 random bytes encoded as base64") from None
    return AESGCM(key)


def private_destination(path):
    path = Path(path).absolute()
    if path.resolve() != path or any((p / ".git").is_file() or (p / ".git/HEAD").exists()
                                     for p in (path, *path.parents)):
        raise ValueError("choose an unlinked path outside Git")
    return path


def check_db(db, name):
    if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
        raise ValueError("invalid SQLite snapshot")
    app_ids = {"memory/research.sqlite": 1380275027, TRADES[0]: 1179208773}
    if name in app_ids and db.execute("PRAGMA application_id").fetchone()[0] != app_ids[name]:
        raise ValueError("wrong database for this backup scope")


def snapshot_file(path, name):
    if path.stat().st_size > MAX_BYTES:
        raise ValueError("backup size limit exceeded")
    if not name.endswith(".sqlite"):
        return path.read_bytes()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as source:
        with tempfile.TemporaryDirectory() as work:
            copy = Path(work) / "snapshot"
            with closing(sqlite3.connect(copy)) as target:
                source.backup(target)
                check_db(target, name)
            return copy.read_bytes()


def create(root, output, scope="research"):
    store = NativeState(root)
    aead = cipher()
    members = RESEARCH if scope == "research" else TRADES
    required = members[:2] if scope == "research" else members
    output = private_destination(output)
    output.mkdir(mode=0o700, parents=True, exist_ok=True)
    NativeState(output)
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_STORED) as archive:
        for name in members:
            source = store.file(name)
            if name not in required and not source.exists():
                continue
            raw = snapshot_file(source, name)
            if stream.tell() + len(raw) > MAX_BYTES:
                raise ValueError("backup size limit exceeded")
            archive.writestr(name, raw)
    nonce = os.urandom(12)
    header = FORMAT + scope.encode("ascii") + b"\n"
    blob = header + nonce + aead.encrypt(nonce, stream.getvalue(), header)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    final = output / f"{scope}-{stamp}-{uuid.uuid4().hex}.etfbak"
    with tempfile.NamedTemporaryFile(dir=output) as part:
        part.write(blob)
        part.flush()
        os.fsync(part.fileno())
        os.link(part.name, final)
    return final


def restore(archive_path, destination, scope="research"):
    destination = private_destination(destination)
    if destination.exists():
        raise ValueError("restore requires a new directory")
    archive_path = Path(archive_path)
    if archive_path.stat().st_size > MAX_BYTES + 8192:
        raise ValueError("backup size limit exceeded")
    blob = archive_path.read_bytes()
    header = FORMAT + scope.encode("ascii") + b"\n"
    if not blob.startswith(header):
        raise ValueError("wrong backup format or scope")
    nonce = blob[len(header):len(header)+12]
    from cryptography.exceptions import InvalidTag
    try:
        raw = cipher().decrypt(nonce, blob[len(header)+12:], header)
    except InvalidTag:
        raise ValueError("backup authentication failed") from None
    allowed = RESEARCH if scope == "research" else TRADES
    required = allowed[:2] if scope == "research" else allowed
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        names = archive.namelist()
        if (len(names) != len(set(names)) or set(names) - set(allowed)
                or set(required) - set(names)
                or any(i.compress_type != zipfile.ZIP_STORED for i in archive.infolist())):
            raise ValueError("invalid encrypted manifest")
        with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
            staged = Path(tmp)
            for name in names:
                path = staged / name
                path.parent.mkdir(mode=0o700, exist_ok=True)
                with path.open("xb") as out:
                    path.chmod(0o600)
                    out.write(archive.read(name))
                if name.endswith(".sqlite"):
                    with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True)) as db:
                        check_db(db, name)
                else:
                    json.loads(path.read_bytes())
            # Reserve the name before publishing. Never replace a previous restore.
            destination.mkdir(mode=0o700)
            try:
                staged.rename(destination)
            except OSError:
                destination.rmdir()
                raise
    return destination


def upload(path, remote):
    if not re.fullmatch(r"[A-Za-z0-9_-]+:[A-Za-z0-9_./ -]+", remote) or ".." in remote.split("/"):
        raise ValueError("expected a configured rclone remote and private folder")
    target = remote.rstrip("/") + "/" + path.name
    subprocess.run(["rclone", "copyto", "--immutable", str(path), target],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    with tempfile.TemporaryDirectory() as tmp:
        fetched = Path(tmp) / "verify"
        subprocess.run(["rclone", "copyto", target, str(fetched)], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if hashlib.sha256(fetched.read_bytes()).digest() != hashlib.sha256(path.read_bytes()).digest():
            raise ValueError("offsite readback checksum mismatch")


def scheduled_backup():
    remote = os.environ.get("ETF_BACKUP_REMOTE")
    if not remote:
        return "offsite destination unconfigured"
    root = native_root()
    if root is None:
        return "native backup unavailable"
    try:
        archive = create(root, root / "backups")
        upload(archive, remote)
        return f"offsite copy verified: {archive.name}"
    except (ImportError, ValueError, OSError, sqlite3.Error, subprocess.SubprocessError):
        return "backup failed; inspect private backup configuration"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    save = sub.add_parser("backup")
    save.add_argument("--root", type=Path, default=native_root())
    save.add_argument("--output", type=Path, required=True)
    save.add_argument("--remote")
    recover = sub.add_parser("restore")
    recover.add_argument("--archive", type=Path, required=True)
    recover.add_argument("--destination", type=Path, required=True)
    for command in (save, recover):
        command.add_argument("--scope", choices=("research", "trades"), default="research")
    args = parser.parse_args()
    if args.action == "restore":
        print(restore(args.archive, args.destination, args.scope))
    else:
        if args.root is None:
            parser.error("native storage unavailable")
        path = create(args.root, args.output, args.scope)
        if args.remote:
            upload(path, args.remote)
        print(path.name)


if __name__ == "__main__":
    main()
