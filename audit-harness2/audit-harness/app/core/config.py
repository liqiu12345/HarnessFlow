from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_ROOT = Path.home() / ".local/share/audit-harness/data"
SHARED_SECRETS = Path.home() / ".codingflow" / "secrets.env"


def _env_files() -> tuple[str, ...]:
    files = [str(PROJECT_ROOT / ".env")]
    if SHARED_SECRETS.is_file():
        files.append(str(SHARED_SECRETS))
    return tuple(files)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_env_files(),
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    app_env: str = "local"
    local_access_root: Path = Path.home() / ".local/share/audit-harness/access"
    local_host: str = "127.0.0.1"
    local_port: int = Field(default=8000, ge=1, le=65535)
    local_allowed_origins: list[str] = Field(
        default_factory=lambda: [
            "http://127.0.0.1:8000",
            "http://localhost:8000",
            "http://[::1]:8000",
        ]
    )
    local_session_seconds: int = Field(default=3600, ge=1, le=86400)
    local_bootstrap_seconds: int = Field(default=30, ge=1, le=120)
    trusted_evidence_root: Path | None = None

    @property
    def evidence_root(self):
        return self.trusted_evidence_root or self.workspace_root.parent / "trusted-evidence"

    @field_validator("local_host")
    @classmethod
    def loopback_host(cls, value):
        import ipaddress

        if value != "localhost" and not ipaddress.ip_address(value).is_loopback:
            raise ValueError("local service must bind a loopback address")
        return value

    database_url: str = f"sqlite+aiosqlite:///{DATA_ROOT / 'audit_harness.db'}"
    audit_repo_root: Path | None = None
    workspace_root: Path = DATA_ROOT / "audits"
    test_suite_cache_root: Path = DATA_ROOT / "cache" / "test-suites"
    recovery_memory_root: Path = DATA_ROOT / "cache" / "recovery"
    project_recovery_high_success_count: int = 3
    cross_recovery_deposit_repo_count: int = 3
    cross_recovery_deposit_success_count: int = 5
    cross_recovery_middle_repo_count: int = 3
    cross_recovery_middle_success_count: int = 10
    cross_recovery_high_repo_count: int = 5
    cross_recovery_high_success_count: int = 20
    recovery_base_retry_count: int = 1
    recovery_high_extra_retry_count: int = 1
    recovery_hard_max_attempts: int = 2
    default_timeout_seconds: int = 300
    service_startup_timeout_seconds: int = 30
    acceptance_request_timeout_seconds: float = Field(default=30, gt=0, le=120)
    max_log_chars: int = 12_000
    max_patch_chars: int = 200_000
    max_api_document_chars: int = 200_000
    worker_concurrency: int = Field(default=1, ge=1, le=2)
    worker_poll_seconds: float = Field(default=1, ge=0.1, le=30)
    worker_heartbeat_seconds: float = Field(default=2, ge=0.2, le=30)
    worker_lease_seconds: float = Field(default=15, ge=2, le=120)
    worker_task_timeout_seconds: float = Field(default=900, ge=2, le=7200)
    worker_cleanup_seconds: float = Field(default=20, ge=2, le=120)

    log_level: str = "INFO"
    log_dir: Path = DATA_ROOT / "logs"
    log_file_name: str = "app.log"
    error_log_file_name: str = "error.log"
    log_rotation_mode: str = "size"
    log_max_bytes: int = 20 * 1024 * 1024
    log_backup_count: int = 10
    log_when: str = "midnight"
    log_interval: int = 1
    log_request_body: bool = True
    log_response_body: bool = True
    log_llm_content: bool = True
    log_body_max_chars: int = 8_000

    llm_base_url: str = "https://api.openai.com/v1"
    llm_api_key: str = ""
    llm_model: str = ""
    llm_timeout_seconds: int = 60
    llm_temperature: float = 0
    llm_context_max_chars: int = 12_000

    environment_allowed_targets: list[str] = Field(default_factory=list)
    environment_allowed_networks: list[str] = Field(
        default_factory=lambda: ["127.0.0.0/8", "::1/128"]
    )
    environment_allowed_credentials: list[str] = Field(default_factory=list)
    compose_allowed_external_targets: list[str] = Field(default_factory=list)
    compose_allowed_external_networks: list[str] = Field(default_factory=list)
    compose_allowed_images: list[str] = Field(
        default_factory=lambda: [
            "audit-harness/python-basic:3.11",
            "postgres:16-alpine",
            "pgvector/pgvector:pg16",
            "redis:7-alpine",
        ]
    )
    compose_max_services: int = 8
    compose_max_memory: str = "1g"
    compose_max_cpus: float = 1
    compose_executor_image: str = "audit-harness/python-basic:3.11"

    sandbox_backend: str = "docker"
    sandbox_network: str = "none"
    sandbox_memory: str = "1g"
    sandbox_cpus: float = 1
    sandbox_user: str = "1000:1000"
    docker_api_timeout_seconds: int = 600
    mock_llm_port: int = 9001
    dependency_images_enabled: bool = True
    dependency_build_timeout_seconds: int = 900
    dependency_pip_index_url: str = "https://mirrors.aliyun.com/pypi/simple/"
    python_sandbox_image: str = "audit-harness/python-basic:3.11"
    python_runtime_images_raw: str = Field(
        default=(
            "3.10=audit-harness/python-basic:3.10,"
            "3.11=audit-harness/python-basic:3.11,"
            "3.12=audit-harness/python-basic:3.12"
        ),
        alias="PYTHON_RUNTIME_IMAGES",
    )
    sandbox_allowed_images_raw: str = Field(
        default=(
            "audit-harness/python-basic:3.10,"
            "audit-harness/python-basic:3.11,"
            "audit-harness/python-basic:3.12"
        ),
        alias="SANDBOX_ALLOWED_IMAGES",
    )

    @property
    def sandbox_allowed_images(self) -> set[str]:
        return {item.strip() for item in self.sandbox_allowed_images_raw.split(",") if item.strip()}

    @property
    def python_runtime_images(self) -> dict[str, str]:
        images: dict[str, str] = {}
        for item in self.python_runtime_images_raw.split(","):
            if not item.strip():
                continue
            version, _, image = item.partition("=")
            if version.strip() and image.strip():
                images[version.strip()] = image.strip()
        return images

    def ensure_runtime_dirs(self) -> None:
        self.workspace_root.mkdir(parents=True, exist_ok=True)
        self.test_suite_cache_root.mkdir(parents=True, exist_ok=True)
        self.recovery_memory_root.mkdir(parents=True, exist_ok=True)
        if self.database_url.startswith("sqlite"):
            database_path = self.database_url.rsplit("///", 1)[-1]
            if database_path and database_path != ":memory:":
                Path(database_path).expanduser().parent.mkdir(
                    parents=True,
                    exist_ok=True,
                )


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    settings.ensure_runtime_dirs()
    return settings
