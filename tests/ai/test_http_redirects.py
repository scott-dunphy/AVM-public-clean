"""S11: the http backend never follows a redirect, so the bearer token is not sent to another host
or downgraded to plain http. Sockets are blocked in AI tests; the transport here is a fake handler
that answers with a real 302 response, so the stdlib redirect and error handling is what runs."""

from __future__ import annotations

import email.message
import io
import json
import urllib.error
import urllib.request
import urllib.response

import pytest

from avm.ai.backends import http as http_mod
from avm.ai.backends.http import HttpBackend
from avm.ai.errors import BackendError

BODY = json.dumps({"task": "map_rent_roll"}).encode()


class FakeTransport(urllib.request.BaseHandler):
    """Answers ``https`` requests; ``reply(req)`` returns (status, headers, body)."""

    handler_order = 100

    def __init__(self, reply):
        self.reply = reply
        self.requests: list[urllib.request.Request] = []

    def https_open(self, req):
        self.requests.append(req)
        status, headers, body = self.reply(req)
        msg = email.message.Message()
        for k, v in headers.items():
            msg[k] = v
        resp = urllib.response.addinfourl(io.BytesIO(body), msg, req.full_url, status)
        resp.msg = "x"
        return resp

    def http_open(self, req):  # a plain-http target must never be reached: record it, then fail loudly
        self.requests.append(req)
        raise AssertionError(f"plain-http request made to {req.full_url}")


def _opener(transport):
    from urllib.request import HTTPDefaultErrorHandler, HTTPErrorProcessor, OpenerDirector

    od = OpenerDirector()
    for h in (transport, http_mod._NoRedirect(), HTTPErrorProcessor(), HTTPDefaultErrorHandler()):
        od.add_handler(h)
    return od


@pytest.fixture
def backend(monkeypatch):
    b = HttpBackend("https://ai.example.test/v1/complete", "model-x", api_key="secret-token")
    return b


def _install(monkeypatch, transport):
    monkeypatch.setattr(http_mod, "_opener", lambda: _opener(transport))


def test_success_still_works(monkeypatch, backend):
    transport = FakeTransport(lambda req: (200, {"Content-Type": "application/json"},
                                           b'{"output_text": "{\\"ok\\": true}", "model": "model-x"}'))
    _install(monkeypatch, transport)
    assert backend.complete(BODY) == '{"ok": true}'
    (req,) = transport.requests
    assert req.get_header("Authorization") == "Bearer secret-token"


@pytest.mark.parametrize("target", [
    "http://ai.example.test/v1/complete",  # https -> http downgrade
    "https://attacker.example/steal",  # cross-host
    "https://ai.example.test/v1/complete?moved=1",  # same host, same scheme
])
@pytest.mark.parametrize("status", [301, 302, 307, 308])
def test_redirect_is_not_followed_and_token_not_forwarded(monkeypatch, backend, target, status):
    transport = FakeTransport(lambda req: (status, {"Location": target}, b""))
    _install(monkeypatch, transport)
    with pytest.raises(BackendError, match="request failed"):
        backend.complete(BODY)
    # exactly one request was made: to the configured https endpoint, carrying the token; none to the target
    assert len(transport.requests) == 1
    assert transport.requests[0].full_url == "https://ai.example.test/v1/complete"
    assert transport.requests[0].get_header("Authorization") == "Bearer secret-token"


def test_redirect_handler_declines_every_redirect():
    handler = http_mod._NoRedirect()
    req = urllib.request.Request("https://ai.example.test/v1/complete", data=BODY, method="POST")
    assert handler.redirect_request(req, None, 302, "Found", {}, "http://ai.example.test/x") is None
