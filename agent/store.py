"""Keep run folders in Supabase Storage so they survive Render's wiped disk.

  Upload:   POST {SUPABASE_URL}/storage/v1/object/{bucket}/{run_id}/{file}   (x-upsert: true)
  Download: GET  {SUPABASE_URL}/storage/v1/object/authenticated/{bucket}/{run_id}/{file}
  List:     POST {SUPABASE_URL}/storage/v1/object/list/{bucket}   {"prefix", "limit", "offset"}  (one level)
  Bucket:   POST {SUPABASE_URL}/storage/v1/bucket   {"id", "name", "public": false}

Auth: the project's secret key (sb_secret_...) on the `apikey` header. A legacy service_role JWT
is also sent as `Authorization: Bearer`. Both bypass row-level security, so keep the bucket private
and the key server-side only.

Every CLI command that works on a run pulls the folder before it starts and pushes changed files
after it ends, also when it fails, so a partial enrich cache is kept. Without SUPABASE_URL and
SUPABASE_SECRET_KEY nothing changes: run folders stay on the local disk only.
"""
from __future__ import annotations

import hashlib
import mimetypes
import os
import time
from pathlib import Path
from urllib.parse import quote

import requests

DEFAULT_BUCKET = "ha-bd-runs"
PAGE = 1000
RETRIES = 4


class StoreError(RuntimeError):
    pass


def _digest(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def snapshot(run_dir: Path) -> dict[str, str]:
    """relative path -> sha256 for every file in the run folder."""
    if not run_dir.is_dir():
        return {}
    return {f.relative_to(run_dir).as_posix(): _digest(f) for f in sorted(run_dir.rglob("*")) if f.is_file()}


class Store:
    def __init__(self, url: str, key: str, bucket: str = DEFAULT_BUCKET, session=None, sleep=time.sleep):
        self.base = url.rstrip("/") + "/storage/v1"
        self.key = key
        self.bucket = bucket
        self.http = session or requests
        self._sleep = sleep
        self.calls = 0

    @classmethod
    def from_env(cls, session=None) -> "Store | None":
        url = os.environ.get("SUPABASE_URL", "").strip()
        key = os.environ.get("SUPABASE_SECRET_KEY", "").strip()
        if not (url and key):
            return None
        return cls(url, key, os.environ.get("SUPABASE_BUCKET", "").strip() or DEFAULT_BUCKET, session)

    def _headers(self, extra: dict | None = None) -> dict:
        h = {"apikey": self.key}
        if not self.key.startswith("sb_"):  # legacy service_role JWT; new sb_secret_ keys go on apikey only
            h["Authorization"] = f"Bearer {self.key}"
        return {**h, **(extra or {})}

    def _req(self, method: str, path: str, ok=(200,), **kw):
        headers = self._headers(kw.pop("headers", None))
        for attempt in range(RETRIES):
            try:
                r = self.http.request(method, f"{self.base}/{path}", headers=headers, timeout=60, **kw)
                break
            except requests.exceptions.ConnectionError:  # includes TLS drops on a flaky network
                if attempt == RETRIES - 1:
                    raise
                self._sleep(2 * (attempt + 1))
        self.calls += 1
        if r.status_code not in ok:
            raise StoreError(f"Supabase Storage {method} {path.split('/')[0]} {r.status_code}: {r.text[:300]}")
        return r

    def _obj(self, name: str) -> str:
        return quote(f"{self.bucket}/{name}")

    # bucket and listing
    def ensure_bucket(self) -> None:
        r = self._req("POST", "bucket", ok=(200, 201, 400, 409),
                      json={"id": self.bucket, "name": self.bucket, "public": False})
        if r.status_code in (400, 409) and "exist" not in r.text.lower():
            raise StoreError(f"Supabase Storage create bucket {r.status_code}: {r.text[:300]}")

    def list(self, prefix: str = "") -> list[dict]:
        out, offset = [], 0
        while True:
            r = self._req("POST", f"object/list/{quote(self.bucket)}",
                          json={"prefix": prefix, "limit": PAGE, "offset": offset,
                                "sortBy": {"column": "name", "order": "asc"}})
            page = r.json() or []
            out += page
            if len(page) < PAGE:
                return out
            offset += PAGE

    def list_files(self, prefix: str) -> list[str]:
        """All file paths under prefix/ (walks folders; folder entries have id null)."""
        files = []
        for e in self.list(prefix):
            name = f"{prefix}/{e['name']}"
            if e.get("id") is None:
                files += self.list_files(name)
            else:
                files.append(name)
        return files

    def list_runs(self) -> list[str]:
        return sorted((e["name"] for e in self.list("") if e.get("id") is None), reverse=True)

    def run_exists(self, run_id: str) -> bool:
        return bool(self.list(run_id))

    # files
    def get(self, name: str) -> bytes | None:
        r = self._req("GET", f"object/authenticated/{self._obj(name)}", ok=(200, 400, 404))
        return r.content if r.status_code == 200 else None

    def put(self, name: str, data: bytes) -> None:
        ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
        self._req("POST", f"object/{self._obj(name)}", data=data,
                  headers={"x-upsert": "true", "Content-Type": ctype})

    # run folders
    def pull(self, run_id: str, run_dir: Path) -> dict[str, str]:
        """Download the stored run folder. Returns a snapshot to pass to push()."""
        for name in self.list_files(run_id):
            rel = name[len(run_id) + 1:]
            dest = run_dir / rel
            if ".." in Path(rel).parts:
                raise StoreError(f"unsafe path in bucket: {name!r}")
            data = self.get(name)
            if data is not None:
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
        return snapshot(run_dir)

    def push(self, run_dir: Path, before: dict[str, str] | None = None) -> int:
        """Upload files that are new or changed since `before`. Returns how many were uploaded."""
        before = before or {}
        n = 0
        for rel, digest in snapshot(run_dir).items():
            if before.get(rel) != digest:
                self.put(f"{run_dir.name}/{rel}", (run_dir / rel).read_bytes())
                n += 1
        return n
