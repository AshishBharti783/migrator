from __future__ import annotations

import json
import os
import shutil
import threading
import time

import yaml
from fastapi import FastAPI, UploadFile, File, Form
from fastapi.responses import StreamingResponse, FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from migrator import progress
from migrator.migrate import main as run_migration
from migrator.state_db import StateDB

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.environ.get("DATA_DIR", os.path.join(BASE_DIR, "data"))
CRED_DIR = os.path.join(DATA_DIR, "credentials")
UPLOAD_DIR = os.path.join(DATA_DIR, "uploads")
CONFIG_PATH = os.path.join(DATA_DIR, "config.yaml")
STATE_DB_PATH = os.path.join(DATA_DIR, "migration_state.db")

os.makedirs(CRED_DIR, exist_ok=True)
os.makedirs(UPLOAD_DIR, exist_ok=True)

progress.install_log_handler()

app = FastAPI(title="Drive Migrator")


def _default_config() -> dict:
    return {
        "source": {"service_account_json": "", "domain": ""},
        "target": {"service_account_json": "", "domain": ""},
        "user_mapping_csv": "",
        "state_db": STATE_DB_PATH,
        "options": {
            "migrate_comments": True,
            "migrate_permissions": True,
            "include_external_shares": False,
            "skip_unmapped_users": True,
            "limit": 0,
            "concurrency": 4,
            "shared_drive_ids": [],
        },
    }


def _load_config() -> dict:
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH) as f:
            return yaml.safe_load(f) or _default_config()
    return _default_config()


def _save_config(cfg: dict):
    with open(CONFIG_PATH, "w") as f:
        yaml.safe_dump(cfg, f)


@app.get("/")
def index():
    return FileResponse(os.path.join(os.path.dirname(__file__), "static", "index.html"))


@app.get("/api/config")
def get_config():
    return _load_config()


@app.post("/api/config")
def set_config(
    source_domain: str = Form(...),
    target_domain: str = Form(...),
    migrate_permissions: bool = Form(True),
    migrate_comments: bool = Form(True),
    include_external_shares: bool = Form(False),
    concurrency: int = Form(4),
    limit: int = Form(0),
):
    cfg = _load_config()
    cfg["source"]["domain"] = source_domain
    cfg["target"]["domain"] = target_domain
    cfg["options"]["migrate_permissions"] = migrate_permissions
    cfg["options"]["migrate_comments"] = migrate_comments
    cfg["options"]["include_external_shares"] = include_external_shares
    cfg["options"]["concurrency"] = concurrency
    cfg["options"]["limit"] = limit
    cfg["state_db"] = STATE_DB_PATH
    _save_config(cfg)
    return cfg


def _save_upload(file: UploadFile, dest_path: str):
    with open(dest_path, "wb") as out:
        shutil.copyfileobj(file.file, out)


@app.post("/api/upload/source-sa")
async def upload_source_sa(file: UploadFile = File(...)):
    dest = os.path.join(CRED_DIR, "source-sa.json")
    _save_upload(file, dest)
    cfg = _load_config()
    cfg["source"]["service_account_json"] = dest
    _save_config(cfg)
    return {"ok": True, "path": dest}


@app.post("/api/upload/target-sa")
async def upload_target_sa(file: UploadFile = File(...)):
    dest = os.path.join(CRED_DIR, "target-sa.json")
    _save_upload(file, dest)
    cfg = _load_config()
    cfg["target"]["service_account_json"] = dest
    _save_config(cfg)
    return {"ok": True, "path": dest}


@app.post("/api/upload/user-mapping")
async def upload_user_mapping(file: UploadFile = File(...)):
    dest = os.path.join(UPLOAD_DIR, "user_mapping.csv")
    _save_upload(file, dest)
    cfg = _load_config()
    cfg["user_mapping_csv"] = dest
    _save_config(cfg)

    user_count = max(0, sum(1 for _ in open(dest)) - 1)
    return {"ok": True, "path": dest, "user_count": user_count}


@app.get("/api/setup-status")
def setup_status():
    cfg = _load_config()
    return {
        "source_sa_uploaded": bool(cfg["source"]["service_account_json"]) and os.path.exists(cfg["source"]["service_account_json"]),
        "target_sa_uploaded": bool(cfg["target"]["service_account_json"]) and os.path.exists(cfg["target"]["service_account_json"]),
        "user_mapping_uploaded": bool(cfg.get("user_mapping_csv")) and os.path.exists(cfg.get("user_mapping_csv", "")),
        "source_domain": cfg["source"]["domain"],
        "target_domain": cfg["target"]["domain"],
        "options": cfg["options"],
    }


@app.post("/api/start")
def start_migration():
    state = progress.get_state()
    if state["running"]:
        return JSONResponse({"ok": False, "error": "Migration already running"}, status_code=409)

    cfg = _load_config()
    missing = []
    if not cfg["source"]["service_account_json"]:
        missing.append("source service account")
    if not cfg["target"]["service_account_json"]:
        missing.append("target service account")
    if not cfg.get("user_mapping_csv"):
        missing.append("user mapping CSV")
    if not cfg["source"]["domain"] or not cfg["target"]["domain"]:
        missing.append("source/target domain")
    if missing:
        return JSONResponse(
            {"ok": False, "error": f"Missing: {', '.join(missing)}"}, status_code=400
        )

    thread = threading.Thread(target=run_migration, args=(CONFIG_PATH,), daemon=True)
    thread.start()
    return {"ok": True}


@app.get("/api/status")
def status():
    state = progress.get_state()
    file_summary = {}
    if os.path.exists(STATE_DB_PATH):
        try:
            db = StateDB(STATE_DB_PATH)
            file_summary = db.summary()
        except Exception:
            pass
    return {**state, "file_summary": file_summary}


@app.get("/api/logs")
def logs():
    return {"lines": progress.get_log_history()}


@app.get("/api/logs/stream")
def logs_stream():
    def event_gen():
        for line in progress.log_stream():
            if line is not None:
                yield f"data: {json.dumps(line)}\n\n"
            else:
                yield ": keep-alive\n\n"

    return StreamingResponse(event_gen(), media_type="text/event-stream")


app.mount("/static", StaticFiles(directory=os.path.join(os.path.dirname(__file__), "static")), name="static")
