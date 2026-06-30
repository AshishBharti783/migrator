"""Migrate comments (and replies) from a source file to its target copy.

Note: comments are re-created under the *migrating service account's
impersonated identity*, with the original author and timestamp prefixed
into the comment text, since the Drive API does not allow setting an
arbitrary author or backdating a comment's creation time.
"""

from __future__ import annotations

from .drive_ops import retry

COMMENT_FIELDS = "comments(content,author,createdTime,resolved,replies(content,author,createdTime))"


def list_comments(drive_service, file_id: str):
    resp = retry(
        drive_service.comments()
        .list(fileId=file_id, fields=COMMENT_FIELDS, includeDeleted=False)
        .execute
    )
    return resp.get("comments", [])


def migrate_comments(target_drive_service, target_file_id: str, comments: list[dict], log):
    for c in comments:
        author = (c.get("author") or {}).get("displayName", "Unknown")
        created = c.get("createdTime", "")
        prefix = f"[Migrated comment — originally by {author} on {created}]\n"
        body = {"content": prefix + c.get("content", "")}
        try:
            created_comment = retry(
                target_drive_service.comments()
                .create(fileId=target_file_id, body=body, fields="id")
                .execute
            )
        except Exception as e:
            log(f"  [comment error] {e}")
            continue

        for reply in c.get("replies", []):
            r_author = (reply.get("author") or {}).get("displayName", "Unknown")
            r_created = reply.get("createdTime", "")
            r_prefix = f"[Migrated reply — originally by {r_author} on {r_created}]\n"
            r_body = {"content": r_prefix + reply.get("content", "")}
            try:
                retry(
                    target_drive_service.replies()
                    .create(
                        fileId=target_file_id,
                        commentId=created_comment["id"],
                        body=r_body,
                        fields="id",
                    )
                    .execute
                )
            except Exception as e:
                log(f"  [reply error] {e}")
