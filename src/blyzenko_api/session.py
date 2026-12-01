"""Session persistence and phone normalization for blyzenko-api."""

from __future__ import annotations

import json
import os
import re
import uuid
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

DEFAULT_CONFIG_DIR = Path.home() / ".config" / "blyzenko"
DEFAULT_SESSION_FILE = DEFAULT_CONFIG_DIR / "session.json"


def normalize_phone(phone: str) -> str:
    """Normalize Ukrainian phone input to E.164 format (+380XXXXXXXXX)."""
    digits = re.sub(r"\D", "", phone.strip())
    if len(digits) == 10 and digits.startswith("0"):
        digits = "38" + digits
    elif len(digits) == 9:
        digits = "380" + digits
    elif len(digits) == 12 and digits.startswith("380"):
        pass
    elif len(digits) == 11 and digits.startswith("80"):
        digits = "3" + digits
    if len(digits) != 12 or not digits.startswith("380"):
        raise ValueError(
            f"Expected Ukrainian phone number (+380XXXXXXXXX or 0XXXXXXXXX), got {phone!r}"
        )
    return f"+{digits}"


class BlyzenkoSession(BaseModel):
    """Persisted authentication and store preferences (local only, never committed)."""

    token: str | None = None
    device_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    phone: str | None = None
    store_id: str | None = None
    confirm_token: str | None = None
    is_store_confirm: bool = False
    user: dict[str, Any] = Field(default_factory=dict)

    @property
    def is_authenticated(self) -> bool:
        """Return True if an auth token is currently stored."""
        return bool(self.token)


class SessionStore:
    """Loads and saves BlyzenkoSession to disk with environment variable overrides."""

    def __init__(self, path: str | Path | None = None) -> None:
        env_path = os.environ.get("BLYZENKO_SESSION_FILE")
        self.path = Path(path or env_path or DEFAULT_SESSION_FILE)

    def load(self) -> BlyzenkoSession:
        """Load session from disk and overlay BLYZENKO_TOKEN / BLYZENKO_STORE_ID env vars."""
        data: dict[str, Any] = {}
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                data = {}
        session = BlyzenkoSession.model_validate(data)
        env_token = os.environ.get("BLYZENKO_TOKEN")
        env_store = os.environ.get("BLYZENKO_STORE_ID")
        env_phone = os.environ.get("BLYZENKO_PHONE")
        if env_token:
            session.token = env_token.strip()
        if env_store:
            session.store_id = env_store.strip()
        if env_phone:
            session.phone = env_phone.strip()
        return session

    def save(self, session: BlyzenkoSession) -> Path:
        """Persist session JSON cleanly with restrictive POSIX permissions."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(session.model_dump(mode="json"), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        if os.name == "posix":
            os.chmod(self.path, 0o600)
        return self.path

    def clear(self) -> None:
        """Delete stored token fields while preserving device_id."""
        session = self.load()
        session.token = None
        session.confirm_token = None
        session.user = {}
        self.save(session)
