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
        hits = self.svc.files().list(q=q, fields="files(id)", pageSize=2).execute(num_retries=5).get("files", [])
        if len(hits) > 1 and parent:
            raise RuntimeError(f"two folders named {name} in the same parent")
        if hits:
            fid = hits[0]["id"]
        else:
            body = {"name": name, "mimeType": FOLDER}
            if parent:
                body["parents"] = [parent]
            fid = self.svc.files().create(body=body, fields="id").execute(num_retries=5)["id"]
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
        hits = self.svc.files().list(q=q, fields="files(id,md5Checksum)").execute(num_retries=5).get("files", [])
        if hits:
            if any(h.get("md5Checksum") == want for h in hits):
                h = next(h for h in hits if h.get("md5Checksum") == want)
                return h["id"], want
            raise RuntimeError(f"refusing to overwrite different content at {rel}")
        media = MediaIoBaseUpload(io.BytesIO(body), mimetype="application/octet-stream", resumable=len(body) > 5_000_000)
        f = self.svc.files().create(body={"name": name, "parents": [parent]}, media_body=media,
                                    fields="id,md5Checksum,size").execute(num_retries=5)
        got = f.get("md5Checksum")
        if got != want or int(f.get("size", -1)) != len(body):
            raise RuntimeError(f"Drive check failed for {rel}: md5 {got} vs {want}")
        return f["id"], got

    def restore_latest_db(self, dest):
        """Download the newest _db/pull_*.sqlite copy, checked against Drive's MD5. Returns its name, or None if there is none."""
        parent = self._folder(self.root, "_db")
        r = self.svc.files().list(q=f"'{parent}' in parents and trashed = false and name contains 'pull_'",
                                  orderBy="name desc", pageSize=1, fields="files(id,name,md5Checksum)").execute(num_retries=5)
        hits = r.get("files", [])
        if not hits:
            return None
        body = self.svc.files().get_media(fileId=hits[0]["id"]).execute(num_retries=5)
        if hashlib.md5(body).hexdigest() != hits[0]["md5Checksum"]:
            raise RuntimeError(f"database copy {hits[0]['name']} does not match Drive's MD5")
        with open(dest, "wb") as f:
            f.write(body)
        return hits[0]["name"]
