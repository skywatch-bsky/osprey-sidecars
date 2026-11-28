# pattern: Imperative Shell
import json
import logging
import os
import signal
import time
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from threading import Event
from typing import Any

from typesafe_sdk import TypeSafeClient

from exact_dup_classifier.classifier import (
    MODEL,
    Judgment,
    build_label_comment,
    build_questions,
    build_state,
    should_auto_label,
)
from exact_dup_classifier.config import AppConfig
from exact_dup_classifier.db import DecisionRow, ExactDupDb, ExactDupDbLike
from exact_dup_classifier.ozone import OzoneClient, OzoneClientLike, OzoneWriteError
from exact_dup_classifier.telemetry import (
    TelemetryHandles,
    noop_telemetry,
    record_failure,
    record_run_metrics,
    setup_telemetry,
    stage_span,
)

logger = logging.getLogger('exact_dup_classifier')
_shutdown = Event()


def _handle_signal(signum: int, _frame: object) -> None:
    logger.info('shutdown requested', extra={'signal': signum})
    _shutdown.set()


def run_cycle(
    db: ExactDupDbLike,
    config: AppConfig,
    client: Any,
    ozone: OzoneClientLike | None,
    telemetry: TelemetryHandles | None = None,
) -> None:
    telemetry = telemetry or noop_telemetry()
    start = time.monotonic()
    now = datetime.now(UTC)
    watermark = db.watermark()
    # Overlap keeps failed episodes eligible after later successes advance max(first_seen).
    since = (
        min(watermark, now) - timedelta(hours=config.analysis.lookback_hours)
        if watermark
        else now - timedelta(hours=config.analysis.lookback_hours)
    )
    with stage_span(telemetry, 'exact_dup_classifier.fetch_account_rows'):
        episodes = db.discover(since, config.analysis.max_episodes_per_cycle)
    scored = labeled = 0
    for episode in episodes:
        try:
            citations = db.citations(episode, config.analysis.max_citations)
            with stage_span(telemetry, 'exact_dup_classifier.score_accounts'):
                response = client.system_one(state=build_state(episode, citations), questions=build_questions())
            choice = response.choices['classification']
            judgment = Judgment(
                choice.choice,
                choice.probabilities['true_positive'],
                choice.confidence,
            )
            response_json = response.model_dump(mode='json')
            eligible = should_auto_label(judgment, config.analysis)
            applied = False
            error = None
            if eligible:
                try:
                    comment = build_label_comment(episode, judgment, citations)
                    if ozone is None:
                        raise ValueError('Ozone client required for live labeling')
                    ozone.apply_spam(episode.user_did, comment, acknowledge=config.analysis.acknowledge)
                    applied = True
                except Exception as exc:
                    applied = isinstance(exc, OzoneWriteError) and exc.label_applied
                    error = (
                        f'{type(exc).__name__}: {exc}'
                        if isinstance(exc, (OzoneWriteError, ValueError))
                        else type(exc).__name__
                    )
                    logger.error('label operation failed', extra={'error_type': type(exc).__name__})
                    record_failure(telemetry, 'run_cycle', exc)
            detail = {
                'model': MODEL,
                'judgment': asdict(judgment),
                'state': build_state(episode, citations),
                'auto_label_eligible': eligible,
                'dry_run': config.analysis.dry_run,
                'citations': [asdict(c) for c in citations],
                'policy': asdict(config.analysis),
                'response': response_json,
            }
            db.insert_decision(
                DecisionRow(
                    now,
                    episode.user_did,
                    episode.handle,
                    episode.text_hash,
                    episode.text[:1000],
                    episode.episode_rows,
                    episode.first_seen,
                    judgment.classification,
                    judgment.p_true_positive,
                    judgment.confidence,
                    int(applied),
                    int(config.analysis.dry_run),
                    error,
                    json.dumps(detail),
                )
            )
            scored += 1
            labeled += int(applied)
        except Exception as exc:
            logger.error('episode processing failed', extra={'error_type': type(exc).__name__})
            record_failure(telemetry, 'run_cycle', exc)
    record_run_metrics(
        telemetry,
        time.monotonic() - start,
        window_days=config.analysis.lookback_hours / 24,
        accounts_fetched=len(episodes),
        accounts_scored=scored,
        bot_like_count=labeled,
        had_rows=bool(episodes),
    )
    logger.info('cycle complete', extra={'episodes': len(episodes), 'recorded': scored, 'labeled': labeled})


def main() -> None:
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)
    config = AppConfig.from_mapping(os.environ)
    telemetry = setup_telemetry(config.telemetry)
    db = None
    ozone = None
    try:
        db = ExactDupDb(config.clickhouse)
        db.ensure_table()
        ozone = None if config.analysis.dry_run else OzoneClient(config.ozone)
        with TypeSafeClient(api_key=config.typesafe_api_key, model=MODEL) as client:
            while not _shutdown.is_set():
                try:
                    run_cycle(db, config, client, ozone, telemetry)
                except Exception as exc:
                    logger.error('cycle failed', extra={'error_type': type(exc).__name__})
                _shutdown.wait(config.analysis.interval_seconds)
    finally:
        if db:
            db.close()
        if ozone:
            ozone.close()
        telemetry.shutdown()


if __name__ == '__main__':
    main()
