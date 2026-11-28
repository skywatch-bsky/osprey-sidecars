import json

import httpx
import pytest

from exact_dup_classifier.classifier import Judgment, build_label_comment
from exact_dup_classifier.config import OzoneConfig
from exact_dup_classifier.ozone import OzoneClient, OzoneWriteError


@pytest.mark.parametrize('acknowledge', [True, False])
def test_sync_payloads(episode, citations, acknowledge) -> None:
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={'accessJwt': 'test-token'})

    http = httpx.Client(transport=httpx.MockTransport(handler))
    ozone = OzoneClient(OzoneConfig('mod.example', 'test-pass', 'did:plc:mod', 'ozone.example'), client=http)
    comment = build_label_comment(episode, Judgment('true_positive', 0.96, 0.9), citations)
    ozone.apply_spam(episode.user_did, comment, acknowledge=acknowledge)
    assert len(requests) == (4 if acknowledge else 3)
    assert requests[0].url.path.endswith('com.atproto.server.createSession')
    assert json.loads(requests[0].content) == {'identifier': 'mod.example', 'password': 'test-pass'}
    assert requests[1].headers['Authorization'] == 'Bearer test-token'
    assert requests[1].headers['atproto-proxy'] == 'did:plc:mod#atproto_labeler'
    body = json.loads(requests[1].content)
    assert body['subject'] == {'$type': 'com.atproto.admin.defs#repoRef', 'did': episode.user_did}
    assert body['createdBy'] == 'did:plc:mod'
    assert body['event']['createLabelVals'] == ['spam']
    assert body['event']['negateLabelVals'] == []
    assert body['event']['comment'] == comment
    comment_event = json.loads(requests[2].content)['event']
    assert comment_event['sticky'] is False
    assert comment_event['comment'] == comment
    if acknowledge:
        assert json.loads(requests[3].content)['event']['acknowledgeAccountSubjects'] is True
    ozone.close()
    assert http.is_closed


@pytest.mark.parametrize('fail_at,applied', [(1, False), (2, False), (3, True), (4, True)])
def test_failures_no_retries(episode, citations, fail_at, applied) -> None:
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(503 if len(requests) == fail_at else 200, json={'accessJwt': 'test'})

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        ozone = OzoneClient(OzoneConfig('h', 'p', 'did:plc:mod', 'ozone.example'), client=http)
        with pytest.raises(OzoneWriteError) as caught:
            ozone.apply_spam(
                episode.user_did, build_label_comment(episode, Judgment('true_positive', 0.9, 0.9), citations)
            )
        assert caught.value.label_applied is applied
        assert len(requests) == fail_at


def test_session_reused_across_episodes(episode, citations) -> None:
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={'accessJwt': 'test-token'})

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        ozone = OzoneClient(OzoneConfig('h', 'p', 'did:plc:mod', 'ozone.example'), client=http)
        comment = build_label_comment(episode, Judgment('true_positive', 0.9, 0.9), citations)
        ozone.apply_spam(episode.user_did, comment, acknowledge=False)
        ozone.apply_spam(episode.user_did, comment, acknowledge=False)
    assert len(requests) == 5
    assert sum(r.url.path.endswith('createSession') for r in requests) == 1


def test_missing_token_prevents_label(episode, citations) -> None:
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={'accessJwt': ''})

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        ozone = OzoneClient(OzoneConfig('h', 'p', 'did:plc:mod', 'ozone.example'), client=http)
        with pytest.raises(OzoneWriteError) as caught:
            ozone.apply_spam(
                episode.user_did, build_label_comment(episode, Judgment('true_positive', 0.9, 0.9), citations)
            )
    assert len(requests) == 1
    assert caught.value.stage == 'authentication'
    assert not caught.value.label_applied
