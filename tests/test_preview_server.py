"""The preview server answers GET only for a Host that names this machine."""

import http.client
from urllib.parse import urlparse

import pytest
from test_preview_page import scene  # noqa: F401

from agentic_sim_world_gen.preview import server


def _get(url, host, path):
    u = urlparse(url)
    c = http.client.HTTPConnection(u.hostname, u.port)
    c.putrequest("GET", path, skip_host=True)
    c.putheader("Host", host)
    c.endheaders()
    r = c.getresponse()
    body = r.read()
    c.close()
    return r.status, body


def _paths(scene):  # noqa: F811
    n = scene.name
    return ["/", f"/{n}/preview.html", f"/{n}/scene.resolved.json", f"/{n}/api/version"]


@pytest.mark.parametrize("host", ["evil.example", "evil.example:80", "x.local"])
def test_foreign_host_is_403(scene, monkeypatch, host):  # noqa: F811
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_PREVIEW", "127.0.0.1:0")
    url = server.url_for(scene)
    for p in _paths(scene):
        assert _get(url, host, p)[0] == 403


def test_loopback_host_is_200(scene, monkeypatch):  # noqa: F811
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_PREVIEW", "127.0.0.1:0")
    url = server.url_for(scene)
    port = urlparse(url).port
    for host in (f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"):
        for p in _paths(scene):
            assert _get(url, host, p)[0] == 200


def test_wildcard_bind_allows_ip_literals_only(scene, monkeypatch):  # noqa: F811
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_PREVIEW", "0.0.0.0:0")
    url = server.url_for(scene)
    port = urlparse(url).port
    for p in _paths(scene):
        assert _get(url, f"10.0.0.8:{port}", p)[0] == 200
        assert _get(url, "evil.example", p)[0] == 403


def test_api_version_is_small_and_marks_the_page_open(scene, monkeypatch):  # noqa: F811
    import json
    import urllib.request

    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_PREVIEW", "127.0.0.1:0")
    url = server.url_for(scene)
    assert not server.page_is_open(scene)
    with urllib.request.urlopen(url.replace("preview.html", "api/version?t=1"), timeout=5) as r:
        body = r.read()
        assert r.headers["Cache-Control"] == "no-store"
    assert len(body) < 200 and set(json.loads(body)) == {"v", "usd_error"}
    assert json.loads(body)["v"] == json.loads((scene / "preview.json").read_text())["v"]
    assert server.page_is_open(scene)
    server._polled.clear()  # preview.json no longer counts as a poll
    urllib.request.urlopen(url.replace("preview.html", "preview.json"), timeout=5).read()
    assert not server.page_is_open(scene)


def test_api_version_without_scene_is_404(scene, monkeypatch):  # noqa: F811
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_PREVIEW", "127.0.0.1:0")
    url = server.url_for(scene)
    assert _get(url, f"127.0.0.1:{urlparse(url).port}", "/nothere/api/version")[0] == 404


def test_page_polls_version_and_slows_when_hidden():
    from agentic_sim_world_gen.preview.page import _JS

    assert 'fetch("api/version?t="' in _JS and 'fetch("preview.json' not in _JS
    assert "document.hidden ? 5000 : 1000" in _JS and "visibilitychange" in _JS


def test_page_is_open_allows_for_a_background_tab(scene, monkeypatch):  # noqa: F811
    server._polled[scene.resolve()] = server.time.time() - 6  # one 5 s background poll ago
    assert server.page_is_open(scene)
    server._polled[scene.resolve()] = server.time.time() - 13
    assert not server.page_is_open(scene)


def test_open_preview_of_a_missing_scene_says_so(tmp_path, monkeypatch):
    from mcp.server.mcpserver.exceptions import ToolError

    from agentic_sim_world_gen import mcp_server, service

    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_PREVIEW", "127.0.0.1:0")
    none = tmp_path / "none"
    with pytest.raises(FileNotFoundError, match="not found; create the scene first"):
        service.open_preview(none, browser=False)
    import anyio

    with pytest.raises(ToolError, match="not found; create the scene first"):
        anyio.run(lambda: mcp_server.mcp.call_tool("open_preview", {"scene_dir": str(none)}))


def test_cli_preview_of_a_missing_scene_does_not_serve(tmp_path, monkeypatch, capsys):
    from agentic_sim_world_gen import cli

    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_PREVIEW", "127.0.0.1:0")
    assert cli.main(["preview", str(tmp_path / "none"), "--serve"]) == 1
    assert "not found; create the scene first" in capsys.readouterr().err


def test_set_room_has_an_upper_limit(scene):  # noqa: F811
    import anyio

    from agentic_sim_world_gen import mcp_server, service
    from agentic_sim_world_gen.mcp_server import ToolError  # noqa: F401

    with pytest.raises(Exception, match="at most 200 m"):
        anyio.run(lambda: mcp_server.mcp.call_tool("set_room", {"scene_dir": str(scene), "width": 1e9}))
    with pytest.raises(ValueError, match="at most 30 m"):
        service.set_room(scene, height=31)
    with pytest.raises(ValueError, match="200 m"):
        server._check_room_size(201, None, None)


def _req(url, method, host, path):
    u = urlparse(url)
    c = http.client.HTTPConnection(u.hostname, u.port)
    c.putrequest(method, path, skip_host=True)
    c.putheader("Host", host)
    c.endheaders()
    r = c.getresponse()
    body = r.read()
    c.close()
    return r.status, body


def test_head_checks_host_and_has_no_body(scene, monkeypatch):  # noqa: F811
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_PREVIEW", "127.0.0.1:0")
    url = server.url_for(scene)
    ok = f"127.0.0.1:{urlparse(url).port}"
    for p in _paths(scene):
        assert _req(url, "HEAD", "evil.example", p) == (403, b"")
        status, body = _req(url, "HEAD", ok, p)
        assert body == b"" and status == (404 if p.endswith("api/version") else 200)  # HEAD is not the poll


def test_error_pages_explain_in_japanese_without_echo(scene, monkeypatch):  # noqa: F811
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_PREVIEW", "127.0.0.1:0")
    url = server.url_for(scene)
    ok = f"127.0.0.1:{urlparse(url).port}"
    s, b = _req(url, "GET", "evil.example", "/")
    assert s == 403 and "127.0.0.1 か localhost" in b.decode() and "IP アドレスで開いてください" in b.decode() and "evil.example" not in b.decode()
    s, b = _req(url, "GET", ok, "/nope<x>")
    assert s == 404 and "href='/'" in b.decode() and "nope" not in b.decode()


def test_ipv6_bound_host_is_compared_as_an_address(scene, monkeypatch):  # noqa: F811
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_PREVIEW", "[2001:db8::1]:8765")
    h = server._Handler.__new__(server._Handler)
    h.client_address = ("::1", 1)
    for value, ok in (("[2001:db8:0:0:0:0:0:1]:8765", True), ("[2001:DB8::1]", True),
                      ("[2001:db8::2]:8765", False), ("evil.example", False)):
        h.headers = {"Host": value}
        assert h._host_ok() is ok


def test_unspecified_host_in_any_spelling(monkeypatch):
    """0:0:0:0:0:0:0:0 listens on every address like ::, so an IP literal Host is allowed."""
    import ipaddress

    from agentic_sim_world_gen.preview import server

    for bound in ("0.0.0.0", "::", "0:0:0:0:0:0:0:0", ""):
        monkeypatch.setattr(server, "_address", lambda b=bound: (b, 0))
        h = object.__new__(server._Handler)
        h.headers = {"Host": "10.0.0.8:8765"}
        h.client_address = ("10.0.0.9", 1)
        assert h._host_ok(), bound
        h.headers = {"Host": "evil.example:8765"}
        assert not h._host_ok(), bound
    assert ipaddress.ip_address("0:0:0:0:0:0:0:0").is_unspecified
