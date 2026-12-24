"""WhatsApp Cloud API client.

Two transports:
* HttpTransport calls graph.facebook.com with the system-user token.
* RecordingTransport (the default while dry_run is on) records every payload
  and returns fake message ids, so the whole flow runs without credentials.
"""

from __future__ import annotations

import itertools
import json
import urllib.error
import urllib.request
from typing import Protocol

from .config import WAConfig


class WAError(Exception):
    def __init__(self, message: str, code: int | None = None, retryable: bool = True):
        super().__init__(message)
        self.code = code
        self.retryable = retryable


class Transport(Protocol):
    def post(self, path: str, body: dict) -> dict: ...


class HttpTransport:
    def __init__(self, cfg: WAConfig, timeout: int = 20):
        if not cfg.token:
            raise WAError("KIPIMO_WA_TOKEN is not set", retryable=False)
        self.base = f"https://graph.facebook.com/{cfg.graph_version}"
        self.token = cfg.token
        self.timeout = timeout

    def post(self, path: str, body: dict) -> dict:
        req = urllib.request.Request(
            f"{self.base}/{path}", data=json.dumps(body).encode("utf-8"), method="POST",
            headers={"Authorization": f"Bearer {self.token}",
                     "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:  # noqa: S310
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            try:
                err = json.loads(e.read().decode("utf-8")).get("error", {})
            except (ValueError, AttributeError):
                err = {}
            # 4xx other than rate limiting will not fix itself on retry.
            retryable = e.code >= 500 or e.code == 429
            raise WAError(err.get("message") or f"HTTP {e.code}", err.get("code"),
                          retryable) from e
        except urllib.error.URLError as e:
            raise WAError(f"network error: {e.reason}") from e


class RecordingTransport:
    """Dry run: keeps every request in `sent`. Set `fail_next` to simulate errors."""

    def __init__(self):
        self.sent: list[tuple[str, dict]] = []
        self.fail_next: list[WAError] = []
        self._ids = itertools.count(1)

    def post(self, path: str, body: dict) -> dict:
        if self.fail_next:
            raise self.fail_next.pop(0)
        self.sent.append((path, body))
        if path.endswith("/message_templates"):
            return {"id": f"tmpl_{next(self._ids)}", "status": "PENDING", "category": body.get("category")}
        return {"messaging_product": "whatsapp",
                "contacts": [{"input": body.get("to"), "wa_id": body.get("to")}],
                "messages": [{"id": f"wamid.DRYRUN.{next(self._ids)}"}]}


class CloudClient:
    def __init__(self, cfg: WAConfig, transport: Transport | None = None):
        self.cfg = cfg
        self.transport = transport or (RecordingTransport() if cfg.dry_run else HttpTransport(cfg))

    def send(self, payload: dict) -> str:
        if not self.cfg.phone_number_id and not isinstance(self.transport, RecordingTransport):
            raise WAError("KIPIMO_WA_PHONE_NUMBER_ID is not set", retryable=False)
        resp = self.transport.post(f"{self.cfg.phone_number_id or 'DRYRUN'}/messages", payload)
        try:
            return resp["messages"][0]["id"]
        except (KeyError, IndexError, TypeError) as e:
            raise WAError(f"unexpected response: {resp}") from e

    def submit_template(self, definition: dict) -> dict:
        if not self.cfg.waba_id and not isinstance(self.transport, RecordingTransport):
            raise WAError("KIPIMO_WA_WABA_ID is not set", retryable=False)
        return self.transport.post(f"{self.cfg.waba_id or 'DRYRUN'}/message_templates", definition)
