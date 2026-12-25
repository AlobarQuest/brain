import re
from enum import StrEnum
from functools import lru_cache

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_HEX64 = re.compile(r"^[0-9a-f]{64}$")


class BrainType(StrEnum):
    APP = "app"
    INFRA = "infra"
    OPEN = "open"
    CODE = "code"


class Settings(BaseSettings):
    # hide_input_in_errors: a ValidationError otherwise quotes a slice of the offending
    # value, and for these fields the value is a key.
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)
    brain_type: BrainType
    mcp_access_key: str
    # A second main key, set only while the main key is being replaced. Empty or
    # "off" disables it; equal to mcp_access_key it has no effect.
    mcp_access_key_second: str | None = None
    contributor_key: str | None = None
    # Read-only secret: GETs to the brain's declared read paths, nothing else.
    # Optional and inert when unset.
    read_key: str | None = None
    # Dedicated read-only inventory browser; does not expand existing READ_KEY grants.
    browse_key: str | None = None
    log_level: str = "INFO"
    app_env: str = "production"
    port: int = 8000
    admin_port: int = 8001
    postgres_host: str
    postgres_port: int = 5432
    postgres_user: str
    postgres_password: str
    postgres_db: str
    openrouter_api_key: str | None = None
    database_url: str | None = None
    onboard_concurrency: int = 6
    history_days: int = 90  # how long an old version or a deleted record can be restored
    infra_brain_url: str = "https://infra-brain.devonwatkins.com"

    @field_validator("mcp_access_key_second", mode="before")
    @classmethod
    def _second_off(cls, v: object) -> object:
        if isinstance(v, str) and v.strip().lower() in ("", "off"):
            return None
        return v

    @field_validator(
        "mcp_access_key", "mcp_access_key_second", "contributor_key", "read_key", "browse_key"
    )
    @classmethod
    def _hex64(cls, v: str | None, info) -> str | None:
        if v is not None and not _HEX64.match(v):
            raise ValueError(f"{info.field_name} must be 64 lowercase hex chars")
        return v

    @model_validator(mode="after")
    def _keys_must_differ(self) -> Settings:
        if self.contributor_key is not None and self.contributor_key == self.mcp_access_key:
            raise ValueError(
                "contributor_key must not equal mcp_access_key "
                "(this would let every contributor act as approver)"
            )
        # A read_key equal to either of the others silently promotes the
        # read-only consumer to that key's privileges — the same failure the
        # contributor/approver check exists to stop, one rung lower.
        if self.read_key is not None and self.read_key in (
            self.mcp_access_key,
            self.contributor_key,
        ):
            raise ValueError(
                "read_key must differ from mcp_access_key and contributor_key "
                "(this would grant the read-only consumer write access)"
            )
        if self.mcp_access_key_second is not None and self.mcp_access_key_second in (
            self.contributor_key,
            self.read_key,
        ):
            raise ValueError(
                "mcp_access_key_second must differ from contributor_key and read_key "
                "(this would grant a lower key approver access)"
            )
        if self.browse_key is not None and self.browse_key in (
            self.mcp_access_key,
            self.mcp_access_key_second,
            self.contributor_key,
            self.read_key,
        ):
            raise ValueError("browse_key must differ from all other access keys")
        return self

    def main_keys(self) -> tuple[str, ...]:
        """The keys that act as approver: the main key, then the second when it differs."""
        second = self.mcp_access_key_second
        if second is None or second == self.mcp_access_key:
            return (self.mcp_access_key,)
        return (self.mcp_access_key, second)

    def effective_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        return (
            f"postgresql+asyncpg://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()
