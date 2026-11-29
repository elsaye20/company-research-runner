"""Local folder store for tests. put() writes, reads back, and returns (path, md5 of the bytes read back).
Never overwrites a different file: if the path exists with other content, it refuses."""
import os, hashlib


class LocalStore:
    def __init__(self, root):
        self.root = root

    def put(self, rel, body):
        p = os.path.join(self.root, *rel.split("/"))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        if os.path.exists(p):
            old = open(p, "rb").read()
            if hashlib.md5(old).hexdigest() != hashlib.md5(body).hexdigest():
                raise RuntimeError(f"refusing to overwrite different content at {rel}")
        else:
            with open(p + ".part", "wb") as f:
                f.write(body)
            os.replace(p + ".part", p)
        return p, hashlib.md5(open(p, "rb").read()).hexdigest()
