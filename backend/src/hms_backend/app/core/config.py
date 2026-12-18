import base64
from typing import Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    environment: str = "local"
    database_url: str = "sqlite+aiosqlite:///./hms_dev.db"

    # On-demand synthetic Dev only. Empty by default, so existing deployments
    # retain their current routing. A missing configured marker rejects writes.
    on_demand_write_fence_path: str = ""

    # Public base URL used to build certificate verification links (QR codes).
    public_base_url: str = "http://127.0.0.1:8000"

    # IANA zone for Dashboard and Analytics calendar dates: "today", retest deadlines
    # and chart buckets. Timestamps stay UTC in storage and in comparisons. This is
    # deliberately separate from CustomerLocation.scheduling_timezone, which governs
    # appointment availability at a site.
    reporting_timezone: str = "Australia/Sydney"

    @field_validator("reporting_timezone")
    @classmethod
    def _known_reporting_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except Exception as exc:  # unknown key, or no tz database available
            raise ValueError(f"unknown IANA timezone: {value!r}") from exc
        return value

    # gRPC address of the certificate engine (services/certificate).
    certificate_service_address: str = "127.0.0.1:50051"
    certificate_service_timeout_seconds: float = 30.0

    # Public CA certificate that signed certificate PDFs must chain to, either as a
    # PEM file path or inline PEM text (inline suits ECS, which injects secrets as
    # environment variables). Inline PEM wins when both are set. Issuance and public
    # verification fail closed when neither is set, so a certificate is never
    # reported as signed without a trust anchor to check against. It is public
    # material: keep it stable across engine restarts.
    certificate_trust_anchor_path: str = ""
    certificate_trust_anchor_pem: str = ""

    # Object storage for certificate PDFs and media.
    #   local - filesystem-backed store (dev/single-node; not multi-task safe)
    #   s3    - Amazon S3 (multi-task safe; required for ECS/Fargate)
    object_storage_backend: Literal["local", "s3"] = "local"
    # Local backend root (dev only).
    object_storage_dir: str = "./var/object-store"
    # S3 backend. Credentials come from the environment/instance/task role
    # (never static keys in config). Region/endpoint are optional — boto3
    # resolves them from the standard AWS chain when blank.
    object_storage_s3_bucket: str = ""
    object_storage_s3_region: str = ""
    object_storage_s3_endpoint_url: str = ""  # e.g. LocalStack/MinIO
    object_storage_s3_prefix: str = ""  # optional prefix namespacing keys
    object_storage_s3_presign_expiry_seconds: int = 900
    # How long certificate/inspection evidence is kept after a customer is deleted.
    # Days win when set (DEV uses a short period for synthetic data); otherwise years.
    # The 7-year default is a placeholder, NOT an approved policy: outside local/test
    # deletion stays unavailable until HISTORY_RETENTION_APPROVAL names the approval.
    history_retention_years: int = 7
    history_retention_days: int = 0
    # Reference to the approval of this environment's retention period (ticket,
    # decision record). Recorded on every deletion batch.
    # Env: HISTORY_RETENTION_APPROVAL.
    history_retention_approval: str = ""
    # Master switch for "Delete Customer and Related Data". Off by default: a
    # deployment can carry the code without exposing the destructive action until
    # immutable evidence storage, retention and recovery are approved. Env:
    # CUSTOMER_DELETION_ENABLED. See docs/design/customer-deletion-history.md.
    customer_deletion_enabled: bool = False
    # Dedicated bucket for deleted-customer evidence: versioned, with S3 Object Lock
    # default retention, and written by a role that cannot delete or shorten
    # retention. Region, endpoint and SSE settings are shared with the media store.
    # Required for deletion outside local/test; when blank there, deletion is
    # refused rather than falling back to the ordinary media bucket.
    history_object_storage_s3_bucket: str = ""
    # How long a positive/negative protection check is reused before S3 is asked again.
    history_storage_check_ttl_seconds: int = 300
    # Server-side encryption applied on upload ("AES256" or "aws:kms"; blank off).
    object_storage_s3_sse: str = "AES256"
    object_storage_s3_sse_kms_key_id: str = ""  # required when using aws:kms

    # Issuer identity stamped onto certificates (mirrors the engine defaults).
    issuer_name: str = "BAT Engineering Pty Ltd"
    issuer_identifier: str = "ABN 00 000 000 000"

    # Redis (cache + Celery broker/backend).
    redis_url: str = "redis://127.0.0.1:6379/0"
    redis_connect_timeout_seconds: float = 0.5
    redis_command_timeout_seconds: float = 0.5
    # Cache-aside layer. Degrades gracefully: if Redis is unreachable the app
    # still serves from the database.
    cache_enabled: bool = True
    cache_ttl_seconds: int = 300
    # After a Redis failure, skip cache attempts for this long (circuit breaker)
    # so a Redis outage never adds latency to every request.
    cache_circuit_breaker_seconds: float = 30.0

    celery_broker_url: str = ""
    celery_result_backend: str = ""
    # When true, tasks run inline in the caller (no worker/broker needed) — used
    # by tests and simple local setups.
    celery_task_always_eager: bool = False
    # Max inspections a single bulk-generation request may target.
    bulk_certificate_max_items: int = 1000

    # --- Notifications (spec: Notifications & Alerting) ---
    # "console" logs messages (dev default); "live" uses email + Twilio.
    notification_channel_mode: str = "console"
    notification_sender_name: str = "BAT Engineering"
    notification_max_attempts: int = 5
    notification_retry_backoff_seconds: int = 60
    # How long a dispatcher may hold a claimed message before it is presumed dead.
    # Must exceed the slowest provider call (adapters time out at 30 s).
    notification_claim_lease_seconds: int = 300
    # How long a delivery receipt that matches no notification yet is kept before it
    # is given up on (a provider can report delivery before we have stored its id).
    notification_receipt_retention_hours: int = 48
    # Reminder cadence (days). Advance before due; escalation after overdue;
    # approaching-condemnation before the grave date.
    retest_advance_days: list[int] = Field(default_factory=lambda: [30, 14])
    retest_overdue_escalation_days: list[int] = Field(
        default_factory=lambda: [7, 14, 30]
    )
    phone_verification_ttl_seconds: int = 600
    phone_verification_max_attempts: int = 5
    # Shared secret used only by non-provider-native integrations. Empty = open
    # in local/test only; Twilio and SNS use their signed request contracts.
    notification_webhook_secret: str = ""
    # How long an unsubscribe link stays valid after it is issued. Recipients open
    # informational email days or weeks later, so this is long (90 days); a shorter
    # value only makes old emails fail with "link not valid". The expiry is inside
    # the signed token, so changing this never revives or invalidates a token's own
    # stated expiry.
    notification_unsubscribe_token_ttl_seconds: int = Field(
        default=90 * 24 * 60 * 60, ge=60
    )

    # Email — only used in "live" mode.
    notification_email_provider: Literal["smtp", "aws_ses"] = "smtp"
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_use_tls: bool = True
    email_from_address: str = "no-reply@batengineering.example"
    notification_ses_region: str = ""
    notification_ses_configuration_set: str = ""

    # SMS (Twilio) — only used in "live" mode.
    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    twilio_from: str = ""  # E.164 number or alphanumeric sender ID
    notification_twilio_status_callback_url: str = ""
    notification_sns_topic_arns: list[str] = Field(default_factory=list)

    # Auth boundary. Local development keeps explicit HMS headers available;
    # deployed environments should use bearer mode and resolve the token subject
    # against persisted HMS users.
    #   dev    - X-HMS-* headers (local only)
    #   bearer - locally issued HS256 tokens (Argon2 password login)
    #   oidc   - RS256/ES256 tokens from an external IdP (Keycloak / OCI IDs)
    auth_mode: Literal["dev", "bearer", "oidc"] = "dev"
    auth_dev_headers_enabled: bool = True
    auth_dev_allow_role_fallback: bool = True
    auth_token_leeway_seconds: int = 60

    # Local HS256 tokens (bearer mode, and the browser sign-in's access tokens).
    auth_bearer_hmac_secret: str = ""
    auth_bearer_issuer: str | None = None
    auth_bearer_audience: str | None = None

    # External OIDC provider (oidc mode). JWKS is discovered from the issuer's
    # ``/.well-known/openid-configuration`` unless a JWKS URL is given directly.
    auth_oidc_issuer: str = ""
    auth_oidc_audience: str = ""
    auth_oidc_jwks_url: str = ""
    auth_oidc_jwks_cache_seconds: int = 3600
    # If true, a valid token for an unknown subject provisions a User row (JIT).
    # Off by default: subjects must be provisioned by an admin first.
    auth_oidc_jit_provisioning: bool = False

    # --- Staff browser authentication (Task 2+) ---
    # Separate contract from the native bearer login: multi-role browser sign-in
    # with forced password change, TOTP MFA, and rotating refresh cookies.
    auth_browser_login_enabled: bool = False
    auth_mfa_required: bool = False
    # Password policy bounds (Unicode code points; no truncation).
    auth_password_min_length: int = 12
    auth_password_max_length: int = 128
    # TOTP secrets are AES-256-GCM encrypted at rest. Key is base64/urlsafe of a
    # 32-byte key; versioned so keys can be rotated without re-enrolling everyone.
    auth_mfa_encryption_key: str = ""
    auth_mfa_encryption_keys: dict[int, str] = Field(default_factory=dict)
    auth_mfa_key_version: int = 1
    auth_totp_issuer: str = "BAT Engineering HMS"
    # Recovery codes are stored only as HMAC digests keyed by this pepper.
    auth_recovery_code_pepper: str = ""
    # Challenge / session lifetimes (seconds).
    auth_browser_challenge_ttl_seconds: int = 600
    auth_browser_access_ttl_seconds: int = 900
    auth_browser_refresh_idle_ttl_seconds: int = 60 * 60 * 8
    auth_browser_refresh_absolute_ttl_seconds: int = 60 * 60 * 24 * 30
    # How long after a refresh token is rotated a second request carrying it (two tabs
    # refreshing together) is answered with an access token instead of being treated as
    # theft. 0 keeps strict reuse detection: any reuse revokes the family.
    auth_browser_refresh_reuse_grace_seconds: int = 0
    # Refresh cookie attributes.
    auth_browser_cookie_name: str = "hms_staff_refresh"
    auth_browser_cookie_path: str = "/api/v1/auth/browser"
    auth_browser_cookie_secure: bool = True
    # Exact origins allowed to call refresh/logout (CSRF hardening).
    auth_browser_allowed_origins: list[str] = Field(default_factory=list)
    # Public staff-web origin used only for password-reset links. Keep this
    # separate from the API base URL so recovery links always land in the SPA.
    auth_browser_staff_public_url: str = ""
    auth_password_reset_encryption_key: str = ""
    auth_password_reset_encryption_keys: dict[int, str] = Field(default_factory=dict)
    auth_password_reset_key_version: int = 1
    auth_password_reset_ttl_seconds: int = 900
    auth_password_reset_rate_limit_max_attempts: int = 3
    auth_password_reset_rate_limit_window_seconds: int = 900
    # Recent-auth window (seconds) required for privileged admin actions.
    auth_browser_reauth_max_age_seconds: int = 300
    # Max verification attempts against a single challenge before it is rejected.
    auth_browser_challenge_max_attempts: int = 5
    # Login throttling: a low per-account threshold protects credentials while a
    # higher per-IP threshold tolerates legitimate shared corporate networks.
    auth_login_rate_limit_max_attempts: int = 5
    auth_login_account_rate_limit_max_attempts: int = 5
    auth_login_ip_rate_limit_max_attempts: int = 50
    auth_login_rate_limit_window_seconds: int = 300
    auth_login_lockout_seconds: int = 60

    # --- HTTP edge security ---
    # Applies to every API response. CloudFront uses an equivalent policy for
    # static applications so HTML, API, and error responses stay consistent.
    security_content_security_policy: str = (
        "default-src 'self'; base-uri 'self'; form-action 'self'; "
        "frame-ancestors 'none'; object-src 'none'; script-src 'self'; "
        "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
        "connect-src 'self'; font-src 'self' data:"
    )
    security_hsts_max_age_seconds: int = Field(default=15_552_000, ge=0)
    security_max_request_body_bytes: int = Field(default=5 * 1024 * 1024, ge=1)
    security_api_rate_limit_max_requests: int = Field(default=300, ge=1)
    security_api_rate_limit_window_seconds: int = Field(default=60, ge=1)
    # Set only in ECS. CloudFront adds this random header to API origin
    # requests, preventing a caller from bypassing CDN controls through the ALB.
    security_edge_shared_secret: str = ""
    # Number of trusted proxies between the viewer and this API that each append an
    # address to X-Forwarded-For (CloudFront + ALB = 2). The viewer address is taken
    # that many entries from the right and is honoured only on requests that present
    # the edge secret. 0 ignores forwarding headers and uses the socket peer.
    security_trusted_proxy_hops: int = Field(default=0, ge=0, le=5)

    @property
    def history_retention_period_days(self) -> int:
        """Days archived evidence is protected: explicit days, else years of 365."""
        if self.history_retention_days > 0:
            return self.history_retention_days
        return 365 * max(self.history_retention_years, 0)

    @property
    def is_local_or_test(self) -> bool:
        return self.environment.lower() in {"local", "test", "development"}

    @property
    def environment_is_explicit(self) -> bool:
        """True only if ENVIRONMENT was actually supplied (env var, .env or init).

        ``environment`` defaults to ``"local"``, so an under-configured deployment
        that lost ``ENVIRONMENT`` would otherwise be indistinguishable from a
        deliberate local run.
        """
        return "environment" in self.model_fields_set

    @property
    def is_explicit_local_or_test(self) -> bool:
        return self.environment_is_explicit and self.is_local_or_test

    def auth_config_errors(self) -> list[str]:
        """Blocking auth misconfigurations. Dev-style auth needs an explicit local/test.

        Local/test operation must be selected deliberately (ENVIRONMENT=local|test).
        Anything else, including an unset ENVIRONMENT, is treated as deployed:
        header-based dev auth is refused and the credentials for the chosen mode
        must be present.
        """
        errors: list[str] = []
        if not self.environment_is_explicit:
            errors.append(
                "ENVIRONMENT must be set explicitly "
                "(local, test, dev, staging or production)"
            )
        if self.is_explicit_local_or_test:
            return errors

        if self.auth_mode == "dev":
            errors.append(
                "AUTH_MODE=dev is only allowed when ENVIRONMENT is explicitly "
                "local or test"
            )
        if self.auth_dev_headers_enabled:
            errors.append("AUTH_DEV_HEADERS_ENABLED must be false outside local/test")
        if self.auth_dev_allow_role_fallback:
            errors.append(
                "AUTH_DEV_ALLOW_ROLE_FALLBACK must be false outside local/test"
            )
        if self.auth_mode == "bearer" and not self.auth_bearer_hmac_secret:
            errors.append("AUTH_BEARER_HMAC_SECRET is required")
        if self.auth_mode == "oidc":
            if not self.auth_oidc_issuer:
                errors.append("AUTH_OIDC_ISSUER is required")
            if not self.auth_oidc_audience:
                errors.append("AUTH_OIDC_AUDIENCE is required")
        return errors

    def validate_auth_configuration(self) -> None:
        errors = self.auth_config_errors()
        if errors:
            raise RuntimeError("Invalid auth configuration: " + "; ".join(errors))

    def browser_auth_config_errors(self) -> list[str]:
        """Return blocking misconfigurations for deployed browser login.

        Empty in local/test, or when browser login is disabled. Used by the app
        startup validator so a broken auth configuration fails fast instead of
        serving a login that cannot issue or verify sessions.
        """
        if not self.auth_browser_login_enabled or self.is_local_or_test:
            return []
        errors: list[str] = []
        if self.auth_mode == "oidc":
            # Staff web signs in with a local password and mints its own bearer
            # tokens; it has no identity-provider login or step-up flow.
            errors.append(
                "AUTH_MODE=oidc is not supported with browser login; "
                "Staff web supports AUTH_MODE=bearer only"
            )
        if not self.auth_bearer_hmac_secret:
            errors.append("AUTH_BEARER_HMAC_SECRET is required")
        if self.auth_mfa_required:
            if (
                not self.auth_mfa_encryption_key
                and self.auth_mfa_key_version not in self.auth_mfa_encryption_keys
            ):
                errors.append("AUTH_MFA_ENCRYPTION_KEY is required")
            elif not all(
                _decodes_to_32_bytes(value)
                for value in [
                    *self.auth_mfa_encryption_keys.values(),
                    *(
                        [self.auth_mfa_encryption_key]
                        if self.auth_mfa_encryption_key
                        else []
                    ),
                ]
            ):
                errors.append("AUTH_MFA_ENCRYPTION_KEY values must decode to 32 bytes")
            if not self.auth_recovery_code_pepper:
                errors.append("AUTH_RECOVERY_CODE_PEPPER is required")
        if not self.auth_browser_allowed_origins:
            errors.append("AUTH_BROWSER_ALLOWED_ORIGINS must list the staff origin")
        if not self.auth_browser_staff_public_url:
            errors.append("AUTH_BROWSER_STAFF_PUBLIC_URL is required")
        if (
            not self.auth_password_reset_encryption_key
            and self.auth_password_reset_key_version
            not in self.auth_password_reset_encryption_keys
        ):
            errors.append("AUTH_PASSWORD_RESET_ENCRYPTION_KEY is required")
        elif not all(
            _decodes_to_32_bytes(value)
            for value in [
                *self.auth_password_reset_encryption_keys.values(),
                *(
                    [self.auth_password_reset_encryption_key]
                    if self.auth_password_reset_encryption_key
                    else []
                ),
            ]
        ):
            errors.append(
                "AUTH_PASSWORD_RESET_ENCRYPTION_KEY values must decode to 32 bytes"
            )
        if not self.auth_browser_cookie_secure:
            errors.append("AUTH_BROWSER_COOKIE_SECURE must be true when deployed")
        return errors

    def validate_browser_auth(self) -> None:
        errors = self.browser_auth_config_errors()
        if errors:
            raise RuntimeError(
                "Invalid browser auth configuration: " + "; ".join(errors)
            )

    def http_security_config_errors(self) -> list[str]:
        if self.security_trusted_proxy_hops and not self.security_edge_shared_secret:
            # Forwarded addresses are only trusted when the edge authenticates, so
            # this setting would be silently ignored.
            return [
                "SECURITY_TRUSTED_PROXY_HOPS requires SECURITY_EDGE_SHARED_SECRET"
            ]
        if self.is_local_or_test:
            return []
        if not self.security_edge_shared_secret:
            return ["SECURITY_EDGE_SHARED_SECRET is required"]
        if self.security_trusted_proxy_hops == 0:
            # 0 makes every client resolve to the load balancer's address, which
            # silently collapses per-client rate limits into one shared bucket.
            return ["SECURITY_TRUSTED_PROXY_HOPS must be configured outside local/test"]
        return []

    def validate_http_security(self) -> None:
        errors = self.http_security_config_errors()
        if errors:
            raise RuntimeError(
                "Invalid HTTP security configuration: " + "; ".join(errors)
            )

    def notification_security_config_errors(self) -> list[str]:
        if self.notification_channel_mode != "live":
            return []
        configured = (
            self.twilio_account_sid,
            self.twilio_auth_token,
            self.twilio_from,
            self.notification_twilio_status_callback_url,
        )
        if not any(configured):
            return []
        errors = (
            [
                "Twilio live delivery requires account SID, auth token, sender, "
                "and HTTPS status callback URL"
            ]
            if not all(configured)
            else []
        )
        callback = urlsplit(self.notification_twilio_status_callback_url)
        if (
            self.notification_twilio_status_callback_url
            and (callback.scheme != "https" or not callback.hostname)
        ):
            errors.append("Twilio status callback URL must use HTTPS")
        return errors

    def validate_notification_security(self) -> None:
        errors = self.notification_security_config_errors()
        if errors:
            raise RuntimeError(
                "Invalid notification security configuration: " + "; ".join(errors)
            )

    @property
    def effective_broker_url(self) -> str:
        return self.celery_broker_url or self.redis_url

    @property
    def effective_result_backend(self) -> str:
        return self.celery_result_backend or self.redis_url


settings = Settings()


def _decodes_to_32_bytes(raw: str) -> bool:
    padded = raw + "=" * (-len(raw) % 4)
    candidates: list[bytes] = []
    for decoder in (base64.urlsafe_b64decode, base64.b64decode):
        try:
            candidates.append(decoder(padded))
        except ValueError:
            pass
    try:
        candidates.append(bytes.fromhex(raw))
    except ValueError:
        pass
    return any(len(candidate) == 32 for candidate in candidates)
