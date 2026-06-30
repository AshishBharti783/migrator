"""Orchestrates the full migration: per-user folder/file walk, upload,
permissions, and comments, with SQLite-backed resumability.
"""

from __future__ import annotations

import csv
import logging
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed

import yaml

from . import comments as comments_mod
from . import drive_ops
from . import permissions as perms_mod
from .auth import DelegatedClientFactory
from .state_db import StateDB
from . import progress

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger("migrator").info


def load_config(path: str) -> dict:
    with open(path) as f:
        return yaml.safe_load(f)


def load_user_mapping(path: str) -> dict[str, str]:
    mapping = {}
    with open(path) as f:
        for row in csv.DictReader(f):
            mapping[row["source_email"].strip().lower()] = row["target_email"].strip()
    return mapping


class UserMigration:
    """Migrates one source user's Drive content to their mapped target user."""

    def __init__(self, cfg, state: StateDB, source_factory, target_factory,
                 source_email, target_email, email_map):
        self.cfg = cfg
        self.state = state
        self.source_drive = source_factory.drive_for(source_email)
        self.target_drive = target_factory.drive_for(target_email)
        self.source_email = source_email
        self.target_email = target_email
        self.email_map = email_map
        self.files_by_id: dict[str, dict] = {}

    def run(self, shared_drive_id: str | None = None):
        log(f"=== Listing files for {self.source_email} ===")
        for f in drive_ops.list_user_files(self.source_drive, shared_drive_id):
            self.files_by_id[f["id"]] = f
        log(f"  found {len(self.files_by_id)} items")

        limit = self.cfg["options"].get("limit", 0)
        items = list(self.files_by_id.values())
        if limit:
            items = items[:limit]

        # Folders first (so parents exist before children reference them),
        # ordered shallow-to-deep is handled naturally by recursive resolution.
        folders = [f for f in items if f["mimeType"] == drive_ops.FOLDER_MIME]
        files = [f for f in items if f["mimeType"] != drive_ops.FOLDER_MIME]

        for folder in folders:
            self._resolve_target_folder(folder["id"])

        with tempfile.TemporaryDirectory() as tmp_dir:
            with ThreadPoolExecutor(max_workers=self.cfg["options"].get("concurrency", 4)) as ex:
                futures = {ex.submit(self._migrate_file, f, tmp_dir): f for f in files}
                for fut in as_completed(futures):
                    f = futures[fut]
                    try:
                        fut.result()
                    except Exception as e:
                        log(f"  [ERROR] {f.get('name')} ({f['id']}): {e}")
                        self.state.upsert_file(
                            source_id=f["id"], name=f.get("name"), status="error", error=str(e)
                        )

    def _resolve_target_folder(self, source_folder_id: str) -> str | None:
        """Recursively create/find the target-side folder for a source folder id.
        Returns None for the implicit Drive root."""
        cached = self.state.get_target_folder(source_folder_id)
        if cached:
            return cached

        meta = self.files_by_id.get(source_folder_id)
        if meta is None:
            # Not owned/visible in this user's listing (e.g. shared from
            # elsewhere) — place at root instead.
            return None

        parents = meta.get("parents") or []
        target_parent = self._resolve_target_folder(parents[0]) if parents else None

        target_id = drive_ops.create_folder(self.target_drive, meta["name"], target_parent)
        self.state.set_folder_mapping(source_folder_id, target_id)
        self.state.upsert_file(
            source_id=source_folder_id,
            source_owner=self.source_email,
            target_owner=self.target_email,
            name=meta["name"],
            mime_type=meta["mimeType"],
            source_parent=parents[0] if parents else None,
            target_id=target_id,
            target_parent=target_parent,
            status="done",
        )
        log(f"  [folder] {meta['name']} -> {target_id}")
        return target_id

    def _migrate_file(self, meta: dict, tmp_dir: str):
        source_id = meta["id"]
        if self.state.is_done(source_id):
            return

        if meta["mimeType"] in drive_ops.UNSUPPORTED_MIME_TYPES:
            self.state.upsert_file(
                source_id=source_id, name=meta.get("name"), status="skipped",
                error="unsupported mime type",
            )
            log(f"  [skip] {meta.get('name')} ({meta['mimeType']})")
            return

        parents = meta.get("parents") or []
        target_parent = self._resolve_target_folder(parents[0]) if parents else None

        local_path, upload_mime, convert = drive_ops.download_file(
            self.source_drive, meta, tmp_dir
        )
        try:
            target_id = drive_ops.upload_file(
                self.target_drive,
                local_path,
                meta["name"],
                target_parent,
                upload_mime,
                convert,
                description=meta.get("description"),
            )
        finally:
            drive_ops.cleanup(local_path)

        self.state.upsert_file(
            source_id=source_id,
            source_owner=self.source_email,
            target_owner=self.target_email,
            name=meta["name"],
            mime_type=meta["mimeType"],
            source_parent=parents[0] if parents else None,
            target_id=target_id,
            target_parent=target_parent,
            status="copied",
        )
        log(f"  [file] {meta['name']} -> {target_id}")

        opts = self.cfg["options"]
        if opts.get("migrate_permissions", True):
            src_perms = perms_mod.list_permissions(self.source_drive, source_id)
            perms_mod.apply_permissions(
                self.target_drive,
                target_id,
                src_perms,
                self.email_map,
                self.cfg["source"]["domain"],
                self.cfg["target"]["domain"],
                opts.get("include_external_shares", False),
                log,
            )

        if opts.get("migrate_comments", True):
            try:
                src_comments = comments_mod.list_comments(self.source_drive, source_id)
                if src_comments:
                    comments_mod.migrate_comments(self.target_drive, target_id, src_comments, log)
            except Exception as e:
                # Comments aren't supported on every file type (e.g. some
                # binary formats) — don't fail the whole file migration.
                log(f"  [comments skipped] {meta.get('name')}: {e}")

        self.state.upsert_file(source_id=source_id, status="done")


def main(config_path: str = "config.yaml"):
    cfg = load_config(config_path)
    state = StateDB(cfg["state_db"])
    email_map = load_user_mapping(cfg["user_mapping_csv"])

    source_factory = DelegatedClientFactory(cfg["source"]["service_account_json"])
    target_factory = DelegatedClientFactory(cfg["target"]["service_account_json"])

    progress.reset_state(users_total=len(email_map))

    for source_email, target_email in email_map.items():
        progress.update_state(current_user=source_email)
        try:
            um = UserMigration(
                cfg, state, source_factory, target_factory,
                source_email, target_email, email_map,
            )
            um.run()
        except Exception as e:
            log(f"[FATAL for user {source_email}] {e}")
            progress.update_state(fatal_error=f"{source_email}: {e}")
        finally:
            progress.update_state(users_done=progress.get_state()["users_done"] + 1)

    for drive_id in cfg["options"].get("shared_drive_ids", []):
        log(f"=== Shared Drive {drive_id} not yet assigned an owner mapping; "
            f"see README for the Shared Drive migration notes ===")

    log("=== Summary ===")
    for status, count in state.summary().items():
        log(f"  {status}: {count}")

    progress.update_state(running=False, current_user=None, finished_at=__import__("time").time())


if __name__ == "__main__":
    import sys
    main(sys.argv[1] if len(sys.argv) > 1 else "config.yaml")
