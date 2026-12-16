"""Google Drive store (OAuth, scope drive.file). Same put() contract as LocalStore:
put(rel, body) -> (drive file id, md5 reported by the Drive API). Never overwrites different content.

Credentials come from environment variables (GitHub Actions secrets):
GDRIVE_CLIENT_ID, GDRIVE_CLIENT_SECRET, GDRIVE_REFRESH_TOKEN. Nothing is printed or stored.
drive.file only sees files this app created, so the root folder is found or created by name
(TOP below); the owner may move it in Drive afterwards (D-012)."""
import hashlib
import io
import os
import threading

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaIoBaseUpload

SCOPES = ["https://www.googleapis.com/auth/drive.file"]
TOP = "Company Research - Pull"
FOLDER = "application/vnd.google-apps.folder"


def _creds_from_env():
    c = Credentials(
        None,
        refresh_token=os.environ["GDRIVE_REFRESH_TOKEN"],
        token_uri="https://oauth2.googleapis.com/token",
        client_id=os.environ["GDRIVE_CLIENT_ID"],
        client_secret=os.environ["GDRIVE_CLIENT_SECRET"],
        scopes=SCOPES,
    )
    c.refresh(Request())
    return c


# Drive refusals that will not clear by retrying inside this run: storage full, item/file-count caps, daily caps (D-027).
# Anything else keeps its old handling (num_retries for rate limits; other errors counted as store errors).
STOP_REASONS = {"storageQuotaExceeded", "quotaExceeded", "teamDriveFileLimitExceeded", "numChildrenInNonRootLimitExceeded",
                "activeItemCreationLimitExceeded", "cannotCreateFile", "dailyLimitExceeded", "uploadLimitExceeded",
                "storageQuotaExceededForUser"}
STOP_WORDS = ("storage quota", "item limit", "file limit", "number of items", "items created")


class DriveStop(Exception):
    """Drive refused for quota or item count: the run stops cleanly and the queue does not continue."""


def stop_reason(e):
    """The Drive reason if e is a quota or item-limit refusal, else None."""
    if not isinstance(e, HttpError):
        return None
    try:
        import json
        err = json.loads(e.content.decode("utf-8", "replace")).get("error", {})
        reasons = [x.get("reason", "") for x in err.get("errors", [])] + [err.get("status", "")]
        msg = (err.get("message") or "").lower()
    except Exception:
        reasons, msg = [], str(e).lower()
    for r in reasons:
        if r in STOP_REASONS:
            return r
    if e.resp.status in (403, 429) and any(w in msg for w in STOP_WORDS):
        return "message: " + msg[:120]
    return None


def _x(req):
    """Execute a Drive request; quota and item-limit refusals become DriveStop."""
    try:
        return req.execute(num_retries=5)
    except HttpError as e:
        r = stop_reason(e)
        if r:
            raise DriveStop(f"Drive refused: {r} (HTTP {e.resp.status})") from e
        raise


def _esc(s):
    return s.replace("\\", "\\\\").replace("'", "\\'")


class DriveStore:
    def __init__(self, creds=None, top=TOP):
        self._creds, self._local, self._lock = creds, threading.local(), threading.RLock()
        self._dirs = {}
        self.root = self._folder(None, top)

    @property
    def svc(self):
        """One Drive client per thread (the HTTP client underneath is not thread-safe)."""
        if not hasattr(self._local, "svc"):
            self._local.svc = build("drive", "v3", credentials=self._creds or _creds_from_env(), cache_discovery=False)
        return self._local.svc

    def _folder(self, parent, name):
        with self._lock:                                         # one thread at a time, so a folder is never created twice
            return self._folder_locked(parent, name)

    def _folder_locked(self, parent, name):
        key = (parent, name)
        if key in self._dirs:
            return self._dirs[key]
        q = f"name = '{_esc(name)}' and mimeType = '{FOLDER}' and trashed = false"
        if parent:
            q += f" and '{parent}' in parents"
        hits = _x(self.svc.files().list(q=q, fields="files(id)", pageSize=2)).get("files", [])
        if len(hits) > 1 and parent:
            raise RuntimeError(f"two folders named {name} in the same parent")
        if hits:
            fid = hits[0]["id"]
        else:
            body = {"name": name, "mimeType": FOLDER}
            if parent:
                body["parents"] = [parent]
            fid = _x(self.svc.files().create(body=body, fields="id"))["id"]
        self._dirs[key] = fid
        return fid

    def put(self, rel, body):
        parts = rel.split("/")
        parent = self.root
        for d in parts[:-1]:
            parent = self._folder(parent, d)
        name = parts[-1]
        want = hashlib.md5(body).hexdigest()
        q = f"name = '{_esc(name)}' and '{parent}' in parents and trashed = false"
        hits = _x(self.svc.files().list(q=q, fields="files(id,md5Checksum)")).get("files", [])
        if hits:
            if any(h.get("md5Checksum") == want for h in hits):
                h = next(h for h in hits if h.get("md5Checksum") == want)
                return h["id"], want
            raise RuntimeError(f"refusing to overwrite different content at {rel}")
        media = MediaIoBaseUpload(io.BytesIO(body), mimetype="application/octet-stream", resumable=len(body) > 5_000_000)
        f = _x(self.svc.files().create(body={"name": name, "parents": [parent]}, media_body=media,
                                       fields="id,md5Checksum,size"))
        got = f.get("md5Checksum")
        if got != want or int(f.get("size", -1)) != len(body):
            raise RuntimeError(f"Drive check failed for {rel}: md5 {got} vs {want}")
        return f["id"], got

    def quota(self):
        """Drive's own storage numbers for the account (about.storageQuota), in bytes; limit None = unlimited."""
        q = _x(self.svc.about().get(fields="storageQuota"))["storageQuota"]
        return {k: (int(q[k]) if k in q else None) for k in ("limit", "usage", "usageInDrive", "usageInDriveTrash")}

    def reserve(self, rel):
        """Create an empty file now (while Drive has room) so a later fill() needs no new item."""
        parts = rel.split("/"); parent = self.root
        for d in parts[:-1]:
            parent = self._folder(parent, d)
        return _x(self.svc.files().create(body={"name": parts[-1], "parents": [parent]}, fields="id"))["id"]

    def fill(self, fid, body):
        """Write the content of a file reserved by this same run (never one written before). Returns Drive's MD5."""
        cur = _x(self.svc.files().get(fileId=fid, fields="size"))
        if int(cur.get("size", 0)) != 0:
            raise RuntimeError("refusing to fill a file that already has content")
        media = MediaIoBaseUpload(io.BytesIO(body), mimetype="application/octet-stream", resumable=True)
        f = _x(self.svc.files().update(fileId=fid, media_body=media, fields="md5Checksum,size"))
        if f.get("md5Checksum") != hashlib.md5(body).hexdigest() or int(f.get("size", -1)) != len(body):
            raise RuntimeError("Drive check failed for the database copy")
        return f["md5Checksum"]

    def restore_latest_db(self, dest):
        """Download the newest _db/pull_*.sqlite copy, checked against Drive's MD5. Returns its name, or None if there is none."""
        parent = self._folder(self.root, "_db")
        r = self.svc.files().list(q=f"'{parent}' in parents and trashed = false and name contains 'pull_'",
                                  orderBy="name desc", pageSize=5, fields="files(id,name,md5Checksum,size)").execute(num_retries=5)
        hits = [h for h in r.get("files", []) if int(h.get("size", 0)) > 0]   # skip a reserved copy left empty
        if not hits:
            return None
        body = self.svc.files().get_media(fileId=hits[0]["id"]).execute(num_retries=5)
        if hashlib.md5(body).hexdigest() != hits[0]["md5Checksum"]:
            raise RuntimeError(f"database copy {hits[0]['name']} does not match Drive's MD5")
        with open(dest, "wb") as f:
            f.write(body)
        return hits[0]["name"]
