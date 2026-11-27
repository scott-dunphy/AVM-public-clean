"""DNS rebinding (S2): the app answers only for the host names it is configured to serve.

A rebinding page makes the browser send ``Host: attacker.example:<port>`` to the local app; the
``Origin`` check alone does not stop that, so every method is checked against an allowlist.
"""

from __future__ import annotations

import pytest


@pytest.fixture
def default_client(app):
    """The seeded app (``app`` fixture) with the default loopback allowlist, on port 8765."""
    from fastapi.testclient import TestClient

    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        yield c


def _body():
    return {"editor": "a", "reason": "rebinding", "base": 0.09}


@pytest.mark.parametrize("host", ["attacker.example:8765", "attacker.example", "evil.test:8765", "[::ffff:1]:8765"])
def test_foreign_host_refused_on_read_and_write(default_client, host):
    r = default_client.get("/api/batches", headers={"Host": host})
    assert r.status_code == 403
    assert "host" in r.json()["detail"]
    # the rebinding write: Origin matches Host, so only the host allowlist stops it
    w = default_client.post("/api/assumptions/1/versions", json=_body(),
                            headers={"Host": host, "Origin": f"http://{host}"})
    assert w.status_code == 403


def test_foreign_host_cannot_write_even_with_matching_origin_and_known_cell(default_client):
    row_id = _first_cell_id(default_client)
    w = default_client.post(f"/api/assumptions/{row_id}/versions", json=_body(),
                            headers={"Host": "attacker.example:8765", "Origin": "http://attacker.example:8765"})
    assert w.status_code == 403
    assert len(default_client.get(f"/api/assumptions/{row_id}/history").json()["versions"]) == 1


def test_loopback_hosts_with_and_without_port_are_served(default_client):
    for host in ("127.0.0.1:8765", "127.0.0.1", "localhost:8765", "localhost", "[::1]:8765"):
        assert default_client.get("/api/batches", headers={"Host": host}).status_code == 200, host


def test_host_check_is_case_insensitive(default_client):
    assert default_client.get("/api/batches", headers={"Host": "LOCALHOST:8765"}).status_code == 200


def test_malformed_host_refused(default_client):
    assert default_client.get("/api/batches", headers={"Host": "127.0.0.1:notaport"}).status_code == 403
    assert default_client.get("/api/batches", headers={"Host": ""}).status_code == 403


def test_configured_hosts_for_remote_bind(data_root):
    from fastapi.testclient import TestClient

    from avm.web import create_app
    from avm.web.app import default_allowed_hosts

    allowed = default_allowed_hosts("192.168.1.20", 8765) + ["contoso-avm.internal:8765"]
    assert "192.168.1.20:8765" in allowed and "localhost:8765" in allowed
    app = create_app(data_root=data_root, allowed_hosts=allowed)
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        assert c.get("/api/batches", headers={"Host": "contoso-avm.internal:8765"}).status_code == 200
        assert c.get("/api/batches", headers={"Host": "192.168.1.20:8765"}).status_code == 200
        assert c.get("/api/batches", headers={"Host": "attacker.example:8765"}).status_code == 403
        # the port is part of a configured entry
        assert c.get("/api/batches", headers={"Host": "contoso-avm.internal:9999"}).status_code == 403


def test_default_bind_does_not_allow_wildcard_or_lan_names(data_root):
    from fastapi.testclient import TestClient

    from avm.web import create_app
    from avm.web.app import default_allowed_hosts

    assert default_allowed_hosts("0.0.0.0", 8765) == ["localhost:8765", "127.0.0.1:8765", "[::1]:8765"]
    with TestClient(create_app(data_root=data_root, allowed_hosts=default_allowed_hosts("127.0.0.1", 8765)),
                    base_url="http://127.0.0.1:8765") as c:
        assert c.get("/api/batches", headers={"Host": "mac.local:8765"}).status_code == 403


def test_server_passes_allowed_hosts_to_app(monkeypatch, tmp_path, fake):
    import avm.web.__main__ as main

    seen = []
    monkeypatch.setattr(main.uvicorn, "run", lambda app, **kw: None)
    monkeypatch.setattr(main, "create_app", lambda **kw: seen.append(kw) or object())
    root = fake.make_data_root(tmp_path / "srv", batch=False)
    assert main.main(["--data-root", str(root), "--port", "9001"]) == 0
    assert set(seen[-1]["allowed_hosts"]) == {"localhost:9001", "127.0.0.1:9001", "[::1]:9001"}
    assert main.main(["--data-root", str(root), "--host", "0.0.0.0", "--allow-remote", "--port", "9001",
                      "--allowed-host", "mac.internal:9001"]) == 0
    assert "mac.internal:9001" in seen[-1]["allowed_hosts"]
    assert "0.0.0.0:9001" not in seen[-1]["allowed_hosts"]


def _first_cell_id(client) -> int:
    return client.get("/api/assumptions").json()["rows"][0]["cell_id"]
