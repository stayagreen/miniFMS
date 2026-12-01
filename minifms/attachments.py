from hashlib import sha256
from hmac import digest
from uuid import uuid4

from .config import now
from .qimen import SourceError


MAX_ATTACHMENT_SIZE = 20 * 1024 * 1024
ATTACHMENT_KINDS = {"attachment", "invoice"}


def receipt_attachment_key(secret, number):
    return digest(secret.encode(), number.encode(), "sha256").hex()


def raster_type(content):
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if content.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if content.startswith(b"RIFF") and content[8:12] == b"WEBP":
        return "image/webp"
    return ""


def attachment_values(name, kind, content):
    name = name.replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not name or len(name) > 200 or any(ord(char) < 32 or ord(char) == 127 for char in name):
        raise SourceError("附件文件名无效或过长")
    if kind not in ATTACHMENT_KINDS:
        raise SourceError("请选择附件或发票")
    if not 0 < len(content) <= MAX_ATTACHMENT_SIZE:
        raise SourceError("附件须非空且单个文件不超过 20 MB")
    return (str(uuid4()), name, kind, raster_type(content), len(content), sha256(content).hexdigest(),
            now().isoformat(timespec="seconds"), content)
