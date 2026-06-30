# Google Workspace Drive-to-Drive Migration Tool

Migrates files, folder structure, sharing permissions, and comments from one
Google Workspace domain to another, for many users at once. Resumable —
safe to stop and re-run; already-migrated files are skipped.

## How it works

There's no single Google API call that moves a file between two separate
Workspace domains, so this tool does it the way every major migration
vendor does:

1. A **service account with domain-wide delegation** on the *source* domain
   impersonates each user and downloads their files (Google Docs/Sheets/
   Slides are exported to .docx/.xlsx/.pptx; everything else is downloaded
   as raw bytes).
2. A **separate service account with domain-wide delegation** on the
   *target* domain impersonates the *mapped* target user and re-uploads
   the content into their Drive — Google-native files are re-converted on
   upload, so they land as native Docs/Sheets/Slides, not Office files.
3. Folder structure is recreated to match the source.
4. Sharing permissions are re-applied using your user mapping (internal
   shares only, by default).
5. Comments and replies are recreated, prefixed with the original author
   and date (the API can't set an arbitrary author or backdate them).

### What does NOT survive

- **Revision/version history** — the Drive API doesn't expose old
  revision *content* for Google-native files, only metadata. Only the
  current state of each file migrates. (Binary files like PDFs/images
  only ever had one revision anyway.)
- **Forms, Sites, Maps, and shortcuts** — these have no exportable file
  representation; they're logged and skipped.
- **External / "anyone with the link" shares** — skipped by default
  (`include_external_shares: false` in config) since re-sharing outside
  your org should be a deliberate decision, not automatic.
- Comment **anchors** in Docs/Sheets (i.e. which exact text a comment was
  attached to) may not always re-attach precisely after the docx/xlsx
  round-trip; the comment text itself is preserved.

## Web UI (Docker)

A browser dashboard is included for single-admin use: upload your setup
files once, then watch a live progress bar and log stream while the
migration runs in the background.

```bash
docker compose up --build
```

Then open **http://localhost:8000**.

In the dashboard:
1. Upload the source and target service account JSON files.
2. Upload your `user_mapping.csv`.
3. Fill in source/target domain and options, click **Save configuration**.
4. Click **Start migration** and watch the live log + progress stats.

All uploaded credentials, your config, and the SQLite progress database
persist in `./data` on the host (mounted into the container), so you can
stop/restart the container without losing progress — the same
resumability as the CLI applies here.

If you'd rather run it without Docker:

```bash
pip install -r requirements.txt
DATA_DIR=./data uvicorn webapp.server:app --host 0.0.0.0 --port 8000
```

### Security note

This dashboard has **no authentication** — it's built for the
"just me, on my own machine/server" case. If you deploy it anywhere
reachable beyond localhost, put it behind a VPN, SSH tunnel, or a reverse
proxy with auth (e.g. nginx + basic auth, or a Cloudflare Tunnel with
Access) before exposing port 8000. The service account keys you upload
are full read/write Drive credentials — treat the `data/credentials`
folder like a secret.

## Deploying on Coolify

Coolify can deploy this directly from the included `docker-compose.yml`.

1. Push this folder to a git repo and add it in Coolify as a new resource
   (Docker Compose build pack).
2. Coolify auto-detects the `drive-migrator` service and port `8000`.
3. **Persistence**: the compose file now uses a named volume
   (`drive_migrator_data`) mounted at `/app/data`, so credentials, your
   config, and migration progress survive redeploys automatically — no
   manual volume setup needed.
4. **Password-protect it** (recommended, since the app has no login):
   - **Easiest**: in the Coolify resource's *Security* tab, add Basic
     Auth directly — Coolify can manage this for you without touching
     the compose file at all.
   - **Or**, use the Traefik basic-auth labels already in
     `docker-compose.yml`. Generate your own password hash first:
     ```bash
     htpasswd -nbB admin 'your-strong-password'
     ```
     Replace the `admin:$$1$$...` value in the `basicauth.users` label
     with your own `user:hash` (keep every literal `$` doubled to `$$`,
     required by Compose). Note Coolify's auto-generated Traefik router
     name may not exactly match `drive-migrator` — if the label doesn't
     take effect, check the *Logs* → *Proxy* tab in Coolify for the
     actual router name and update the `routers.<name>.middlewares`
     label to match, or just use the Security tab approach instead.
   - **Alternative**: skip a public domain entirely and access the
     dashboard only via Coolify's private network / WireGuard VPN.
5. Once deployed, treat the `/app/data/credentials` volume contents as
   secrets — they're live Drive read/write keys for both domains.



- Super Admin access on **both** domains.
- A GCP project for the **source** domain with a service account,
  domain-wide delegation enabled, and these scopes authorized in
  Admin Console → Security → API Controls → Domain-wide Delegation:
  ```
  https://www.googleapis.com/auth/drive
  https://www.googleapis.com/auth/admin.directory.user.readonly
  ```
- A second GCP project + service account, same scopes, with domain-wide
  delegation authorized in the **target** domain's Admin Console.
- Download both service accounts' JSON keys.
- Python 3.10+.

## 2. Setup

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt

mkdir credentials
cp /path/to/source-sa.json credentials/source-sa.json
cp /path/to/target-sa.json credentials/target-sa.json

cp config.example.yaml config.yaml
cp user_mapping.example.csv user_mapping.csv
```

Edit `user_mapping.csv` with every source user you want migrated and their
corresponding target-domain address. Edit `config.yaml` to point at your
service account JSON files and domains.

## 3. Test run

Before running against your whole org, set `options.limit: 25` in
`config.yaml` and run against one or two users in `user_mapping.csv` to
confirm everything looks right on the target side.

```bash
python run.py config.yaml
```

## 4. Full run

Remove the `limit`, add the rest of your users to `user_mapping.csv`, and
run again. Progress is written to the SQLite file in `state_db`
(`migration_state.db` by default) — if the process is interrupted
(rate limits, network blip, ctrl-C), just re-run the same command; files
already marked `done` are skipped.

Check progress at any time:

```bash
sqlite3 migration_state.db "SELECT status, COUNT(*) FROM files GROUP BY status;"
```

## 5. Shared Drives

Shared Drives need an explicit owner/destination decision per drive (who
on the target side should own the migrated copy, and should it become a
new Shared Drive or a folder under one user). The scaffolding for this is
in `config.yaml` (`options.shared_drive_ids`) and `drive_ops.list_user_files`
already supports passing a `shared_drive_id`, but the orchestration in
`migrate.py` currently only drives per-user My Drive migration end-to-end —
extend `UserMigration` or add a `SharedDriveMigration` class following the
same pattern if you need this.

## 6. Rate limits

Drive API default quota is 12,000 requests/minute per project, with
per-user limits as well. The tool backs off automatically on 403/429/5xx
errors (`drive_ops.retry`). If you're moving a very large org, consider:
- Lowering `options.concurrency` if you see frequent backoff.
- Requesting a quota increase in the GCP console for both projects.
- Running different users in separate processes/machines if you need more
  throughput than a single project's quota allows.

## Project layout

```
run.py                  CLI entry point
config.yaml              your config (copy from config.example.yaml)
user_mapping.csv          your user mapping (copy from user_mapping.example.csv)
migrator/
  auth.py                domain-wide delegation client factory
  drive_ops.py            list/download/upload files
  permissions.py          sharing permission migration
  comments.py             comment/reply migration
  state_db.py              SQLite resumability tracking
  migrate.py               orchestrator
```
