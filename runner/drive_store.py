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
from googleapiclient.http import MediaFileUpload, MediaIoBaseDownload, MediaIoBaseUpload

SCOPES = ["https://www.googleapis.com/auth/drive.file"]
TOP = "Company Research - Pull"
FOLDER = "application/vnd.google-apps.folder"
PIECE = 16 * 1024 * 1024   # database copies move in pieces of this size, so memory does not grow with the file (a multiple of 256 KB)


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


class NoUsableCopy(RuntimeError):
    """Database copies exist on Drive but none can be used."""


def _x(req):
    """Execute a Drive request; quota and item-limit refusals become DriveStop."""
    try:
        return req.execute(num_retries=5)
    except HttpError as e:
        r = stop_reason(e)
        if r:
            raise DriveStop(f"Drive refused: {r} (HTTP {e.resp.status})") from e
        raise


def file_md5(path):
    """MD5 of a file on disk, read in pieces."""
    h = hashlib.md5()
    with open(path, "rb") as f:
        while piece := f.read(1024 * 1024):
            h.update(piece)
    return h.hexdigest()


class _FilePieces(MediaFileUpload):
    """Upload from the file, one PIECE in memory at a time. has_stream False makes the client send each piece as bytes:
    the same piece can then be sent again after a 5xx (a stream is already used up by the first try)."""
    def has_stream(self):
        return False


def _source(body):
    """(md5, size, upload media) for bytes, or for a file given by its path (a str), which is never read whole."""
    kind = "application/octet-stream"
    if isinstance(body, str):
        return file_md5(body), os.path.getsize(body), _FilePieces(body, mimetype=kind, chunksize=PIECE, resumable=True)
    return hashlib.md5(body).hexdigest(), len(body), MediaIoBaseUpload(io.BytesIO(body), mimetype=kind, resumable=len(body) > 5_000_000)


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
        """body: bytes, or the path (str) of a file, which is uploaded in pieces."""
        parts = rel.split("/")
        parent = self.root
        for d in parts[:-1]:
            parent = self._folder(parent, d)
        name = parts[-1]
        want, size, media = _source(body)
        q = f"name = '{_esc(name)}' and '{parent}' in parents and trashed = false"
        hits = _x(self.svc.files().list(q=q, fields="files(id,md5Checksum)")).get("files", [])
        if hits:
            if any(h.get("md5Checksum") == want for h in hits):
                h = next(h for h in hits if h.get("md5Checksum") == want)
                return h["id"], want
            raise RuntimeError(f"refusing to overwrite different content at {rel}")
        f = _x(self.svc.files().create(body={"name": name, "parents": [parent]}, media_body=media,
                                       fields="id,md5Checksum,size"))
        got = f.get("md5Checksum")
        if got != want or int(f.get("size", -1)) != size:
            raise RuntimeError(f"Drive check failed for {rel}: md5 {got} vs {want}")
        return f["id"], got

    def quota(self):
        """Drive's own storage numbers for the account (about.storageQuota), in bytes; limit None = unlimited."""
        q = _x(self.svc.about().get(fields="storageQuota"))["storageQuota"]
        return {k: (int(q[k]) if k in q else None) for k in ("limit", "usage", "usageInDrive", "usageInDriveTrash")}

    def reserve(self, rel):
        """Create an empty file now (while Drive has room) so a later fill() needs no new item. It is named
        reserved_<name> until filled, so a run that dies leaves no empty file under a database copy's name."""
        parts = rel.split("/"); parent = self.root
        for d in parts[:-1]:
            parent = self._folder(parent, d)
        return _x(self.svc.files().create(body={"name": "reserved_" + parts[-1], "parents": [parent]}, fields="id"))["id"]

    def fill(self, fid, body, rel):
        """Write the content of a file reserved by this same run (never one written before) and give it its final name,
        in one request. body: bytes, or the path (str) of a file, uploaded in pieces. Returns Drive's MD5."""
        if not (os.path.getsize(body) if isinstance(body, str) else body):
            raise ValueError("refusing to write an empty file")
        cur = _x(self.svc.files().get(fileId=fid, fields="size"))
        if int(cur.get("size", 0)) != 0:
            raise RuntimeError("refusing to fill a file that already has content")
        want, size, media = _source(body)
        f = _x(self.svc.files().update(fileId=fid, body={"name": rel.split("/")[-1]}, media_body=media, fields="md5Checksum,size"))
        if f.get("md5Checksum") != want or int(f.get("size", -1)) != size:
            raise RuntimeError("Drive check failed for the database copy")
        return f["md5Checksum"]

    def restore_latest_db(self, dest):
        """Download the newest usable _db/pull_*.sqlite copy in pieces, checked on disk against Drive's MD5 and size.
        It is written as <dest>.part and gets its name only after the check, so a bad or cut-off copy is never at dest.
        Returns its name, or None only when _db holds no file at all (a true first run).
        Raises NoUsableCopy when copies exist but none is usable (all empty or failing their MD5), so no run chains from nothing."""
        parent = self._folder(self.root, "_db")
        files, tok = [], None
        while True:   # page through every copy: a run of empty reserves must not hide an older good copy
            r = self.svc.files().list(q=f"'{parent}' in parents and trashed = false", orderBy="name desc", pageSize=100,
                                      pageToken=tok, fields="nextPageToken,files(id,name,md5Checksum,size)").execute(num_retries=5)
            files += r.get("files", [])
            tok = r.get("nextPageToken")
            if not tok:
                break
        if not files:
            return None
        copies = sorted((h for h in files if h["name"].startswith("pull_")), key=lambda h: h["name"], reverse=True)
        bad = []
        for h in copies:
            if int(h.get("size", 0)) <= 0:
                bad.append(h["name"] + " (empty)"); continue
            part = dest + ".part"
            with open(part, "wb") as f:
                get, done = MediaIoBaseDownload(f, self.svc.files().get_media(fileId=h["id"]), chunksize=PIECE), False
                while not done:
                    _, done = get.next_chunk(num_retries=5)
            if os.path.getsize(part) != int(h["size"]) or file_md5(part) != h.get("md5Checksum"):
                os.remove(part); bad.append(h["name"] + " (MD5 differs)"); continue
            os.replace(part, dest)
            return h["name"]
        raise NoUsableCopy(f"_db holds {len(files)} file(s) but no usable database copy: " + ", ".join(bad[:10]) + (" ..." if len(bad) > 10 else ""))
