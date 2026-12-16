"""Server-generated file IDs, user namespaces and bounded retention."""
import hashlib
import json
import re
import time
import uuid
from src.core.paths import PROJECT_ROOT
from src.core.env import get_env_int

ROOT = PROJECT_ROOT / "data" / "download"
TTL_SECONDS = max(60, get_env_int("ARTIFACT_TTL_SECONDS", 86400))
KEY = re.compile(r"[a-f0-9]{32}_[\w. ()-]+")


def directory(user_id):
    if not user_id or user_id == "default_user":
        raise ValueError("缺少产物归属")
    return ROOT / hashlib.sha256(user_id.encode()).hexdigest()


def publish(user_id, thread_id, filename, content):
    if not thread_id or not re.fullmatch(r"[\w. ()-]+", filename) or filename in {".", ".."}:
        raise ValueError("文件名或会话无效")
    folder = directory(user_id)
    folder.mkdir(parents=True, exist_ok=True)
    key = f"{uuid.uuid4().hex}_{filename}"
    if len(key.encode()) > 230:
        raise ValueError("文件名过长")
    target = folder / key
    meta = {"thread_id": thread_id, "expires": time.time() + TTL_SECONDS}
    target.write_bytes(content)
    (folder / (key + ".meta")).write_text(json.dumps(meta), encoding="utf8")
    return key


def resolve(user_id, key):
    if not KEY.fullmatch(key):
        return None
    folder = directory(user_id)
    target = folder / key
    meta = folder / (key + ".meta")
    if target.is_symlink() or meta.is_symlink() or not target.is_file():
        return None
    try:
        info = json.loads(meta.read_text(encoding="utf8"))
        if info["expires"] > time.time():
            return target, info["thread_id"]
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return None


def cleanup():
    for folder in ROOT.glob("*"):
        if folder.is_symlink() or not re.fullmatch("[a-f0-9]{64}", folder.name):
            continue
        for meta in folder.glob("*.meta"):
            key = meta.name[:-5]
            if not KEY.fullmatch(key) or meta.is_symlink():
                continue
            try:
                if json.loads(meta.read_text(encoding="utf8"))["expires"] <= time.time():
                    (folder / key).unlink(missing_ok=True)
                    meta.unlink(missing_ok=True)
            except (OSError, ValueError, TypeError, KeyError):
                continue
