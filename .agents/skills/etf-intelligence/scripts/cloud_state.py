"""Optional private GitHub Contents store with optimistic locking and SQLite backups."""
import base64
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import urllib.request
from urllib.error import HTTPError
from urllib.parse import quote

from sources import NoRedirect

MAX_BYTES = 16 * 1024 * 1024


class PrivateState:
    def __init__(self, repo, token, branch="main", request=None):
        if not re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+",repo) or not token:
            raise ValueError("private state repository and scoped credential required")
        if not re.fullmatch(r"[A-Za-z0-9._/-]+",branch):
            raise ValueError("invalid private branch")
        self.base = "https://api.github.com/repos/"+repo
        self.token, self.branch = token,branch
        self.call = request or self._request
        metadata = self.call("GET","")
        if metadata.get("private") is not True or metadata.get("full_name","").lower()!=repo.lower():
            raise ValueError("dedicated private state repository required")
        self.sha = None

    def _request(self,method,path,body=None):
        headers = {"Authorization":"Bearer "+self.token,"Accept":"application/vnd.github+json",
                   "X-GitHub-Api-Version":"2022-11-28","User-Agent":"ETF-Intelligence"}
        req = urllib.request.Request(self.base+path,headers=headers,method=method,
                                     data=json.dumps(body).encode() if body is not None else None)
        with urllib.request.build_opener(NoRedirect()).open(req,timeout=35) as response:
            raw = response.read(2*MAX_BYTES+1)
        if len(raw)>2*MAX_BYTES:
            raise ValueError("private snapshot exceeds size budget")
        return json.loads(raw)

    def read(self,path):
        row = self.call("GET","/contents/"+path+"?ref="+quote(self.branch,safe=""))
        if row["type"]!="file" or row["size"]>MAX_BYTES:
            raise ValueError("invalid private research artifact")
        sha = row["sha"]
        if row.get("encoding")!="base64":
            if not re.fullmatch("[a-f0-9]{40}",sha):
                raise ValueError("invalid blob identifier")
            row = self.call("GET","/git/blobs/"+sha)
        data = base64.b64decode("".join(row["content"].split()),validate=True)
        if len(data)>MAX_BYTES:
            raise ValueError("private research artifact too large")
        return data,sha

    def ledger(self,directory):
        path = Path(directory)/"research.sqlite"
        raw,self.sha = self.read("memory/research.sqlite")
        if not raw.startswith(b"SQLite format 3\x00"):
            raise ValueError("invalid SQLite backup")
        with path.open("xb") as f:
            f.write(raw)
        path.chmod(0o600)
        db = sqlite3.connect(path)
        try:
            if db.execute("PRAGMA application_id").fetchone()[0]!=1380275027 or db.execute("PRAGMA quick_check").fetchone()[0]!="ok":
                raise ValueError("invalid private analytical ledger")
        finally:
            db.close()
        return path

    def restore(self,directory):
        manifest = json.loads(self.read("config/control.json")[0])
        packet = json.loads(self.read("inputs/packet.json")[0])
        return self.ledger(directory),packet,manifest

    def checkpoint(self,db):
        if db.execute("PRAGMA application_id").fetchone()[0]!=1380275027:
            raise ValueError("only the analytical database may be synchronized")
        if db.in_transaction:
            raise ValueError("commit the local transaction before remote checkpoint")
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/"snapshot.sqlite"
            target = sqlite3.connect(path)
            try:
                db.backup(target)
            finally:
                target.close()
            if path.stat().st_size>MAX_BYTES:
                raise ValueError("private ledger capacity reached; migrate before continuing")
            encoded = base64.b64encode(path.read_bytes()).decode()
        payload = {"message":"Checkpoint private ETF research","branch":self.branch,"content":encoded}
        if self.sha is not None:
            payload["sha"] = self.sha
        # GitHub rejects racing/stale writers. Never retry a stale blob over a newer one.
        result = self.call("PUT","/contents/memory/research.sqlite",payload)
        self.sha = result["content"]["sha"]


class NativeState:
    """Private, same-host pilot. SQLite transactions persist directly in the cloud workspace."""
    def __init__(self, root):
        root = Path(root).expanduser()
        if not root.is_absolute() or root.resolve()!=root or not root.is_dir() or root.stat().st_mode & 0o077:
            raise ValueError("an owner-only private state directory is required")
        if any((p/".git/HEAD").exists() or (p/".git").is_file() for p in (root,*root.parents)):
            raise ValueError("private state must be outside Git")
        self.root = root

    def file(self, name):
        path = self.root/name
        if path.resolve()!=path:
            raise ValueError("invalid private state path")
        return path

    def ledger(self,directory):
        path = self.file("memory/research.sqlite")
        if not path.is_file():
            raise ValueError("analytical ledger is absent; restore the private backup")
        return path

    def restore(self, directory):
        return (self.ledger(directory),json.loads(self.file("inputs/packet.json").read_text()),
                json.loads(self.file("config/control.json").read_text()))

    def checkpoint(self, db):
        if db.in_transaction or db.execute("PRAGMA application_id").fetchone()[0]!=1380275027:
            raise ValueError("expected committed analytical state")


NATIVE_ROOT = Path("/workspace/ETF-Intelligence-Private")


def native_root():
    if os.environ.get("ETF_STATE_REPO"):
        return None
    location = os.environ.get("ETF_STATE_DIR")
    if location:
        return Path(location)
    if (NATIVE_ROOT/"config/control.json").is_file() and not os.environ.get("GITHUB_ACTIONS"):
        return NATIVE_ROOT
    return None
