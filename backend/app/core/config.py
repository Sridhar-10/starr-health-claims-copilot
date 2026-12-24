
from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    database_url: str

    soap_base_url: str
    soap_username: str
    soap_password: str

    # Where uploaded claim documents are stored.  Defaults to
    # <project>/storage/claims; override to keep an evaluation run's files
    # separate from real uploads.
    storage_dir: str | None = None

    # Remote document download (evaluation hook).  Private/loopback targets
    # are refused unless this is explicitly enabled (local testing only).
    allow_private_downloads: bool = False
    max_download_bytes: int = 10 * 1024 * 1024
    download_timeout_seconds: float = 20.0

    # Evaluation jobs processed at once (each holds a DB connection and runs OCR).
    max_concurrent_jobs: int = 3

    # Shared access token for the officer API (/api/v1) and the workbench.  When
    # empty the API is open: fine on a developer machine, not on a public host.
    access_token: str | None = None
    # Also require the token on /api/eval/*.  Off by default because the
    # evaluation caller is unknown; turn on if the caller can send a header.
    protect_eval: bool = False

    @field_validator("database_url")
    @classmethod
    def _driver(cls, value: str) -> str:
        """Hosting platforms hand out ``postgres://`` / ``postgresql://`` URLs;
        this project uses the psycopg 3 driver."""
        for prefix in ("postgres://", "postgresql://"):
            if value.startswith(prefix):
                return "postgresql+psycopg://" + value[len(prefix):]
        return value

    @field_validator("access_token")
    @classmethod
    def _blank_is_unset(cls, value: str | None) -> str | None:
        return value or None

    model_config = SettingsConfigDict(
        env_file="../.env",
        extra="ignore",
    )


settings = Settings()
