import hashlib
import os
import re
import tempfile
from pathlib import Path, PurePosixPath


class LocalStorage:
    """Immutable, root-confined objects; file publication precedes DB registration."""

    def __init__(self, root: Path):
        self.root = root.resolve()
        (self.root / "tmp" / "staging").mkdir(parents=True, exist_ok=True)

    def path(self, key: str) -> Path:
        parts = PurePosixPath(key).parts
        if (
            not parts
            or any(not re.fullmatch(r"[a-zA-Z0-9_.-]+", p) or p in {".", ".."} for p in parts)
            or "\\" in key
            or PurePosixPath(key).is_absolute()
        ):
            raise ValueError("Invalid storage key")
        target = self.root.joinpath(*parts).resolve()
        if not target.is_relative_to(self.root):
            raise ValueError("Storage key escapes root")
        # Reject links, including parents. Never use human filenames as object keys.
        current = self.root
        for part in parts:
            current /= part
            if current.is_symlink() or (hasattr(current, "is_junction") and current.is_junction()):
                raise ValueError("Linked storage objects are forbidden")
        return target

    def publish(self, key: str, payload: bytes) -> str:
        target = self.path(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256(payload).hexdigest()
        fd, temp_name = tempfile.mkstemp(dir=self.root / "tmp" / "staging")
        temp = Path(temp_name)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                os.link(temp, target)
            except FileExistsError:
                if hashlib.sha256(target.read_bytes()).hexdigest() != digest:
                    raise ValueError("Immutable object collision") from None
            return digest
        finally:
            temp.unlink(missing_ok=True)
