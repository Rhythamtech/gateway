from typing import Literal

from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

ProviderProtocol = Literal["openai", "anthropic"]


class ProviderSettings(BaseModel):
    name: str
    protocol: ProviderProtocol
    base_url: str
    api_key: str = ""
    headers: dict[str, str] = Field(default_factory=dict)


class Settings(BaseSettings):
    APP_ENV: Literal["development", "production"]
    DATABASE_URL: str | None = Field(default=None, repr=False)
    DATABASE_POOL_SIZE: int = Field(default=5, ge=1)
    DATABASE_MAX_OVERFLOW: int = Field(default=5, ge=0)
    DATABASE_POOL_TIMEOUT: int = Field(default=30, ge=1)

    JWT_SECRET_KEY: str
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 15
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7

    PROVIDERS: list[ProviderSettings] = []
    ROUTER_DEFAULT_PROVIDER: str = ""
    ROUTER_TIMEOUT: float = 300.0
    ROUTER_MODEL_ROUTES: dict[str, str] = {}
    ROUTER_MODEL_CACHE_TTL: int = 300

    CREDITS_DEFAULT_OUTPUT_TOKENS: int = Field(default=2048, ge=1, le=1_000_000)
    CREDITS_RECONCILE_INTERVAL_SECONDS: int = Field(default=30, ge=1)
    CREDITS_REVIEW_AFTER_SECONDS: int = Field(default=900, ge=60)

    IDENTITY_DASHBOARD_ORIGIN: str = ""
    CHATGPT_IDENTITY_CLIENT_ID: str = ""
    CHATGPT_IDENTITY_TOKEN_AUTH: Literal["none", "client_secret_basic", "client_secret_post"] = "none"
    CHATGPT_IDENTITY_CLIENT_SECRET: str = Field(default="", repr=False)
    CHATGPT_IDENTITY_REDIRECT_URI: str = ""
    GOOGLE_IDENTITY_CLIENT_ID: str = ""
    GOOGLE_IDENTITY_CLIENT_SECRET: str = Field(default="", repr=False)
    GOOGLE_IDENTITY_REDIRECT_URI: str = ""

    CODEX_OAUTH_CLIENT_ID: str = "app_EMoamEEZ73f0CkXaXp7hrann"
    CODEX_OAUTH_AUTHORIZE_URL: str = "https://auth.openai.com/oauth/authorize"
    CODEX_OAUTH_TOKEN_URL: str = "https://auth.openai.com/oauth/token"
    CODEX_OAUTH_REDIRECT_URI: str = "http://localhost:1455/auth/callback"
    CODEX_RESPONSES_URL: str = "https://chatgpt.com/backend-api/codex/responses"
    CODEX_MODELS_URL: str = "https://chatgpt.com/backend-api/codex/models"
    CODEX_USAGE_URL: str = "https://chatgpt.com/backend-api/wham/usage"

    ANTIGRAVITY_OAUTH_CLIENT_ID: str = ""
    ANTIGRAVITY_OAUTH_CLIENT_SECRET: str = Field(default="", repr=False)
    ANTIGRAVITY_OAUTH_AUTHORIZE_URL: str = "https://accounts.google.com/o/oauth2/v2/auth"
    ANTIGRAVITY_OAUTH_TOKEN_URL: str = "https://oauth2.googleapis.com/token"
    ANTIGRAVITY_OAUTH_REDIRECT_URI: str = "http://localhost:8080/callback"
    ANTIGRAVITY_USERINFO_URL: str = "https://www.googleapis.com/oauth2/v1/userinfo"
    ANTIGRAVITY_LOAD_CODE_ASSIST_URL: str = "https://cloudcode-pa.googleapis.com/v1internal:loadCodeAssist"
    ANTIGRAVITY_ONBOARD_USER_URL: str = "https://cloudcode-pa.googleapis.com/v1internal:onboardUser"
    ANTIGRAVITY_API_BASE_URL: str = "https://daily-cloudcode-pa.googleapis.com"

    PROVIDER_ENCRYPTION_KEY: str = ""
    PROVIDER_REQUEST_TIMEOUT: float = 15.0
    PROVIDER_ALLOW_PRIVATE_NETWORKS: bool = False
    PROVIDER_MAX_REDIRECTS: int = 3
    PROVIDER_MAX_RESPONSE_BYTES: int = 5 * 1024 * 1024

    TELEMETRY_ENABLED: bool = False
    OTLP_EXPORTER_ENDPOINT: str = ""
    OTEL_SERVICE_NAME: str = "llm-gateway"
    OTEL_SAMPLER: str = "always_on"

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        hide_input_in_errors=True,
        extra="ignore"
    )



settings = Settings()
