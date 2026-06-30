"""
Drive read/write operations.

IMPORTANT: because source and target live on two separate Workspace
domains (almost certainly two separate GCP service accounts/projects),
there is no native cross-account "copy" call. Files are migrated by:

  1. Downloading content from the source user's Drive
     - Google-native files (Docs/Sheets/Slides/Drawings) are EXPORTED to
       an Office-compatible format (docx/xlsx/pptx), since that's the
       only way to get bytes out of a Google-native file.
     - Everything else is downloaded as raw bytes via alt=media.
  2. Uploading to the target user's Drive
     - The exported Office files are re-uploaded with convert=True so
       they become native Google Docs/Sheets/Slides again on the target
       side (this is what every major Drive migration tool does; minor
       formatting differences are possible but rare for well-formed
       documents).
     - Everything else is uploaded as-is, byte for byte.

Revisions/version history do not survive this process for Google-native
files (Drive API does not expose revision content for re-upload). Binary
files (PDFs, images, etc.) only have a single revision anyway so nothing
is lost there.
"""

from __future__ import annotations

import io
import os
import tempfile
import time

from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload, MediaIoBaseDownload

GOOGLE_NATIVE_EXPORTS = {
    "application/vnd.google-apps.document": (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".docx",
    ),
    "application/vnd.google-apps.spreadsheet": (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ".xlsx",
    ),
    "application/vnd.google-apps.presentation": (
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        ".pptx",
    ),
    "application/vnd.google-apps.drawing": ("image/png", ".png"),
}

# Things that can't be exported/transferred meaningfully (Drive API has no
# byte representation for these) — they're logged and skipped.
UNSUPPORTED_MIME_TYPES = {
    "application/vnd.google-apps.form",
    "application/vnd.google-apps.site",
    "application/vnd.google-apps.map",
    "application/vnd.google-apps.shortcut",
}

FOLDER_MIME = "application/vnd.google-apps.folder"

FILE_FIELDS = (
    "id,name,mimeType,parents,owners,trashed,size,md5Checksum,"
    "createdTime,modifiedTime,description,starred,shared"
)


def retry(fn, *args, max_attempts=5, **kwargs):
    """Basic exponential backoff for transient/quota errors."""
    delay = 1.0
    for attempt in range(max_attempts):
        try:
            return fn(*args, **kwargs)
        except HttpError as e:
            status = getattr(e.resp, "status", None)
            if status in (403, 429, 500, 502, 503) and attempt < max_attempts - 1:
                time.sleep(delay)
                delay = min(delay * 2, 30)
                continue
            raise


def list_user_files(drive_service, shared_drive_id: str | None = None):
    """Yield every non-trashed file owned by / visible to the impersonated user."""
    page_token = None
    q_parts = ["trashed = false"]
    kwargs = {
        "fields": f"nextPageToken, files({FILE_FIELDS})",
        "pageSize": 1000,
        "q": " and ".join(q_parts),
    }
    if shared_drive_id:
        kwargs.update(
            corpora="drive",
            driveId=shared_drive_id,
            includeItemsFromAllDrives=True,
            supportsAllDrives=True,
        )
    else:
        kwargs.update(corpora="user")

    while True:
        if page_token:
            kwargs["pageToken"] = page_token
        resp = retry(drive_service.files().list(**kwargs).execute)
        for f in resp.get("files", []):
            yield f
        page_token = resp.get("nextPageToken")
        if not page_token:
            break


def download_file(drive_service, file_meta: dict, tmp_dir: str):
    """Download a file's bytes to tmp_dir. Returns (local_path, upload_mime, convert)."""
    mime_type = file_meta["mimeType"]
    file_id = file_meta["id"]

    if mime_type in GOOGLE_NATIVE_EXPORTS:
        export_mime, ext = GOOGLE_NATIVE_EXPORTS[mime_type]
        local_path = os.path.join(tmp_dir, f"{file_id}{ext}")
        request = drive_service.files().export_media(
            fileId=file_id, mimeType=export_mime
        )
        _stream_to_file(request, local_path)
        return local_path, export_mime, True

    # Regular binary file
    local_path = os.path.join(tmp_dir, file_id)
    request = drive_service.files().get_media(fileId=file_id, supportsAllDrives=True)
    _stream_to_file(request, local_path)
    return local_path, mime_type, False


def _stream_to_file(request, local_path: str):
    fh = io.FileIO(local_path, "wb")
    downloader = MediaIoBaseDownload(fh, request)
    done = False
    while not done:
        _, done = retry(downloader.next_chunk)
    fh.close()


def create_folder(drive_service, name: str, parent_id: str | None):
    body = {"name": name, "mimeType": FOLDER_MIME}
    if parent_id:
        body["parents"] = [parent_id]
    f = retry(
        drive_service.files()
        .create(body=body, fields="id", supportsAllDrives=True)
        .execute
    )
    return f["id"]


def upload_file(
    drive_service,
    local_path: str,
    name: str,
    parent_id: str | None,
    upload_mime: str,
    convert: bool,
    description: str | None = None,
):
    body = {"name": name}
    if parent_id:
        body["parents"] = [parent_id]
    if description:
        body["description"] = description
    media = MediaFileUpload(local_path, mimetype=upload_mime, resumable=True)
    f = retry(
        drive_service.files()
        .create(
            body=body,
            media_body=media,
            convert=convert,
            fields="id",
            supportsAllDrives=True,
        )
        .execute
    )
    return f["id"]


def cleanup(local_path: str):
    try:
        os.remove(local_path)
    except OSError:
        pass
