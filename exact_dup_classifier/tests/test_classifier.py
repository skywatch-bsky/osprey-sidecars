from dataclasses import replace

import pytest
from typesafe_sdk import Choice

from exact_dup_classifier.classifier import (
    CLASSIFICATION_INSTRUCTIONS,
    CRITERIA,
    Judgment,
    build_label_comment,
    build_questions,
    build_state,
    should_auto_label,
)
from exact_dup_classifier.config import AnalysisConfig


class TestClassifier:
    def test_state(self, episode, citations) -> None:
        state = build_state(episode, citations)
        assert state['cleaned_length'] == len(episode.text)
        assert state['span_seconds'] == 10800
        assert state['episode_rows'] == 120
        assert state['uri_count'] == 110
        assert state['lifetime_posts'] == 5000
        assert state['followers'] == 12
        assert state['distinct_days'] == 1
        assert state['account_age_seconds'] == 7776000
        assert state['post_text_excerpts'] == [episode.text] * 3
        assert build_state(replace(episode, account_created_at=None), ())['account_created_at'] is None

    def test_question_contract(self) -> None:
        questions = build_questions()
        assert set(questions) == {'classification'}
        assert isinstance(questions['classification'], Choice)
        assert questions['classification'].instructions == CLASSIFICATION_INSTRUCTIONS
        assert questions['classification'].criteria == CRITERIA
        for phrase in [
            'ONE account',
            '>=100 times/24h',
            'no media information either way',
            'not sincerity',
            '(A)',
            '(B)',
            '(C)',
            'ordinary-frequency genuine mutual aid',
        ]:
            assert phrase in CLASSIFICATION_INSTRUCTIONS

    @pytest.mark.parametrize(
        'p,dry,classification,expected',
        [
            (0.75, False, 'true_positive', False),
            (0.7501, False, 'true_positive', True),
            (0.99, True, 'true_positive', False),
            (0.99, False, 'false_positive', False),
            (0.99, False, 'novel', False),
            (0.99, False, 'uncertain', False),
        ],
    )
    def test_decision(self, p, dry, classification, expected) -> None:
        assert should_auto_label(Judgment(classification, p, 0.99), AnalysisConfig(dry_run=dry)) is expected

    @pytest.mark.parametrize('value', [float('nan'), float('inf'), -1, 1.001])
    @pytest.mark.parametrize('field', ['p_true_positive', 'confidence'])
    def test_invalid_model_probability(self, value, field) -> None:
        with pytest.raises(ValueError):
            replace(Judgment('true_positive', 0.9, 0.8), **{field: value})

    def test_configurable_gates(self) -> None:
        judgment = Judgment('true_positive', 0.85, 0.9)
        assert not should_auto_label(judgment, AnalysisConfig(dry_run=False, p_tp_threshold=0.9))

    def test_comment_format(self, episode, citations) -> None:
        comment = build_label_comment(episode, Judgment('true_positive', 0.96, 0.9), citations)
        lines = comment.splitlines()
        assert lines[0] == 'spam applied — exact-duplicate flood classified spam by automated classifier (Jev p=0.96)'
        assert lines[1] == 'Evidence:'
        assert len(lines[2:]) == 3
        for line, citation in zip(lines[2:], citations, strict=False):
            assert line.startswith(f'- {citation.uri} — "{citation.excerpt}" — ')
            assert '120 identical rule-hit rows' in line
            assert '110 distinct posts' in line
            assert 'Jev true_positive p=0.96' in line

    def test_insufficient_citations(self, episode, citations) -> None:
        with pytest.raises(ValueError):
            build_label_comment(episode, Judgment('true_positive', 0.9, 0.9), (citations[0], citations[0]))

    def test_multiline_citations_fail_closed(self, episode, citations) -> None:
        with pytest.raises(ValueError):
            build_label_comment(
                episode,
                Judgment('true_positive', 0.9, 0.9),
                tuple(replace(c, excerpt='line1\nline2') for c in citations),
            )
