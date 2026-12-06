"""Upload checks for footage, feedback files and credentials: extension, size and the file's real type (magic bytes).

Stored names are random so a private file's URL or name never reveals who it belongs to.
"""
import os
import uuid

from django.core.exceptions import ValidationError

VIDEO_EXT = {".mp4", ".mov", ".m4v", ".webm"}
AUDIO_EXT = {".mp3", ".m4a", ".wav"}
DOC_EXT = {".pdf"}
IMAGE_EXT = {".jpg", ".jpeg", ".png"}


def _head(f, n=64):
    pos = f.tell() if hasattr(f, "tell") else 0
    f.seek(0)
    data = f.read(n)
    f.seek(pos)
    return data


def _sniff(head):
    if head[4:8] == b"ftyp" or head[4:8] in (b"moov", b"mdat", b"wide", b"free", b"skip"):
        return "iso"  # mp4, mov, m4v, m4a
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return "webm"
    if head[:4] == b"%PDF":
        return "pdf"
    if head[:3] == b"ID3" or head[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"):
        return "mp3"
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "wav"
    if head[:3] == b"\xff\xd8\xff":
        return "jpg"
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    return None


EXPECTED = {
    ".mp4": "iso", ".mov": "iso", ".m4v": "iso", ".m4a": "iso", ".webm": "webm", ".pdf": "pdf",
    ".mp3": "mp3", ".wav": "wav", ".jpg": "jpg", ".jpeg": "jpg", ".png": "png",
}


def validate_file(f, allowed_ext, max_mb, what="file"):
    ext = os.path.splitext(f.name or "")[1].lower()
    if ext not in allowed_ext:
        nice = ", ".join(sorted(e.lstrip(".").upper() for e in allowed_ext))
        raise ValidationError(f"That {what} type isn't supported. Please upload {nice}.")
    if f.size > max_mb * 1024 * 1024:
        raise ValidationError(f"That {what} is larger than {max_mb} MB. Please upload a shorter clip or share a private link instead.")
    if f.size == 0:
        raise ValidationError(f"That {what} is empty.")
    if _sniff(_head(f)) != EXPECTED[ext]:
        raise ValidationError(f"That {what} doesn't look like a real {ext.lstrip('.').upper()} file.")
    f.name = f"{uuid.uuid4().hex}{ext}"
    return f


def validate_video(f, max_mb):
    return validate_file(f, VIDEO_EXT, max_mb, "video")


def validate_feedback_file(f, max_mb):
    return validate_file(f, VIDEO_EXT | AUDIO_EXT | DOC_EXT | IMAGE_EXT, max_mb, "file")


def validate_credential(f):
    return validate_file(f, DOC_EXT | IMAGE_EXT, 10, "document")


def validate_private_link(url):
    if not url.lower().startswith("https://"):
        raise ValidationError("Please share a secure link that starts with https://")
    return url
