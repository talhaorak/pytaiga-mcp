"""Configuration management with secure credential handling."""

from pathlib import Path
from typing import Literal, Optional

from dotenv import load_dotenv
from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings

# Get the project root directory (parent of src/)
PROJECT_ROOT = Path(__file__).parent.parent
ENV_FILE_PATH = PROJECT_ROOT / ".env"

# Load .env file from project root
load_dotenv(dotenv_path=ENV_FILE_PATH)

AuthType = Literal["normal", "ldap", "token"]


class TaigaSettings(BaseSettings):
    """Taiga MCP server settings with secure credential handling."""

    # Connection settings
    host: str = Field(
        default="http://localhost:9000",
        alias="TAIGA_API_URL",
        description="Taiga API base URL",
    )

    # Credentials (using SecretStr for security)
    username: Optional[SecretStr] = Field(
        default=None,
        alias="TAIGA_USERNAME",
        description="Taiga username for auto-authentication",
    )
    password: Optional[SecretStr] = Field(
        default=None,
        alias="TAIGA_PASSWORD",
        description="Taiga password for auto-authentication",
    )
    auth_type: AuthType = Field(
        default="normal",
        alias="TAIGA_AUTH_TYPE",
        description=(
            "Taiga authentication type: 'normal' (local accounts), 'ldap', "
            "or 'token' (pre-issued access token)"
        ),
    )

    # Token authentication settings
    access_token: Optional[SecretStr] = Field(
        default=None,
        alias="TAIGA_TOKEN",
        description="Taiga access token (e.g. obtained after a GitLab SSO login)",
    )
    refresh_token: Optional[SecretStr] = Field(
        default=None,
        alias="TAIGA_REFRESH_TOKEN",
        description="Taiga refresh token used to renew the access token",
    )
    auto_refresh: bool = Field(
        default=True,
        alias="TAIGA_AUTO_REFRESH",
        description="Automatically renew the access token before/at expiration",
    )
    token_file: Optional[Path] = Field(
        default=None,
        alias="TAIGA_TOKEN_FILE",
        description="Path to the JSON file used to persist tokens across restarts",
    )
    token_refresh_margin: int = Field(
        default=60,
        ge=0,
        alias="TAIGA_TOKEN_REFRESH_MARGIN",
        description="Seconds before expiration at which the access token is renewed",
    )

    class Config:
        env_file = str(ENV_FILE_PATH)
        env_file_encoding = "utf-8"
        extra = "ignore"
        populate_by_name = True

    @field_validator("token_file", mode="before")
    @classmethod
    def _empty_token_file_as_none(cls, value):
        """Treat an empty TAIGA_TOKEN_FILE as 'persistence disabled'."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @model_validator(mode="after")
    def _validate_auth_mode(self) -> "TaigaSettings":
        """Validate that the selected authentication mode has what it needs."""
        if self.auth_type == "token" and not self.has_token_source:
            raise ValueError(
                "Token authentication requires at least one of TAIGA_TOKEN, "
                "TAIGA_REFRESH_TOKEN or TAIGA_TOKEN_FILE."
            )
        return self

    @property
    def has_credentials(self) -> bool:
        """Check if username/password credentials are available for auto-auth."""
        return bool(self.username and self.password)

    @property
    def is_token_mode(self) -> bool:
        """Check if token authentication is the selected mode."""
        return self.auth_type == "token"

    @property
    def has_token_source(self) -> bool:
        """Check if any token source is configured (env or persistence file)."""
        return bool(self.access_token or self.refresh_token or self.token_file)

    def get_username_value(self) -> Optional[str]:
        """Safely get username value."""
        return self.username.get_secret_value() if self.username else None

    def get_password_value(self) -> Optional[str]:
        """Safely get password value."""
        return self.password.get_secret_value() if self.password else None

    def get_access_token_value(self) -> Optional[str]:
        """Safely get the access token value."""
        return self.access_token.get_secret_value() if self.access_token else None

    def get_refresh_token_value(self) -> Optional[str]:
        """Safely get the refresh token value."""
        return self.refresh_token.get_secret_value() if self.refresh_token else None


def mask_credential(value: str, visible_chars: int = 2) -> str:
    """Mask a credential for safe logging.

    Args:
        value: The credential to mask
        visible_chars: Number of characters to show at start/end

    Returns:
        Masked string like "us****rd"
    """
    if not value:
        return "<empty>"
    if len(value) <= visible_chars * 2:
        return "*" * len(value)
    return (
        f"{value[:visible_chars]}{'*' * (len(value) - visible_chars * 2)}{value[-visible_chars:]}"
    )


# Global settings instance
settings = TaigaSettings()
