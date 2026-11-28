# pattern: Imperative Shell
from typing import Protocol

import httpx

from exact_dup_classifier.config import OzoneConfig


class OzoneWriteError(RuntimeError):
    def __init__(self, stage: str, label_applied: bool) -> None:
        super().__init__(f'failed to write Ozone {stage}')
        self.stage = stage
        self.label_applied = label_applied


class OzoneClientLike(Protocol):
    """Ozone surface consumed by main.run_cycle; unit tests substitute recording fakes."""

    def apply_spam(self, did: str, comment: str, *, acknowledge: bool = True) -> None: ...


class OzoneClient:
    def __init__(self, config: OzoneConfig, *, client: httpx.Client | None = None) -> None:
        if not all((config.handle, config.admin_password, config.did, config.pds)):
            raise ValueError('all OZONE_* credentials are required')
        if '/' in config.pds or not config.did.startswith('did:'):
            raise ValueError('OZONE_PDS must be a bare hostname and OZONE_DID must be a DID')
        self.config = config
        self._client = client if client is not None else httpx.Client(timeout=30.0)
        self._token: str | None = None

    def _post(self, method: str, body: dict[str, object], *, authenticated: bool = True) -> dict:
        response = self._client.post(
            f'https://{self.config.pds}/xrpc/{method}',
            json=body,
            headers={
                'Authorization': f'Bearer {self._token}',
                'atproto-proxy': f'{self.config.did}#atproto_labeler',
            }
            if authenticated
            else {},
        )
        response.raise_for_status()
        return response.json() if response.content else {}

    def _emit(self, did: str, event: dict[str, object]) -> None:
        self._post(
            'tools.ozone.moderation.emitEvent',
            {
                'event': event,
                'subject': {'$type': 'com.atproto.admin.defs#repoRef', 'did': did},
                'createdBy': self.config.did,
            },
        )

    def apply_spam(self, did: str, comment: str, *, acknowledge: bool = True) -> None:
        if not did.startswith('did:') or not comment.startswith('spam applied — ') or comment.count('\n- at://') < 2:
            raise ValueError('invalid account subject or missing evidence')
        label_applied = False
        stage = 'authentication'
        try:
            if self._token is None:
                self._token = self._post(
                    'com.atproto.server.createSession',
                    {
                        'identifier': self.config.handle,
                        'password': self.config.admin_password,
                    },
                    authenticated=False,
                )['accessJwt']
                if not isinstance(self._token, str) or not self._token:
                    raise ValueError('missing Ozone access token')
            stage = 'label'
            self._emit(
                did,
                {
                    '$type': 'tools.ozone.moderation.defs#modEventLabel',
                    'createLabelVals': ['spam'],
                    'negateLabelVals': [],
                    'comment': comment,
                },
            )
            label_applied = True
            stage = 'comment'
            self._emit(
                did, {'$type': 'tools.ozone.moderation.defs#modEventComment', 'comment': comment, 'sticky': False}
            )
            if acknowledge:
                stage = 'acknowledge'
                self._emit(
                    did,
                    {'$type': 'tools.ozone.moderation.defs#modEventAcknowledge', 'acknowledgeAccountSubjects': True},
                )
        except Exception as exc:
            self._token = None
            raise OzoneWriteError(stage, label_applied) from exc

    def close(self) -> None:
        self._client.close()
