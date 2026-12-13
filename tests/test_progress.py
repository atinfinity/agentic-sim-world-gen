"""Progress on stderr for resolve, and the layer-fetch warning."""
from agentic_sim_world_gen import progress
from agentic_sim_world_gen.assets import remote_layers


def test_silent_unless_enabled(capsys):
    progress.stage(1, 3, "x")
    progress.item(1, 2, "desk")
    c = capsys.readouterr()
    assert c.out == c.err == ""
    with progress.enabled():
        progress.stage(1, 3, "x")
        progress.item(1, 2, "desk")
    c = capsys.readouterr()
    assert c.out == ""
    assert "[1/3] x" in c.err and "(1/2) desk" in c.err


def test_fetch_failure_names_parent_and_warns_once(tmp_path, capsys):
    f = remote_layers._Fetcher(tmp_path)

    class S:
        def get(self, url, timeout, stream=False):
            raise RuntimeError("404 Not Found")

    f.session = lambda: S()  # the autouse fixture patches the class's session()
    url = "https://example.com/payloads/a.usd"
    assert f.local_path(url, "https://example.com/Desk.usd") is None
    f.done.clear()
    assert f.local_path(url, "https://example.com/Other.usd") is None
    err = capsys.readouterr().err
    assert err.count("could not fetch the referenced layer") == 1
    assert "404" in err
    assert "referenced from https://example.com/Desk.usd" in err


def test_direct_fetch_failure_keeps_cannot_fetch(tmp_path, capsys):
    f = remote_layers._Fetcher(tmp_path)

    class S:
        def get(self, url, timeout, stream=False):
            raise RuntimeError("404 Not Found")

    f.session = lambda: S()  # the autouse fixture patches the class's session()
    assert f.local_path("https://example.com/a.usd") is None
    err = capsys.readouterr().err
    assert "agentic-sim-world-gen: cannot fetch https://example.com/a.usd: 404 Not Found" in err
    assert "referenced from" not in err
