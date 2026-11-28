from dataclasses import replace

import pytest

from exact_dup_classifier.config import AnalysisConfig, AppConfig


class TestConfig:
    def test_defaults(self) -> None:
        config = AppConfig.from_mapping({'TYPESAFE_API_KEY': 'test'})
        assert config.analysis.dry_run is True
        assert config.analysis.acknowledge is True
        assert config.analysis.p_tp_threshold == 0.75
        assert config.clickhouse.host == 'localhost'
        assert config.telemetry.enabled is False

    def test_overrides(self) -> None:
        config = AppConfig.from_mapping(
            {
                'TYPESAFE_API_KEY': 'test',
                'OSPREY_CLICKHOUSE_HOST': 'db',
                'OSPREY_CLICKHOUSE_PORT': '8443',
                'OSPREY_CLICKHOUSE_DB': 'osprey',
                'POLL_INTERVAL_SECONDS': '60',
                'LOOKBACK_HOURS': '48',
                'MAX_EPISODES_PER_CYCLE': '5',
                'P_TP_THRESHOLD': '0.9',
                'ACKNOWLEDGE': 'off',
                'MAX_CITATIONS': '2',
                'DRY_RUN': 'yes',
            }
        )
        assert config.clickhouse.host == 'db'
        assert config.clickhouse.port == 8443
        assert config.clickhouse.database == 'osprey'
        assert config.analysis == AnalysisConfig(60, 48, 5, 0.9, True, False, 2)

    @pytest.mark.parametrize(
        'env', [{}, {'TYPESAFE_API_KEY': 'test', 'DRY_RUN': 'false'}, {'TYPESAFE_API_KEY': 'test', 'DRY_RUN': 'maybe'}]
    )
    def test_invalid_env(self, env) -> None:
        with pytest.raises(ValueError):
            AppConfig.from_mapping(env)

    @pytest.mark.parametrize(
        'name,value',
        [
            ('p_tp_threshold', float('nan')),
            ('p_tp_threshold', 1.1),
            ('max_citations', 1),
            ('max_citations', 4),
            ('lookback_hours', 0),
            ('interval_seconds', -1),
            ('max_episodes_per_cycle', 0),
        ],
    )
    def test_invalid_settings(self, name, value) -> None:
        with pytest.raises(ValueError):
            replace(AnalysisConfig(), **{name: value})

    def test_live_credentials_and_secrets(self) -> None:
        config = AppConfig.from_mapping(
            dict(
                TYPESAFE_API_KEY='secret-token',
                DRY_RUN='false',
                OZONE_HANDLE='mod.example',
                OZONE_ADMIN_PASSWORD='secret-password',
                OZONE_DID='did:plc:mod',
                OZONE_PDS='ozone.example',
            )
        )
        assert not config.analysis.dry_run
        assert 'secret-' not in repr(config)


@pytest.mark.parametrize('missing', ['OZONE_HANDLE', 'OZONE_ADMIN_PASSWORD', 'OZONE_DID', 'OZONE_PDS'])
def test_missing_live_credential_identified(missing) -> None:
    env = dict(
        TYPESAFE_API_KEY='test',
        DRY_RUN='false',
        OZONE_HANDLE='mod.example',
        OZONE_ADMIN_PASSWORD='secret',
        OZONE_DID='did:plc:mod',
        OZONE_PDS='ozone.example',
    )
    del env[missing]
    with pytest.raises(ValueError, match=missing):
        AppConfig.from_mapping(env)
