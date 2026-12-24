"""Separate Drive grants for archive read and backup write jobs during rotation."""
import json
import os

READ_SCOPE = "https://www.googleapis.com/auth/drive.readonly"
WRITE_SCOPE = "https://www.googleapis.com/auth/drive.file"


def grant(role):
    if role not in ("reader", "writer"):
        raise ValueError("Unknown archive role")
    mode = os.environ.get("VL_DRIVE_MODE", "")
    if mode in ("", "legacy"):
        if any(os.getenv("VL_ARCHIVE_" + name) for name in ("READER", "WRITER")):
            raise ValueError("Unknown or mixed Drive credential mode")
        return None
    if mode != "isolated" or any(os.getenv("DHAN_DRIVE_" + field) for field in
                                 ("CLIENT_ID", "CLIENT_SECRET", "REFRESH_TOKEN")):
        raise ValueError("Unknown or mixed Drive credential mode")
    try:
        raw = json.loads(os.environ["VL_ARCHIVE_" + role.upper()])
        fields = {name: raw[name].strip() for name in ("client_id", "client_secret", "refresh_token")}
        if not all(fields.values()) or raw["role"] != role:
            raise ValueError
        other = "reader" if role == "writer" else "writer"
        peer = os.environ.get("VL_ARCHIVE_" + other.upper())
        if peer:
            partner = json.loads(peer)
            if (partner["role"] != other or not partner["refresh_token"].strip()
                    or fields["refresh_token"] == partner["refresh_token"].strip()):
                raise ValueError
        return fields
    except (ValueError, TypeError, KeyError, AttributeError):
        raise ValueError("Missing, malformed or reused archive grant") from None


def backup_credentials():
    settings = grant("writer")
    if settings is None:
        from scripts.dhan_options_downloader import drive_credentials
        return drive_credentials()
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    class Writer(Credentials):
        def refresh(self, request):
            # The recovery job can outlive the first access token.
            super().refresh(request)
            if set(self.granted_scopes or ()) != {WRITE_SCOPE}:
                self.token = None
                raise ValueError("Unexpected backup grant scope")

    credentials = Writer(token=None, token_uri="https://oauth2.googleapis.com/token",
                         scopes=[WRITE_SCOPE], **settings)
    credentials.refresh(Request())
    return credentials
