"""Migrate sharing permissions from a source file to its target copy."""

from __future__ import annotations

from googleapiclient.errors import HttpError

from .drive_ops import retry

PERM_FIELDS = "id,type,role,emailAddress,domain,allowFileDiscovery"


def list_permissions(drive_service, file_id: str):
    resp = retry(
        drive_service.permissions()
        .list(fileId=file_id, fields=f"permissions({PERM_FIELDS})", supportsAllDrives=True)
        .execute
    )
    return resp.get("permissions", [])


def apply_permissions(
    target_drive_service,
    target_file_id: str,
    source_permissions: list[dict],
    email_map: dict[str, str],
    source_domain: str,
    target_domain: str,
    include_external: bool,
    log,
):
    for perm in source_permissions:
        ptype = perm.get("type")
        role = perm.get("role")
        if role == "owner":
            # Ownership is established by who *creates* the target file
            # (see drive_ops.upload_file using the target user's
            # credentials), not by a permission grant. Skip here.
            continue

        if ptype == "user":
            src_email = perm.get("emailAddress", "")
            mapped = email_map.get(src_email.lower())
            if not mapped:
                is_internal = src_email.lower().endswith(f"@{source_domain.lower()}")
                if is_internal or not include_external:
                    log(f"  [perm skip] no mapping for {src_email}")
                    continue
                mapped = src_email  # external user kept as-is
            body = {"type": "user", "role": role, "emailAddress": mapped}
        elif ptype == "group":
            # Group emails are assumed to exist with the same local part
            # on the target domain unless explicitly mapped.
            src_email = perm.get("emailAddress", "")
            mapped = email_map.get(src_email.lower())
            if not mapped:
                local_part = src_email.split("@")[0]
                mapped = f"{local_part}@{target_domain}"
            body = {"type": "group", "role": role, "emailAddress": mapped}
        elif ptype == "domain":
            if not include_external and perm.get("domain", "").lower() != source_domain.lower():
                continue
            body = {
                "type": "domain",
                "role": role,
                "domain": target_domain,
                "allowFileDiscovery": perm.get("allowFileDiscovery", False),
            }
        elif ptype == "anyone":
            if not include_external:
                log("  [perm skip] 'anyone' link sharing skipped (include_external_shares=false)")
                continue
            body = {
                "type": "anyone",
                "role": role,
                "allowFileDiscovery": perm.get("allowFileDiscovery", False),
            }
        else:
            continue

        try:
            retry(
                target_drive_service.permissions()
                .create(
                    fileId=target_file_id,
                    body=body,
                    sendNotificationEmail=False,
                    supportsAllDrives=True,
                )
                .execute
            )
        except HttpError as e:
            log(f"  [perm error] {body}: {e}")
