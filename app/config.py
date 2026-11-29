from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # Real environment variables win over values in a local .env file.
    # Each field is read from the env var with the same name, upper-cased (extractor -> EXTRACTOR).
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # An invalid value (e.g. EXTRACTOR=banana) stops the app at startup with a clear error.
    extractor: Literal["mock", "ollama"] = "mock"

    # A relative SQLite path is relative to where the app starts (the repo root in venv mode,
    # /app in Docker), so the database lands in the ./data folder either way.
    database_url: str = "sqlite:///data/app.db"

    # Folder where uploaded receipt files are stored. Relative to where the app starts, like database_url.
    upload_dir: Path = Path("data/uploads")

    # Largest receipt file accepted, in bytes (default 10 MB). The upload is streamed to disk and
    # stopped as soon as it goes over, but the web server has already received it by then, so this
    # protects the stored files and the extractor, not the server's bandwidth (a reverse proxy would).
    max_upload_bytes: int = Field(default=10 * 1024 * 1024, gt=0)

    # Seconds the mock extractor waits before returning, to imitate a slow AI call.
    # Tests set it to 0. A negative value stops the app at startup.
    mock_delay_seconds: float = Field(default=2.0, ge=0)

    # When true, every mock extraction fails, to exercise the FAILED and retry paths.
    mock_fail: bool = False

    # How long a login lasts, in seconds (default 8 hours). Applies to the browser's cookie and, again,
    # to the server's check of the cookie's signature.
    session_max_age_seconds: int = Field(default=8 * 60 * 60, gt=0)

    # The two demo users created at app startup if their email is not in the database yet (see
    # app/services/seed.py). The defaults are FAKE, published in the README and for evaluation only:
    # anyone who deploys this for real must set their own passwords. A blank value stops the app at startup.
    demo_employee_email: str = Field(default="demo-employee@example.com", min_length=1)
    demo_employee_password: str = Field(default="demo-employee-password", min_length=1)
    demo_manager_email: str = Field(default="demo-manager@example.com", min_length=1)
    demo_manager_password: str = Field(default="demo-manager-password", min_length=1)


settings = Settings()
