# pattern: Functional Core
import math
from collections.abc import Mapping
from dataclasses import dataclass, field


def _parse_bool(name: str, value: str) -> bool:
    value = value.strip().lower()
    if value in {'true', '1', 'yes', 'on'}:
        return True
    if value in {'false', '0', 'no', 'off'}:
        return False
    raise ValueError(f'{name} must be a boolean')


@dataclass(frozen=True)
class ClickHouseConfig:
    host: str = 'localhost'
    port: int = 8123
    user: str = 'default'
    password: str = field(default='clickhouse', repr=False)
    database: str = 'default'


@dataclass(frozen=True)
class AnalysisConfig:
    interval_seconds: int = 300
    lookback_hours: int = 24
    max_episodes_per_cycle: int = 100
    p_tp_threshold: float = 0.75
    dry_run: bool = True
    acknowledge: bool = True
    max_citations: int = 3

    def __post_init__(self) -> None:
        for name in ('interval_seconds', 'lookback_hours', 'max_episodes_per_cycle'):
            if getattr(self, name) <= 0:
                raise ValueError(f'{name} must be positive')
        if not 2 <= self.max_citations <= 3:
            raise ValueError('max_citations must be between 2 and 3')
        value = self.p_tp_threshold
        if not math.isfinite(value) or not 0 <= value <= 1:
            raise ValueError('threshold must be a finite probability')


@dataclass(frozen=True)
class OzoneConfig:
    handle: str = ''
    admin_password: str = field(default='', repr=False)
    did: str = ''
    pds: str = ''


@dataclass(frozen=True)
class TelemetryConfig:
    enabled: bool
    service_name: str
    service_version: str
    environment: str
    otlp_endpoint: str | None
    traces_enabled: bool
    metrics_enabled: bool

    @classmethod
    def disabled(cls) -> TelemetryConfig:
        return cls(
            enabled=False,
            service_name='exact-dup-classifier',
            service_version='0.1.0',
            environment='local',
            otlp_endpoint=None,
            traces_enabled=False,
            metrics_enabled=False,
        )

    @classmethod
    def from_mapping(cls, env: Mapping[str, str]) -> TelemetryConfig:
        enabled = _parse_bool(
            'EXACT_DUP_CLASSIFIER_OTEL_ENABLED', env.get('EXACT_DUP_CLASSIFIER_OTEL_ENABLED', 'false')
        )
        traces_enabled = _parse_bool(
            'EXACT_DUP_CLASSIFIER_OTEL_TRACES_ENABLED',
            env.get('EXACT_DUP_CLASSIFIER_OTEL_TRACES_ENABLED', 'true' if enabled else 'false'),
        )
        metrics_enabled = _parse_bool(
            'EXACT_DUP_CLASSIFIER_OTEL_METRICS_ENABLED',
            env.get('EXACT_DUP_CLASSIFIER_OTEL_METRICS_ENABLED', 'true' if enabled else 'false'),
        )
        endpoint = env.get('OTEL_EXPORTER_OTLP_ENDPOINT')
        if endpoint == '':
            endpoint = None
        return cls(
            enabled=enabled,
            service_name=env.get('EXACT_DUP_CLASSIFIER_OTEL_SERVICE_NAME', 'exact-dup-classifier'),
            service_version=env.get('EXACT_DUP_CLASSIFIER_OTEL_SERVICE_VERSION', '0.1.0'),
            environment=env.get('EXACT_DUP_CLASSIFIER_OTEL_ENVIRONMENT', 'local'),
            otlp_endpoint=endpoint,
            traces_enabled=traces_enabled,
            metrics_enabled=metrics_enabled,
        )


@dataclass(frozen=True)
class AppConfig:
    clickhouse: ClickHouseConfig = field(default_factory=ClickHouseConfig)
    analysis: AnalysisConfig = field(default_factory=AnalysisConfig)
    ozone: OzoneConfig = field(default_factory=OzoneConfig)
    typesafe_api_key: str = field(default='', repr=False)
    telemetry: TelemetryConfig = field(default_factory=TelemetryConfig.disabled)

    @classmethod
    def from_mapping(cls, env: Mapping[str, str]) -> AppConfig:
        analysis = AnalysisConfig(
            interval_seconds=int(env.get('POLL_INTERVAL_SECONDS', '300')),
            lookback_hours=int(env.get('LOOKBACK_HOURS', '24')),
            max_episodes_per_cycle=int(env.get('MAX_EPISODES_PER_CYCLE', '100')),
            p_tp_threshold=float(env.get('P_TP_THRESHOLD', '0.75')),
            dry_run=_parse_bool('DRY_RUN', env.get('DRY_RUN', 'true')),
            acknowledge=_parse_bool('ACKNOWLEDGE', env.get('ACKNOWLEDGE', 'true')),
            max_citations=int(env.get('MAX_CITATIONS', '3')),
        )
        required = ['TYPESAFE_API_KEY']
        if not analysis.dry_run:
            required += ['OZONE_HANDLE', 'OZONE_ADMIN_PASSWORD', 'OZONE_DID', 'OZONE_PDS']
        missing = [key for key in required if not env.get(key, '').strip()]
        if missing:
            raise ValueError(f'missing required environment variables: {", ".join(missing)}')
        return cls(
            clickhouse=ClickHouseConfig(
                host=env.get('OSPREY_CLICKHOUSE_HOST', 'localhost'),
                port=int(env.get('OSPREY_CLICKHOUSE_PORT', '8123')),
                user=env.get('OSPREY_CLICKHOUSE_USER', 'default'),
                password=env.get('OSPREY_CLICKHOUSE_PASSWORD', 'clickhouse'),
                database=env.get('OSPREY_CLICKHOUSE_DB', 'default'),
            ),
            analysis=analysis,
            ozone=OzoneConfig(
                *(env.get(key, '') for key in ('OZONE_HANDLE', 'OZONE_ADMIN_PASSWORD', 'OZONE_DID', 'OZONE_PDS'))
            ),
            typesafe_api_key=env.get('TYPESAFE_API_KEY', ''),
            telemetry=TelemetryConfig.from_mapping(env),
        )
