"""Which room items the spec itself said (room_given) decide the given flag of the automatic rows."""

import inspect
import json

import pytest

from agentic_sim_world_gen import service
from agentic_sim_world_gen.preview import page
from tests.test_layout import rec

CATALOG = {"desk": [rec("desk", "desk", 1.4, 0.7, 0.74)]}
OBJ = [{"id": "desk", "label": "机", "query": "desk", "layout": {"against_wall": "north"}}]


@pytest.fixture(autouse=True)
def fake():
    service.set_provider(type("P", (), {"name": "f", "search": lambda self, q, limit=10, size=None: CATALOG.get(q, [])})())
    yield
    service.set_provider(None)


def given(d):
    return {a.item: a.given for a in service.load(d).spec.assumptions if a.auto and a.object is None}


def test_said_items_are_given(tmp_path):
    service.create_scene({"name": "t", "room": {"width": 3, "depth": 3, "floor": "wood_light"}, "objects": OBJ}, tmp_path / "t", room_given=True)
    assert given(tmp_path / "t") == {"size": True, "place": False, "floor": True, "walls": False, "lighting": False}
    assert service.load(tmp_path / "t").spec.room_given == ["size", "floor"]


def test_only_the_size_said(tmp_path):
    service.create_scene({"name": "t", "room": {"width": 3, "depth": 3}, "objects": OBJ}, tmp_path / "t", room_given=True)
    assert given(tmp_path / "t") == {"size": True, "place": False, "floor": False, "walls": False, "lighting": False}


def test_preferences_fill_is_a_guess(tmp_path, monkeypatch):
    from agentic_sim_world_gen import preferences

    monkeypatch.setattr(preferences, "_defaults", lambda: {("floor", preferences.room_target(None)): {"value": "wood_dark"}})
    service.create_scene({"name": "t", "room": {"width": 3, "depth": 3}, "objects": OBJ}, tmp_path / "t", room_given=True)
    assert service.load(tmp_path / "t").spec.room.floor == "wood_dark"
    rows = {a.item: a for a in service.load(tmp_path / "t").spec.assumptions if a.object is None}
    assert not rows["floor"].given and rows["floor"].basis == preferences.BASIS and rows["size"].given


def test_old_file_without_room_given_stays_guesses(tmp_path):
    service.create_scene({"name": "t", "room": {"width": 3, "depth": 3}, "objects": OBJ}, tmp_path / "t", room_given=True)
    f = tmp_path / "t" / "scene.resolved.json"
    data = json.loads(f.read_text(encoding="utf-8"))
    data["spec"].pop("room_given", None)
    f.write_text(json.dumps(data), encoding="utf-8")
    s = service.load(tmp_path / "t")
    assert s.spec.room_given == []
    service.move_object(tmp_path / "t", "desk", position=(1.0, 1.0))  # load -> save
    assert not any(given(tmp_path / "t").values())
    assert "room_given" not in json.loads(f.read_text(encoding="utf-8"))["spec"]


def test_room_ids_get_japanese_names(tmp_path):

    service.create_scene({"name": "t", "room": {"width": 3, "depth": 3, "floor": "wood_light"}, "objects": OBJ},
                         tmp_path / "t", room_given=True)
    scene = service.load(tmp_path / "t")
    html = page._assumptions(scene)
    assert "明るい木目(wood_light)" in html
    assert "data-value='wood_light'" in html  # the saved value is untouched
    room = type("R", (), {"floor": "mystery_floor", "place": "mystery_place"})()
    assert page.room_word(room, "floor") == "mystery_floor"  # an id the tables lack stays as it is
    assert page.room_word(room, "place") == "mystery_place"


def _html(tmp_path, room_given):

    d = tmp_path / "t"
    service.create_scene({"name": "t", "room": {"width": 3, "depth": 3, "floor": "wood_light"}, "objects": OBJ}, d, room_given=room_given)
    service.refresh(d)
    return (d / page.PAGE).read_text(encoding="utf-8")


def test_first_screen_order(tmp_path):
    h = _html(tmp_path, False)
    marks = ["<header>", "</header>", "id='usd-state'", "<section class='layout'", "id='check'", "id='cands'"]
    pos = [h.index(m) for m in marks]
    assert pos == sorted(pos)
    for later in ("<details class='assume-fold'", "<h2>参考画像"):
        if later in h:
            assert h.index(later) > h.index("<section class='layout'")


def test_assumption_fold_open_only_with_something_said(tmp_path):
    assert "<details class='assume-fold' id='assume-fold'>" in _html(tmp_path / "a", False)  # all guesses: closed
    assert "<details class='assume-fold' id='assume-fold' open>" in _html(tmp_path / "b", True)


def test_chips_link_to_existing_ids(tmp_path):
    import re

    h = _html(tmp_path, False)
    targets = re.findall(r"<a class='step[^']*' href='#([^']+)'", h)
    assert targets == ["candidates", "layout", "usd-state", "check"]
    for t in targets:
        assert f"id='{t}'" in h


def test_phone_width_css_and_fold_id(tmp_path):
    css = page._CSS
    tail = css[css.index("@media (max-width:600px)"):]
    for want in ("header { position:static", "scroll-padding-top:0", "#undo { white-space:nowrap; flex:none; }",
                 ".opts, .opts.moods { grid-template-columns:minmax(0, 1fr); }", "table.assume tr { border-bottom"):
        assert want in tail
    assert "text-decoration:none" in css[css.index(".step {"):].split("\n")[0]
    h = _html(tmp_path, False)
    assert h.count("id='assume-fold'") == 1
    assert "const followFold" in h and "followFold(doc)" in h


def test_changes_come_after_the_header():
    src = inspect.getsource(page.render)
    assert src.index("</header>") < src.index("_changes(event)")


def test_no_problems_leaves_one_line_before_the_layout(tmp_path):
    h = _html(tmp_path, False)
    before = h[h.index("id='usd-state'"):h.index("<section class='layout'")]
    assert "<li" not in before and "使い勝手の注意" not in before
    assert before.count("はみ出し・重なり・ドア前の問題なし") == 1


def test_mood_fold_stays_without_objects_or_photos(tmp_path):
    import re

    d = tmp_path / "e"
    service.create_scene({"name": "e", "room": {"width": 3, "depth": 3}, "objects": []}, d)
    service.refresh(d)
    h = (d / page.PAGE).read_text(encoding="utf-8")
    assert "moods-fold" in h  # no objects
    assert "moods-fold" in _html(tmp_path / "p", False)  # no photo either
    for t in re.findall(r"<a class='step[^']*' href='#([^']+)'", h):  # a scene without objects too
        assert f"id='{t}'" in h
    assert "id='room-edit'" in h and "<h2>部屋の編集</h2>" in h
