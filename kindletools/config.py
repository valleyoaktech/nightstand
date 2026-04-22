from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    anthropic_api_key: str = ""
    # OAuth token generated via `claude setup-token` for Claude Pro/Teams
    # plans, which can't mint regular API keys. If set, takes precedence over
    # anthropic_api_key for Marker's LLM augmentation.
    anthropic_oauth_token: str = ""
    gmail_address: str = ""
    gmail_app_password: str = ""
    kindle_email: str = ""
    output_dir: str = "./output"
    marker_llm_model: str = "claude-sonnet-4-5"

    @property
    def has_llm_creds(self) -> bool:
        return bool(self.anthropic_oauth_token or self.anthropic_api_key)

    @property
    def output_path(self) -> Path:
        p = Path(self.output_dir).expanduser().resolve()
        p.mkdir(parents=True, exist_ok=True)
        return p


settings = Settings()
