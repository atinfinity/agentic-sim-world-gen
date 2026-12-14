"""The page words "Claude will handle it" by who started the server (MCP or anything else)."""

import re
import urllib.request

import pytest
from test_preview_page import scene  # noqa: F401  (fixture: a study with a desk and a chair)

from agentic_sim_world_gen import service
from agentic_sim_world_gen.preview import page, server


@pytest.fixture(autouse=True)
def _launcher():
    server.set_launcher(None)
    yield
    server.set_launcher(None)


def served(scene, monkeypatch):  # noqa: F811
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_PREVIEW", "127.0.0.1:0")
    with urllib.request.urlopen(server.url_for(scene)) as r:
        return r.read().decode()


@pytest.mark.parametrize("who,meta", [("mcp", "mcp"), ("cli", "cli"), (None, None)])
def test_launcher_meta(scene, monkeypatch, who, meta):  # noqa: F811
    server.set_launcher(who)
    h = served(scene, monkeypatch)
    if meta:
        assert f"<meta name='wg-launcher' content='{meta}'>" in h
    else:
        assert "<meta name='wg-launcher'" not in h


def test_launcher_is_set_by_cli_and_mcp(scene, monkeypatch):  # noqa: F811
    import argparse

    from agentic_sim_world_gen import cli, mcp_server

    monkeypatch.setattr(server, "url_for", lambda d: "u")
    monkeypatch.setattr(server, "open_browser", lambda *a, **k: True)
    monkeypatch.setattr("threading.Event.wait", lambda self: (_ for _ in ()).throw(KeyboardInterrupt()))
    cli.cmd_preview(argparse.Namespace(resolved=str(scene / "scene.resolved.json"), open=False, serve=True))
    assert server.LAUNCHER == "cli"
    r = mcp_server.open_preview(str(scene))
    assert server.LAUNCHER == "mcp" and r["url"]


def html_of(d):
    service.refresh(d)
    return (d / page.PAGE).read_text()


def test_claude_wording_comes_in_pairs(scene):  # noqa: F811
    h = html_of(scene)
    assert "l-other" in h  # the moods head is always on the page
    for m in re.finditer(r"<span class='l-mcp'>(.*?)</span><span class='l-other'>(.*?)</span>", h):
        assert "Claude" in m.group(1) or "Claude" in m.group(2)
        assert "次のターン" not in m.group(2)
    outside = re.sub(r"<span class='l-mcp'>.*?</span>", "", h)
    outside = re.sub(r"<script>.*?</script>|<style>.*?</style>", "", outside, flags=re.DOTALL)
    assert "次のターン" not in outside


def test_by_launcher_and_css():
    s = page._by_launcher("A", "B")
    assert s == "<span class='l-mcp'>A</span><span class='l-other'>B</span>"
    assert ".l-mcp { display:none; }" in page._CSS and "html[data-launcher=mcp] .l-other { display:none; }" in page._CSS


def test_js_toasts_branch_on_launcher():
    js = page._JS
    assert "meta[name=wg-launcher]" in js and "dataset.launcher = LAUNCHER" in js
    assert js.count('LAUNCHER === "mcp" ?') == 3
    assert "次のターン" in js and "Claude(MCP)でこのシーンを開くと" in js


def test_check_and_usd_hints_name_both_routes(scene):  # noqa: F811
    h = html_of(scene)
    for w in ("compose_scene", "check_in_isaac", "agentic-sim-world-gen compose", "agentic-sim-world-gen check"):
        assert w in h
    assert "agentic-sim-world-gen compose" in page._USD_HOWTO and "compose_scene" in page._USD_HOWTO


# --- every detail layout/validate.py, solver.py, usability.py and fill.py make (one sample each) ---------------

DETAILS = [
    "penetration 0.12 m", "penetration 0.12 m at the table's corner, where its leg stands: move the chair along the side or out",
    "stairs s1 are in the way of the door d1", "stairs s1 run into level l1: move or turn them",
    "site area 'a1' reaches into the room by 0.30 m", "site building 'b1' reaches into the room by 0.30 m",
    "footprint x[0.00,1.00] y[0.00,1.00] off the site or into the room (zone 'z1')",
    "footprint x[0.00,1.00] y[0.00,1.00] vs room 4x3", "footprint x[0.00,1.00] y[0.00,1.00] vs site 40x30",
    "footprint x[0.00,1.00] y[0.00,1.00] outside the plan's rooms",
    "inside the wall wall:north by 0.10 m", "in the way of the door door:d1 by 0.10 m",
    "runs into the ceiling beam / soffit beam:b1 by 0.10 m", "runs into the hanging light fixture:f1 by 0.10 m",
    "inside the building building:b1 by 0.10 m",
    "cuts into the raised area (set zone + layout, or z = its height) c1 by 0.10 m",
    "stands in the keep-clear area (set zone to it if intended) a1 by 0.10 m",
    "straddles the edge of the raised floor (move it fully onto it or off it) level:l1 by 0.10 m",
    "stands on the stairs stairs:s1 by 0.10 m", "runs into the railing of rail:r1 by 0.10 m", "runs into the column column:c1 by 0.10 m",
    "hangs over the edge of level l1", "hangs over the edge of level l1 (an array stands on one floor: split it at the edge)",
    "top 2.50 m > room 2.4 m", "center is not over its support",
    "0.30 m deep and 1.20 m tall on None: it has no foot and falls over - hang it on the wall (layout.wall_height) or pick one with a stand",
    "wall 'north' does not exist; walls: ['south']", "opening 'o1' does not exist; openings: ['o2']",
    "no asset found for 'desk'", "no variant set 'color'; the asset has {'a': ['x']}", "'color' has no 'red'; values: ['x']",
    "position not set", "no asset selected", "no asset selected, cannot place", "fixture 'f' is not placed",
    "refers to unknown object 'x'", "circular layout references", "support 's' is not placed", "target 't' is not placed",
    "no wall 'north'", "no wall 'north' in zone 'z1'", "an outdoor site has no ceiling to hang from",
    "layout has no placement rule and no position",
    "stretched x x1.50 to fit; pick an asset closer to the opening's size (or change the opening)",
    "covers 'w1' is not a window; windows: ['w2']",
    "0.50 m tall: longer than the 2.40 m from the floor to the ceiling; pick a shorter one",
    "3 chairs 0.60 m wide do not fit side by side at a desk 1.20 m wide: lower array.count (chairs per desk)",
    "nothing hangs on 'rack': product 0.10 x 0.10 x 0.10 m (w x d x h); 0 of 3 hooks free, rows at z 1.00",
    "hook rows [0, 1] skipped: the product does not fit there",
    "nothing fits on 'rack': product 0.10 x 0.10 x 0.10 m (w x d x h); boards: 0: z 0.50 clear open",
    "levels [0, 1] skipped: the product does not fit there",
    "0.05 m apart: both are jointed chairs (4 bodies) and PhysX blows them up when they touch, which stops the GPU physics: leave 10 cm (array spacing)",
    "the chairs are a grid of their own among the desks of 'desks': their rows drift off the desks' rows and are not tucked under. Give 'chairs' layout.in_front_of = 'desks' with array.count = chairs per desk (here 2): then each desk gets its chairs, facing it and tucked under",
    "fronts 30° apart (facing 0° and 30°); give both the same facing_deg (move_object) or layout.facing",
    "TV shows its own picture, made for cafe, shop; set room.place (set_room place=...) to check it, or set_screen with an image that fits",
    "TV shows its own picture, made for cafe, shop, not a home: set_screen with an image that fits",
    "TV has no screen or picture whose image can be replaced (none declared in asset.json `screen` / `picture`, no material that lights up a texture); pick a signage asset or a TV, or drop screen",
    "screen image not found: /x.png", "no screen material 'm'; screens: ['a']",
    'variant power=Off turns the screen off, so the image does not show; set power=On or drop screen',
    "variant power=Off makes the picture blank, so the image does not show; set power=On or drop screen",
    "faces 40° away from desk; turn it to face it (layout.facing / in_front_of, or move_object facing_deg)",
    "1.20 m from desk (> 0.9 m); move it closer (layout.in_front_of)",
    "rack is not fixed and stands 0.40 m in front of seat; it can be pushed into the way (set fixed: true on it)",
    "only 0.30 m free in front of seat (< 0.6 m; blocked by wall1); a person cannot walk up to it. move the blocker away (move_object)",
    "the TV points 40° off; face them to each other (layout.facing)", "the sofa points 40° off; face them to each other (layout.facing)",
    "3.0 m apart; a 1.00 m wide screen is best seen from 1.5–3.0 m",
    "0.50 m tall in front of window w1 (sill 0.90 m), covering 80% of it",
    "cannot be seen from entrance d1: shelf in the way (at eye height 1.5 m)",
    "only 20% of the 0.9 m in front of it is free; leave room to stand there",
    "no way from the doors to the front of it (even 0.5 m wide)", "no way from the open floor to the front of it (even 0.5 m wide)",
    "zone Z cannot be reached from the doors (even 0.5 m wide)", "the way to it is narrower than 0.9 m (people's aisle for place shop); x",
    "an empty patch 2.0 m across around (1.0, 2.0) with no fixture; add rows or lengthen them, or make the room smaller",
    "an empty patch 2.0 m across around (1.0, 2.0) with no fixture (by a door: fine if it is kept free on purpose); add rows",
    "the aisle between them is 1.8 m wide (place shop needs 1.2 m); move the rows closer and add a row, or lengthen them",
    "the aisle between them is 1.8 m wide (the photo measured 1.2 m); move the rows closer and add a row, or lengthen them",
    "3 of 4 shelf levels hold no products (75 %)",
    "no hooks found on 'rack' (Rack A)", "hook rows [3, 4] do not exist; 'rack' has 3 (0 = lowest)",
    "no shelf boards found on 'deli' (Deli case)", "levels [3, 4, 5] do not exist; 'freezer' has 3 (0 = lowest)",
    "units ['a1'] not in 'rack'",
    "stands 0.20 m tall on 5 mm: it will fall over; set fill lay_flat (on its back) or hang (on hooks)",
    "the aisle is 2 m wide where the photo measured 1.2 m (1-1.4 m): move the rows closer (set_array aisle / move_object) or add a row until it is about 1.2 m",
    "not in photo p1 but covers 50% of its view: move it out of the camera's view (behind or beside the camera) or add the photo to its seen_in",
]


@pytest.mark.parametrize("detail", DETAILS)
def test_every_validate_detail_is_japanese(scene, detail):  # noqa: F811
    sc = service.load(scene)
    line = page._issue_line(sc, {"kind": "overlap", "objects": ["desk"], "detail": detail})
    assert "lang='en'" not in line, detail
    text = re.sub(r"<[^>]+>", "", line.split("：", 1)[1])
    # no English sentence is left (ids, field names and the names in quotes may stay)
    words = re.findall(r"\b(?:the|is|are|not|and|from|with|its|has|have|but|by|of|to|in|on|at|or|it|be|no|there|away|off|into)\b",
                       re.sub(r"'[^']*'", "", text))
    assert not words, (detail, words)


def test_every_fill_reason_is_japanese(scene):  # noqa: F811
    """No reason fill.py returns stays English: pull each f-string reason out of the source, fill it with
    stand-in values and run it through _issue_line (a new reason without a _DETAILS form fails here)."""
    import ast
    import inspect

    from agentic_sim_world_gen.layout import fill

    def dummy(v: ast.FormattedValue) -> str:
        src = ast.unparse(v.value)
        if v.format_spec is not None:
            return "0.10"
        if src.startswith("len("):
            return "3"
        return {"bad": "[3, 4]", "f.units": "['a1']", "t.id": "t1", "ta.name": "Name", "sorted(skipped)": "[0, 1]",
                "sorted(set(skipped))": "[0, 1]", "free": "0"}.get(src, "1")

    def first_fstring(n: ast.AST) -> ast.JoinedStr | None:
        return next((x for x in ast.walk(n) if isinstance(x, ast.JoinedStr)), None)

    reasons = []
    for node in ast.walk(ast.parse(inspect.getsource(fill))):
        if isinstance(node, ast.Return) and isinstance(node.value, ast.Tuple) and len(node.value.elts) == 2:
            js = first_fstring(node.value.elts[1])
        elif isinstance(node, ast.Assign) and [getattr(t, "id", None) for t in node.targets] == ["problem"]:
            js = first_fstring(node.value)
        else:
            continue
        if js is not None:
            reasons.append("".join(p.value if isinstance(p, ast.Constant) else dummy(p) for p in js.values))
    assert len(reasons) >= 9, reasons  # the extraction found them all
    sc = service.load(scene)
    for r in reasons:
        line = page._issue_line(sc, {"kind": "overlap", "objects": ["desk"], "detail": r})
        assert "lang='en'" not in line, r


def test_unmatched_detail_is_kept_as_english(scene):  # noqa: F811
    line = page._issue_line(service.load(scene), {"kind": "overlap", "objects": ["desk"], "detail": "something new happened"})
    assert "<span lang='en'><span class='muted'>something new happened</span></span>" in line


def test_no_image_is_japanese():
    src = (page.__file__ and open(page.__file__, encoding="utf-8").read())
    assert "no image" not in src and "画像なし" in src


# --- no Isaac Sim on this PC -----------------------------------------------------------------------------------------------------

def _steps(monkeypatch, isaac, st=None):
    from pathlib import Path

    monkeypatch.setattr("agentic_sim_world_gen.service.isaac.isaac_python", lambda: Path("/x/python") if isaac else None)
    st = st or {"issues": [], "usd": "ok", "check": None}
    return page._steps(st, True)


def test_check_step_is_now_only_with_isaac(monkeypatch):
    assert "<a class='step now' href='#check'>" in _steps(monkeypatch, True)
    assert "<a class='step ' href='#check'>" in _steps(monkeypatch, False)
    for chk, cls in (("draft", "now"), ("ok", "done"), ("ng", "warn")):  # as before, with or without Isaac
        assert f"<a class='step {cls}' href='#check'>" in _steps(monkeypatch, False, {"issues": [], "usd": "ok", "check": chk})


def test_unrun_check_says_there_is_no_isaac(scene, monkeypatch):  # noqa: F811
    from pathlib import Path

    monkeypatch.setattr("agentic_sim_world_gen.service.isaac.isaac_python", lambda: None)
    assert "この PC には Isaac Sim がありません" in html_of(scene)
    monkeypatch.setattr("agentic_sim_world_gen.service.isaac.isaac_python", lambda: Path("/x/python"))
    assert "この PC には Isaac Sim がありません" not in html_of(scene)


# --- error pages -------------------------------------------------------------------------------------------------------

def _get(url, method="GET"):
    import urllib.error

    try:
        with urllib.request.urlopen(urllib.request.Request(url, method=method)) as r:
            return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


def test_404_is_japanese_and_does_not_echo_the_path(scene, monkeypatch):  # noqa: F811
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_PREVIEW", "127.0.0.1:0")
    url = server.url_for(scene)
    base = url.rsplit("/", 1)[0]
    code, headers, body = _get(base + "/no_such_file_zzz.html")
    assert code == 404 and "charset=utf-8" in headers["Content-Type"].lower()
    t = body.decode()
    assert "見つかりません" in t and "Error response" not in t and "no_such_file_zzz" not in t
    code, headers, body = _get(base + "/no_such_file_zzz.html", "HEAD")
    assert code == 404 and body == b""


def test_directory_listing_is_the_scene_list_only(scene, monkeypatch):  # noqa: F811
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_PREVIEW", "127.0.0.1:0")
    base = server.url_for(scene).rsplit("/", 2)[0]
    (scene.parent / "sub").mkdir(exist_ok=True)
    (scene.parent / ".history").mkdir(exist_ok=True)
    code, _, body = _get(base + "/")
    t = body.decode()
    assert code == 200 and "シーン一覧" in t and scene.name in t and ".history" not in t and ".preview" not in t
    assert "Directory listing for" not in t
    for sub in ("/sub/", f"/{scene.name}/", f"/{scene.name}/.history/"):
        code, _, body = _get(base + sub)
        assert code == 404 and "見つかりません" in body.decode()


# --- double-click outside the room -----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("english,ja", [
    ("that spot is outside the room", "部屋の外には書き込めません"),
    ("empty note", "メモが空です"),
    ("no camera for that view: write on the top view", "この視点には書き込めません。上面図でダブルクリックしてください"),
    ("that spot is not on the floor or an object", "床か物の上をダブルクリックしてください"),
    ("object is outside the room", "部屋の外には置けません"),
])
def test_note_errors_are_japanese(english, ja):
    assert server._ja(ValueError(english)) == ja


def test_plan_dblclick_checks_the_room_first():
    js = page._JS
    assert "const inRoom = (svg, p)" in js and "0.05 * f.k" in js
    i = js.index("if (!inRoom(svg, p))")
    assert "部屋の中をダブルクリックしてください" in js[i:i + 120]
    assert i < js.index('openNote(e, {view: "plan"')


def test_mcp_main_sets_launcher_for_create_scene_path(monkeypatch):
    """create_scene -> service.start_scene opens the preview without open_preview; main() must already have set it."""
    from agentic_sim_world_gen import mcp_server

    server.set_launcher(None)
    monkeypatch.setattr(mcp_server.mcp, "run", lambda *a, **k: None)
    mcp_server.main()
    assert server.LAUNCHER == "mcp"
