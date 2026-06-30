"""
Authentication helpers.

Both the source and target domains need a GCP service account with
domain-wide delegation authorized for these scopes in the Admin Console
(Security > API Controls > Domain-wide Delegation):

    https://www.googleapis.com/auth/drive
    https://www.googleapis.com/auth/drive.metadata
    https://www.googleapis.com/auth/admin.directory.user.readonly

The service account then impersonates ("subject") each real user to act
with that user's own permissions — this is what lets the target-side copy
end up natively owned by the correct target user.
"""

from __future__ import annotations

import functools
from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.http import build_http

SCOPES = [
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/admin.directory.user.readonly",
]


class DelegatedClientFactory:
    """Builds Drive API clients impersonating arbitrary users on one domain."""

    def __init__(self, service_account_json: str):
        self._sa_json = service_account_json
        self._base_creds = service_account.Credentials.from_service_account_file(
            service_account_json, scopes=SCOPES
        )

    @functools.lru_cache(maxsize=None)
    def drive_for(self, user_email: str):
        delegated = self._base_creds.with_subject(user_email)
        return build("drive", "v3", credentials=delegated, cache_discovery=False)

    @functools.lru_cache(maxsize=None)
    def admin_for(self, admin_email: str):
        delegated = self._base_creds.with_subject(admin_email)
        return build(
            "admin", "directory_v1", credentials=delegated, cache_discovery=False
        )
