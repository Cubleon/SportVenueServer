from dataclasses import dataclass
import os


def _bool_env(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _int_env(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw == "":
        return default
    return int(raw)


@dataclass(frozen=True)
class Settings:
    app_name: str = os.getenv("APP_NAME", "SportVenue API")
    environment: str = os.getenv("ENVIRONMENT", "local")
    api_prefix: str = os.getenv("API_PREFIX", "/api/v1")
    database_url: str = os.getenv(
        "DATABASE_URL",
        "postgresql+asyncpg://sportvenue:sportvenue@localhost:5432/sportvenue",
    )
    sql_echo: bool = _bool_env("SQL_ECHO", False)
    auto_create_tables: bool = _bool_env("AUTO_CREATE_TABLES", True)
    auto_seed: bool = _bool_env("AUTO_SEED", True)

    cors_origins: str = os.getenv("CORS_ORIGINS", "*")

    jwt_secret: str = os.getenv("JWT_SECRET", "change-me-before-production")
    jwt_algorithm: str = os.getenv("JWT_ALGORITHM", "HS256")
    access_token_minutes: int = _int_env("ACCESS_TOKEN_MINUTES", 15)
    refresh_token_days: int = _int_env("REFRESH_TOKEN_DAYS", 30)

    sms_ru_api_id: str = os.getenv("SMS_RU_API_ID", "")
    sms_ru_base_url: str = os.getenv("SMS_RU_BASE_URL", "https://sms.ru")
    phone_challenge_minutes: int = _int_env("PHONE_CHALLENGE_MINUTES", 5)

    smtp_host: str = os.getenv("SMTP_HOST", "smtp.gmail.com")
    smtp_port: int = _int_env("SMTP_PORT", 587)
    smtp_username: str = os.getenv("SMTP_USERNAME", "")
    smtp_password: str = os.getenv("SMTP_PASSWORD", "")
    smtp_from_name: str = os.getenv("SMTP_FROM_NAME", "SportVenue")
    email_challenge_minutes: int = _int_env("EMAIL_CHALLENGE_MINUTES", 5)
    email_challenge_max_attempts: int = _int_env("EMAIL_CHALLENGE_MAX_ATTEMPTS", 5)

    slot_lock_minutes: int = _int_env("SLOT_LOCK_MINUTES", 5)
    split_collection_hours: int = _int_env("SPLIT_COLLECTION_HOURS", 24)

    @property
    def is_production(self) -> bool:
        return self.environment.lower() in {"prod", "production"}

    @property
    def cors_origin_list(self) -> list[str]:
        if self.cors_origins.strip() == "*":
            return ["*"]
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


settings = Settings()
