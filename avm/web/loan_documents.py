"""Loan document upload: validation for ``POST /api/loans/{loan_id}/documents``.

Files for one loan's collateral (appraisal, operating statement, rent roll, ...)
are saved under ``{data_root}/collateral/{loan_id}/{name}`` for later
extraction. Nothing here builds a filesystem path: the loan ID and file name
are checked against strict patterns, then joined into a document key that a
``WritableFolder`` writes (create-only, inside the data root).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
from dataclasses import dataclass

from avm.contracts.checks import is_file_name, is_loan_id
from avm.ingest.readers import MAX_XLSX_BYTES

COLLATERAL_PREFIX = "collateral"
MAX_FILE_BYTES = MAX_XLSX_BYTES
"""20 MB per file (the workbook reader's limit)."""
MAX_FILES = 10
MAX_NAME_CHARS = 120
MAX_LOAN_ID_CHARS = 64
FILENAME_PATTERN = r"^[A-Za-z0-9_-][A-Za-z0-9 ._-]{0,119}$"
"""Letters, digits, dot, dash, underscore, space; no leading dot or space; no path separators; at most 120 chars."""
_MAX_B64_CHARS = 4 * ((MAX_FILE_BYTES + 2) // 3)
MAX_BODY_BYTES = MAX_FILES * (_MAX_B64_CHARS + MAX_NAME_CHARS + 64) + 1024
"""Largest request body accepted (ten full-size files, base64)."""

_ZIP = b"PK\x03\x04"
MAGIC: dict[str, bytes | None] = {
    ".pdf": b"%PDF-",
    ".xlsx": _ZIP,
    ".docx": _ZIP,
    ".xls": None,
    ".png": b"\x89PNG\r\n\x1a\n",
    ".jpg": b"\xff\xd8\xff",
    ".csv": None,
    ".txt": None,
}
"""Allowed extensions and the leading bytes each must start with (``None``: no content check, because
legacy ``.xls`` exports are often HTML/XML and text exports may be UTF-16)."""
ALLOWED_EXTENSIONS = tuple(MAGIC)


class UploadError(ValueError):
    """A request or file is refused; ``status`` is the HTTP status to answer with."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class CheckedFile:
    name: str
    data: bytes

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.data).hexdigest()


def valid_loan_id(loan_id: str) -> bool:
    return isinstance(loan_id, str) and len(loan_id) <= MAX_LOAN_ID_CHARS and is_loan_id(loan_id)


def loan_prefix(loan_id: str) -> str:
    """Document-key folder for a (validated) loan ID."""
    if not valid_loan_id(loan_id):
        raise UploadError("unknown loan", 404)
    return f"{COLLATERAL_PREFIX}/{loan_id}"


def check_name(name: object) -> str:
    """The file name if allowed, else ``UploadError`` (400)."""
    if not isinstance(name, str) or len(name) > MAX_NAME_CHARS or not is_file_name(name):
        raise UploadError(
            f"file name not allowed: {str(name)[:MAX_NAME_CHARS]!r} (letters, digits, dot, dash, underscore, space; "
            f"at most {MAX_NAME_CHARS} characters; no leading dot; no folders)")
    if name.endswith((" ", ".")):
        raise UploadError(f"file name may not end with a space or dot: {name!r}")
    ext = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext not in MAGIC:
        raise UploadError(f"file type not allowed: {name!r} (allowed: {', '.join(ALLOWED_EXTENSIONS)})")
    return name


def check_content(name: str, data: bytes) -> None:
    """Size and leading-byte checks for an allowed name."""
    if not data:
        raise UploadError(f"file is empty: {name!r}")
    if len(data) > MAX_FILE_BYTES:
        raise UploadError(f"file is larger than {MAX_FILE_BYTES // (1024 * 1024)} MB: {name!r}", 413)
    magic = MAGIC["." + name.rsplit(".", 1)[-1].lower()]
    if magic is not None and not data.startswith(magic):
        raise UploadError(f"file content does not match its type: {name!r}")


def check_files(files: object) -> list[CheckedFile]:
    """Validate the ``files`` list of an upload body; all-or-nothing."""
    if not isinstance(files, list) or not files:
        raise UploadError("no files in the request")
    if len(files) > MAX_FILES:
        raise UploadError(f"at most {MAX_FILES} files per upload")
    out: list[CheckedFile] = []
    seen: set[str] = set()
    for item in files:
        if not isinstance(item, dict) or set(item) != {"name", "content_base64"}:
            raise UploadError('each file must be {"name": ..., "content_base64": ...}')
        name = check_name(item["name"])
        if name.casefold() in seen:
            raise UploadError(f"file name given twice: {name!r}")
        seen.add(name.casefold())
        b64 = item["content_base64"]
        if not isinstance(b64, str):
            raise UploadError(f"content_base64 must be a string: {name!r}")
        if len(b64) > _MAX_B64_CHARS:
            raise UploadError(f"file is larger than {MAX_FILE_BYTES // (1024 * 1024)} MB: {name!r}", 413)
        try:
            data = base64.b64decode(b64, validate=True)
        except (binascii.Error, ValueError):
            raise UploadError(f"content_base64 is not valid base64: {name!r}") from None
        check_content(name, data)
        out.append(CheckedFile(name, data))
    return out


__all__ = [
    "ALLOWED_EXTENSIONS",
    "COLLATERAL_PREFIX",
    "FILENAME_PATTERN",
    "MAX_BODY_BYTES",
    "MAX_FILES",
    "MAX_FILE_BYTES",
    "CheckedFile",
    "UploadError",
    "check_files",
    "check_name",
    "loan_prefix",
    "valid_loan_id",
]
