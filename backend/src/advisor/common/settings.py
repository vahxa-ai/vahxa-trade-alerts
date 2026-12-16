"""Service configuration, read from environment variables prefixed with ``ADVISOR_``."""

from functools import lru_cache

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ADVISOR_", env_file=".env", extra="ignore")

    environment: str = "dev"
    service_name: str = "advisor-api"

    # Postgres + TimescaleDB. SQLAlchemy URL, e.g. postgresql+psycopg://user:pass@host:5432/advisor
    database_url: str | None = None

    kafka_bootstrap_servers: str = "localhost:9092"
    kafka_security_protocol: str = "PLAINTEXT"  # SASL_SSL in production (SASL/SCRAM over TLS)
    kafka_sasl_mechanism: str | None = None  # e.g. SCRAM-SHA-512
    kafka_sasl_username: str | None = None
    kafka_sasl_password: SecretStr | None = None
    kafka_ssl_cafile: str | None = None
    # CloudEvents `ce_type` prefix: <prefix>.<topic>.v<n>
    cloudevents_type_prefix: str = "com.vahxa.advisor"

    # Signs opaque pagination cursors so clients cannot forge them.
    cursor_secret: SecretStr = Field(default=SecretStr("dev-only-change-me"))

    # Seconds to wait for each dependency in /v1/health.
    health_check_timeout: float = 2.0

    # OIDC access-token validation. Without issuer and audience every protected endpoint answers 503:
    # there is deliberately no switch that turns authentication off.
    auth_issuer: str | None = None  # e.g. http://localhost:8081/realms/advisor
    auth_audience: str | None = None  # Keycloak needs an audience mapper to put this in `aud`
    auth_jwks_url: str | None = None  # default: jwks_uri from the issuer's discovery document
    auth_roles_claim: str = "realm_access.roles"  # dotted path to a list of role names
    auth_algorithms: list[str] = ["RS256", "ES256"]
    auth_leeway_s: int = 30  # clock skew allowed on exp/nbf/iat


@lru_cache
def get_settings() -> Settings:
    return Settings()
