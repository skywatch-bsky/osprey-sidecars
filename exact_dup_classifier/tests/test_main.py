from dataclasses import astuple, replace
from types import SimpleNamespace

import pytest

from exact_dup_classifier.config import AnalysisConfig, AppConfig, ClickHouseConfig
from exact_dup_classifier.db import ExactDupDb
from exact_dup_classifier.main import run_cycle
from exact_dup_classifier.ozone import OzoneWriteError


class FakeDb:
    def __init__(self, episode, citations) -> None:
        self.episodes = [episode]
        self.evidence = citations
        self.recorded = []
        self.since = None

    def watermark(self):
        return self.episodes[0].first_seen

    def discover(self, watermark, limit):
        self.since = watermark
        return self.episodes[:limit]

    def citations(self, episode, limit):
        return self.evidence[:limit]

    def insert_decision(self, row) -> None:
        self.recorded.append(row)


class FakeResponse:
    def __init__(self, p=0.96, classification='true_positive') -> None:
        self.choices = {
            'classification': SimpleNamespace(choice=classification, probabilities={'true_positive': p}, confidence=0.9)
        }

    def model_dump(self, **kwargs):
        return {'model': 'jev-1.14.0'}


class FakeTypeSafe:
    def __init__(self, response=None) -> None:
        self.calls = []
        self.response = response or FakeResponse()

    def system_one(self, **kwargs):
        self.calls.append(kwargs)
        return self.response


class FakeOzone:
    def __init__(self, fail=False, applied=False) -> None:
        self.calls = []
        self.fail = fail
        self.applied = applied

    def apply_spam(self, did, comment, *, acknowledge=True) -> None:
        self.calls.append((did, comment, acknowledge))
        if self.fail:
            raise OzoneWriteError('comment' if self.applied else 'label', self.applied)


def test_live_cycle(episode, citations) -> None:
    db, client, ozone = FakeDb(episode, citations), FakeTypeSafe(), FakeOzone()
    run_cycle(db, AppConfig(analysis=AnalysisConfig(dry_run=False)), client, ozone)
    assert len(client.calls) == 1
    assert len(client.calls[0]['questions']) == 1
    assert len(ozone.calls) == 1
    assert ozone.calls[0][2] is True
    assert db.recorded[0].auto_labeled == 1
    assert db.recorded[0].label_error is None
    assert db.since < episode.first_seen
    assert 'jev-1.14.0' in db.recorded[0].decision_json


@pytest.mark.parametrize('dry,p', [(True, 0.99), (False, 0.75), (False, 0.2)])
def test_no_writes_but_recorded(episode, citations, dry, p) -> None:
    db, ozone = FakeDb(episode, citations), FakeOzone()
    run_cycle(db, AppConfig(analysis=AnalysisConfig(dry_run=dry)), FakeTypeSafe(FakeResponse(p)), ozone)
    assert ozone.calls == []
    assert len(db.recorded) == 1
    assert db.recorded[0].auto_labeled == 0


@pytest.mark.parametrize('applied', [True, False])
def test_ozone_failure_continues(episode, citations, applied) -> None:
    db = FakeDb(episode, citations)
    db.episodes += [replace(episode, text='second episode')]
    ozone = FakeOzone(fail=True, applied=applied)
    run_cycle(db, AppConfig(analysis=AnalysisConfig(dry_run=False)), FakeTypeSafe(), ozone)
    assert len(ozone.calls) == len(db.recorded) == 2
    assert all(row.label_error for row in db.recorded)
    assert all(row.auto_labeled == int(applied) for row in db.recorded)


def test_insufficient_evidence_is_recorded_without_write(episode, citations) -> None:
    db, ozone = FakeDb(episode, citations[:1]), FakeOzone()
    run_cycle(db, AppConfig(analysis=AnalysisConfig(dry_run=False)), FakeTypeSafe(), ozone)
    assert not ozone.calls
    assert 'two distinct' in db.recorded[0].label_error


def test_model_failure_does_not_kill_next_episode(episode, citations) -> None:
    class FlakyTypeSafe(FakeTypeSafe):
        def system_one(self, **kwargs):
            if not self.calls:
                self.calls.append(kwargs)
                raise RuntimeError('unavailable')
            return super().system_one(**kwargs)

    db = FakeDb(episode, citations)
    db.episodes += [replace(episode, text='another episode')]
    run_cycle(db, AppConfig(), FlakyTypeSafe(), None)
    assert len(db.recorded) == 1
    assert db.recorded[0].text_sample == 'another episode'


@pytest.mark.parametrize('classification', ['false_positive', 'novel', 'uncertain'])
def test_non_tp_decision_recorded_without_label(episode, citations, classification) -> None:
    db, ozone = FakeDb(episode, citations), FakeOzone()
    response = FakeResponse(p=0.99, classification=classification)
    run_cycle(db, AppConfig(analysis=AnalysisConfig(dry_run=False)), FakeTypeSafe(response), ozone)
    assert not ozone.calls
    assert db.recorded[0].classification == classification
    assert db.recorded[0].p_true_positive == 0.99


def test_dry_run_without_ozone_client(episode, citations) -> None:
    db = FakeDb(episode, citations)
    run_cycle(db, AppConfig(), FakeTypeSafe(), None)
    assert len(db.recorded) == 1
    assert db.recorded[0].dry_run == 1
    assert db.recorded[0].auto_labeled == 0


def test_explicit_text_content_has_no_extra_gate(episode, citations) -> None:
    episode = replace(episode, text='#porn subscribe to my work')
    citations = tuple(replace(c, excerpt=episode.text) for c in citations)
    db, ozone = FakeDb(episode, citations), FakeOzone()
    client = FakeTypeSafe()
    run_cycle(db, AppConfig(analysis=AnalysisConfig(dry_run=False)), client, ozone)
    assert len(ozone.calls) == 1
    assert set(client.calls[0]['questions']) == {'classification'}
    assert db.recorded[0].auto_labeled == 1


def test_failed_insert_does_not_kill_next_episode(episode, citations) -> None:
    class FlakyDb(FakeDb):
        def insert_decision(self, row) -> None:
            if row.text_sample == episode.text:
                raise RuntimeError('insert unavailable')
            super().insert_decision(row)

    db = FlakyDb(episode, citations)
    db.episodes += [replace(episode, text='next episode')]
    run_cycle(db, AppConfig(), FakeTypeSafe(), None)
    assert len(db.recorded) == 1
    assert db.recorded[0].text_sample == 'next episode'


class DriverRowsClient:
    def __init__(self, watermark_rows, episode_rows, citation_rows) -> None:
        self.rows = {
            'maxOrNull(first_seen)': watermark_rows,
            'GROUP BY UserId, PostTextCleaned': episode_rows,
            'GROUP BY AtUri': citation_rows,
        }
        self.query_params = []
        self.inserts = []

    def query(self, sql, **kwargs):
        for marker, rows in self.rows.items():
            if marker in sql:
                if 'parameters' in kwargs:
                    self.query_params.append(kwargs['parameters'])
                return SimpleNamespace(result_rows=rows)
        raise AssertionError(f'unexpected query: {sql[:60]}')

    def insert(self, **kwargs) -> None:
        self.inserts.append(kwargs)


def test_cycle_completes_with_naive_driver_watermark(episode, citations) -> None:
    client = DriverRowsClient(
        [(episode.first_seen.replace(tzinfo=None),)],
        [astuple(episode)],
        [astuple(c) for c in citations],
    )
    db = ExactDupDb(ClickHouseConfig(), client=client)
    run_cycle(db, AppConfig(), FakeTypeSafe(), None)
    since = client.query_params[0]['watermark']
    assert since.tzinfo is not None
    assert since < episode.first_seen
    assert len(client.inserts) == 1
    inserted_first_seen = client.inserts[0]['data'][0][6]
    assert inserted_first_seen.tzinfo is not None
    assert inserted_first_seen == episode.first_seen
