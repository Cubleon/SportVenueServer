from dataclasses import dataclass
from datetime import date
import os


DEFAULT_JWT_SECRET = "change-me-before-production"
EXAMPLE_JWT_SECRET = "replace-with-a-long-random-secret"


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


def _dates_env(name: str) -> frozenset[date]:
    return frozenset(date.fromisoformat(day.strip()) for day in os.getenv(name, "").split(",") if day.strip())


@dataclass(frozen=True)
class Settings:
    app_name: str = os.getenv("APP_NAME", "SportVenue API")
    environment: str = os.getenv("ENVIRONMENT", "production")
    api_prefix: str = os.getenv("API_PREFIX", "/api/v1")
    database_url: str = os.getenv(
        "DATABASE_URL",
        "postgresql+asyncpg://sportvenue:sportvenue@localhost:5432/sportvenue",
    )
    sql_echo: bool = _bool_env("SQL_ECHO", False)
    auto_create_tables: bool = _bool_env("AUTO_CREATE_TABLES", True)
    auto_seed: bool = _bool_env("AUTO_SEED", True)
    # Demo venues are not real clubs and auto-confirm bookings, so production
    # never loads them unless DEMO_CATALOG_ENABLED=true is set on purpose.
    demo_catalog_enabled: bool = _bool_env(
        "DEMO_CATALOG_ENABLED",
        os.getenv("ENVIRONMENT", "production").strip().lower() in {"local", "development", "dev"},
    )
    # The interactive docs and the OpenAPI schema list every route, including
    # developer and payment-administrator ones. Clients do not need them, so
    # only local development serves them unless API_DOCS_ENABLED=true is set.
    api_docs_enabled: bool = _bool_env(
        "API_DOCS_ENABLED",
        os.getenv("ENVIRONMENT", "production").strip().lower() in {"local", "development", "dev"},
    )

    cors_origins: str = os.getenv("CORS_ORIGINS", "")

    jwt_secret: str = os.getenv("JWT_SECRET", DEFAULT_JWT_SECRET)
    jwt_algorithm: str = os.getenv("JWT_ALGORITHM", "HS256")
    access_token_minutes: int = _int_env("ACCESS_TOKEN_MINUTES", 15)
    refresh_token_days: int = _int_env("REFRESH_TOKEN_DAYS", 30)
    dev_auth_enabled: bool = _bool_env("DEV_AUTH_ENABLED", False)
    local_test_moderator_enabled: bool = _bool_env("LOCAL_TEST_MODERATOR_ENABLED", False)
    local_test_club_enabled: bool = _bool_env("LOCAL_TEST_CLUB_ENABLED", False)

    sms_ru_api_id: str = os.getenv("SMS_RU_API_ID", "")
    sms_ru_base_url: str = os.getenv("SMS_RU_BASE_URL", "https://sms.ru")
    phone_challenge_minutes: int = _int_env("PHONE_CHALLENGE_MINUTES", 5)

    smtp_host: str = os.getenv("SMTP_HOST", "smtp.gmail.com")
    smtp_port: int = _int_env("SMTP_PORT", 587)
    smtp_username: str = os.getenv("SMTP_USERNAME", "")
    smtp_password: str = os.getenv("SMTP_PASSWORD", "")
    smtp_from_name: str = os.getenv("SMTP_FROM_NAME", "SportVenue")
    login_smtp_host: str = os.getenv("LOGIN_SMTP_HOST", "")
    login_smtp_port: int = _int_env("LOGIN_SMTP_PORT", 465)
    login_smtp_username: str = os.getenv("LOGIN_SMTP_USERNAME", "")
    login_smtp_password: str = os.getenv("LOGIN_SMTP_PASSWORD", "")
    terms_version: str = os.getenv("TERMS_VERSION", "2026-11-18")
    consent_version: str = os.getenv("CONSENT_VERSION", "2026-11-18")
    email_challenge_minutes: int = _int_env("EMAIL_CHALLENGE_MINUTES", 5)
    email_challenge_max_attempts: int = _int_env("EMAIL_CHALLENGE_MAX_ATTEMPTS", 5)

    slot_lock_minutes: int = _int_env("SLOT_LOCK_MINUTES", 5)
    split_collection_hours: int = _int_env("SPLIT_COLLECTION_HOURS", 24)
    payment_worker_enabled: bool = _bool_env("PAYMENT_WORKER_ENABLED", True)
    club_non_working_dates: frozenset[date] = _dates_env("CLUB_NON_WORKING_DATES")
    club_working_dates: frozenset[date] = _dates_env("CLUB_WORKING_DATES")
    payment_admin_email: str = os.getenv("PAYMENT_ADMIN_EMAIL", "")
    payment_sbp_link: str = os.getenv("PAYMENT_SBP_LINK", "")
    payment_qr_payload: str = os.getenv("PAYMENT_QR_PAYLOAD", "")
    payment_recipient_name: str = os.getenv("PAYMENT_RECIPIENT_NAME", "")
    payment_bank_name: str = os.getenv("PAYMENT_BANK_NAME", "")
    public_app_url: str = os.getenv("PUBLIC_APP_URL", "")

    @property
    def is_production(self) -> bool:
        return self.environment.strip().lower() in {"prod", "production"}

    def validate_startup(self) -> None:
        # Only the named development environments may keep a built-in secret:
        # staging, empty and unknown names are checked like production, as the
        # developer sign-in and local test account gates already treat them.
        if (self.environment.strip().lower() not in {"local", "development", "dev"}
                and self.jwt_secret.strip() in {"", DEFAULT_JWT_SECRET, EXAMPLE_JWT_SECRET}):
            raise RuntimeError(
                "Every ENVIRONMENT except local, development and dev requires a custom JWT_SECRET"
            )
        if not self.is_production:
            return
        if "*" in self.cors_origin_list:
            raise RuntimeError("Production CORS_ORIGINS cannot contain '*'")

    @property
    def login_smtp(self) -> tuple[str, int, str, str]:
        if self.login_smtp_host:
            return self.login_smtp_host, self.login_smtp_port, self.login_smtp_username, self.login_smtp_password
        if self.environment.strip().lower() in {"local", "development", "dev"}:
            return self.smtp_host, self.smtp_port, self.smtp_username, self.smtp_password
        return "", self.login_smtp_port, "", ""

    @property
    def allow_dev_auth(self) -> bool:
        return self.dev_auth_enabled and self.environment.strip().lower() in {
            "local", "development", "dev",
        }

    @property
    def allow_local_test_club(self) -> bool:
        return self.local_test_club_enabled and self.environment.strip().lower() in {
            "local", "development", "dev",
        }

    @property
    def allow_local_test_moderator(self) -> bool:
        return self.local_test_moderator_enabled and self.environment.strip().lower() in {
            "local", "development", "dev",
        }

    @property
    def cors_origin_list(self) -> list[str]:
        if self.cors_origins.strip() == "*":
            return ["*"]
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    def __post_init__(self) -> None:
        # A date cannot be both a holiday and a working day: the refund expense
        # deadline would otherwise silently treat it as non-working.
        both = self.club_non_working_dates & self.club_working_dates
        if both:
            raise ValueError(
                "CLUB_NON_WORKING_DATES and CLUB_WORKING_DATES both list "
                + ", ".join(sorted(day.isoformat() for day in both))
            )


settings = Settings()
