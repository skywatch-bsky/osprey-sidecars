# pattern: Functional Core
import hashlib
import math
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from typesafe_sdk import Choice

from exact_dup_classifier.config import AnalysisConfig

Classification = Literal['true_positive', 'false_positive', 'novel', 'uncertain']
MODEL = 'jev-1.14.0'
CLASSIFICATION_INSTRUCTIONS = """Classify an ExactDuplicateFloodRule episode.
The rule fires when ONE account posts identical cleaned top-level text >=100 times/24h.
This is a text-pipeline-only signal; there is no media information either way.
Generic spam criteria: unsolicited content, high-volume repetition, canned templates.
Judge behaviour, not sincerity.
Precedents:
(A) Recurring solicitation at high volume with engagement-bumping CTAs is spam even
if the need is genuine; ordinary-frequency genuine mutual aid is not.
(B) Persistent own-content self-promotion at sustained volume with low text diversity is spam.
(C) One identical pre-written text pasted at high volume is spam regardless of content nature.
"""
CRITERIA = {
    'true_positive': 'Spam/abuse-shaped flooding worth surfacing for review.',
    'false_positive': 'Benign repetition — content bots whose payload is media while text stays static, novelty/countdown bots, RSS/news relays, ordinary human posting.',
    'novel': 'Problematic but different tactic.',
    'uncertain': 'Insufficient context.',
}


@dataclass(frozen=True)
class Episode:
    user_did: str
    handle: str
    text: str
    episode_rows: int
    first_seen: datetime
    last_seen: datetime
    uri_count: int
    account_created_at: datetime | None
    account_age_seconds: int | None
    posts_count: int | None
    followers_count: int | None
    distinct_days: int

    @property
    def text_hash(self) -> str:
        return hashlib.sha256(self.text.encode()).hexdigest()


@dataclass(frozen=True)
class Citation:
    uri: str
    excerpt: str


@dataclass(frozen=True)
class Judgment:
    classification: Classification
    p_true_positive: float
    confidence: float

    def __post_init__(self) -> None:
        if self.classification not in CRITERIA:
            raise ValueError('unknown classification')
        for value in (self.p_true_positive, self.confidence):
            if not math.isfinite(value) or not 0 <= value <= 1:
                raise ValueError('model outputs must be finite probabilities')


def build_state(episode: Episode, citations: tuple[Citation, ...]) -> dict[str, object]:
    return {
        'text_sample': episode.text,
        'post_text_excerpts': [c.excerpt for c in citations],
        'cleaned_length': len(episode.text),
        'episode_rows': episode.episode_rows,
        'first_seen': episode.first_seen.isoformat(),
        'last_seen': episode.last_seen.isoformat(),
        'span_seconds': (episode.last_seen - episode.first_seen).total_seconds(),
        'distinct_days': episode.distinct_days,
        'uri_count': episode.uri_count,
        'account_created_at': episode.account_created_at.isoformat() if episode.account_created_at else None,
        'account_age_seconds': episode.account_age_seconds,
        'lifetime_posts': episode.posts_count,
        'followers': episode.followers_count,
    }


def build_questions() -> dict[str, Choice]:
    return {
        'classification': Choice(instructions=CLASSIFICATION_INSTRUCTIONS, criteria=CRITERIA),
    }


def should_auto_label(judgment: Judgment, config: AnalysisConfig) -> bool:
    return (
        judgment.classification == 'true_positive'
        and judgment.p_true_positive > config.p_tp_threshold
        and not config.dry_run
    )


def build_label_comment(episode: Episode, judgment: Judgment, citations: tuple[Citation, ...]) -> str:
    valid = tuple(
        c
        for c in citations
        if c.uri.startswith(f'at://{episode.user_did}/app.bsky.feed.post/')
        and c.excerpt
        and '\n' not in c.excerpt
        and '\r' not in c.excerpt
    )
    if len({c.uri for c in valid}) < 2:
        raise ValueError('label requires at least two distinct single-line verbatim citations')
    p = str(judgment.p_true_positive)
    lines = [f'spam applied — exact-duplicate flood classified spam by automated classifier (Jev p={p})', 'Evidence:']
    for c in valid:
        lines.append(
            f'- {c.uri} — "{c.excerpt}" — one of {episode.episode_rows} identical rule-hit rows '
            f'({episode.uri_count} distinct posts), first seen {episode.first_seen.isoformat()}; '
            f'Jev true_positive p={p}'
        )
    return '\n'.join(lines)
