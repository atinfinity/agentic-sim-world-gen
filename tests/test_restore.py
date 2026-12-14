"""Undo / back to a version of the history, and the direct edits on the preview page."""

import json

import pytest
from test_preview_page import scene  # noqa: F401  (fixture)

from agentic_sim_world_gen import service
from agentic_sim_world_gen.preview import page, server


def hist(d):
    return json.loads((d / page.STATE).read_text())["history"]


def test_every_logged_save_keeps_a_version(scene):  # noqa: F811
    assert service.versions(scene) == [1]  # create_scene
    service.move_object(scene, "chair", position=(1.0, 1.0))
    service.remove_object(scene, "chair")
    assert service.versions(scene) == [1, 2, 3]
    assert [e["version"] for e in hist(scene)] == [1, 2, 3]
    rows = service.version_rows(scene)
    assert rows[-1]["current"] and "削除" in rows[-1]["text"]
    service.status(scene)  # reading does not add one
    assert service.versions(scene) == [1, 2, 3]


def test_undo_then_redo(scene):  # noqa: F811
    before = service.load(scene).model_dump()
    service.remove_object(scene, "chair")
    st = service.restore(scene)
    assert st["restored"] == 1
    assert service.load(scene).model_dump() == before  # exactly as it was
    assert "戻す" in hist(scene)[-1]["text"]
    service.restore(scene)  # the restore is a save too: undoing it is the redo
    assert [o.id for o in service.load(scene).spec.objects] == ["desk"]


def test_back_to_a_version_keeps_the_notes(scene):  # noqa: F811
    service.move_object(scene, "chair", position=(1.0, 1.0))  # 2
    service.set_room(scene, width=5.0)  # 3
    service.add_note(scene, "ここに棚がほしい", position=(2.0, 1.0))
    service.restore(scene, 2)
    s = service.load(scene)
    assert s.spec.room.width == 4 and s.obj("chair").position == (1.0, 1.0)
    assert [n.text for n in s.spec.notes] == ["ここに棚がほしい"]
    with pytest.raises(ValueError, match="kept"):
        service.restore(scene, 99)


def test_old_versions_go(scene, monkeypatch):  # noqa: F811
    monkeypatch.setattr(service, "SNAPSHOTS", 3)
    for i in range(4):
        service.move_object(scene, "chair", position=(1.0 + 0.1 * i, 1.0))
    assert service.versions(scene) == [3, 4, 5]
    html = (scene / page.PAGE).read_text()
    assert html.count("class='restore'") == 2  # the kept ones but the newest
    assert "id='undo'" in html


def test_scene_from_before_keeps_where_it_was(scene):  # noqa: F811
    import shutil

    shutil.rmtree(scene / service.SNAP_DIR)
    service.remove_object(scene, "chair")
    assert service.versions(scene) == [1, 2]
    service.restore(scene)
    assert {o.id for o in service.load(scene).spec.objects} == {"desk", "chair"}


def test_duplicate(scene):  # noqa: F811
    st = service.duplicate_object(scene, "chair")
    assert st["added"] == ["chair_2"]
    s = service.load(scene)
    a, b = s.obj("chair"), s.obj("chair_2")
    assert b.layout is None and b.placed_by_user and b.position != a.position
    assert not [i for i in st["issues"] if "chair_2" in i["objects"]]
    assert service._placement(s, "chair_2").asset.name == "chair"
    assert service.duplicate_object(scene, "chair")["added"] == ["chair_3"]


def test_page_edits(scene):  # noqa: F811
    n = len(hist(scene))
    assert server.edit(scene, {"op": "duplicate", "id": "desk"})["ok"]
    assert server.edit(scene, {"op": "remove", "id": "chair"})["ok"]
    assert server.edit(scene, {"op": "room", "width": 5.0})["ok"]
    assert server.edit(scene, {"op": "light", "lighting_scale": 0.6, "light_kelvin": 2700})["ok"]
    assert server.edit(scene, {"op": "density", "density": "normal"})["ok"]
    s = service.load(scene)
    assert {o.id for o in s.spec.objects if not o.decor} == {"desk", "desk_2"}
    r = s.spec.room
    assert (r.width, r.depth, r.lighting_scale, r.light_kelvin, r.density) == (5.0, 3.0, 0.6, 2700, "normal")
    new = hist(scene)[n:]
    assert len(new) == 5 and all(e["by"] == "preview" for e in new)
    assert len(service.preview_edits(scene)) == 5  # the agent sees them on its next turn
    assert server.edit(scene, {"op": "restore"})["ok"]  # undo from the page
    assert service.load(scene).spec.room.density is None
    assert server.edit(scene, {"op": "restore", "version": hist(scene)[n]["version"]})["ok"]
    assert {o.id for o in service.load(scene).spec.objects} == {"desk", "chair", "desk_2"}


def test_page_has_the_controls(scene):  # noqa: F811
    html = (scene / page.PAGE).read_text()
    assert "id='room-edit'" in html and "data-op='room'" in html and "data-op='light'" in html
    assert html.count("class='dup'") == 2 and html.count("class='del'") == 2
    assert "id='undo'" not in html  # one version: nothing to undo yet


# --- the page's edits refuse positions that cannot be real -----------------------------------------


@pytest.mark.parametrize("pos", [[1e9, 0], [0, -1e9], [float("nan"), 0], [float("inf"), 0], [-0.2, 1]])
def test_move_outside_or_not_finite_is_refused_and_nothing_changes(scene, pos):  # noqa: F811
    before = (scene / "scene.resolved.json").read_text()
    with pytest.raises(ValueError):
        server.edit(scene, {"op": "move", "id": "chair", "position": pos})
    assert (scene / "scene.resolved.json").read_text() == before


def test_move_to_the_edge_passes_and_try_only_needs_finite(scene):  # noqa: F811
    assert server.edit(scene, {"op": "move", "id": "chair", "position": [0.0, 0.0]})["ok"]
    assert server.edit(scene, {"op": "move", "id": "chair", "position": [4.0, 3.0]})["ok"]  # 4x3 m room
    assert "issues" in server.edit(scene, {"op": "try", "id": "chair", "position": [-3, 9], "yaw_deg": 0})
    for bad in ({"position": [float("nan"), 0], "yaw_deg": 0}, {"position": [1, 1], "yaw_deg": float("inf")}):
        with pytest.raises(ValueError):
            server.edit(scene, {"op": "try", "id": "chair", **bad})
    with pytest.raises(ValueError):
        server.edit(scene, {"op": "move", "id": "chair", "facing_deg": float("nan")})


@pytest.mark.parametrize("req,want", [
    ({"op": "room", "width": -3}, "幅は0より大きい数にしてください"),
    ({"op": "room", "width": "abc"}, "数値で入れてください"),
    ({"op": "density", "density": "zzz"}, "小物の量は選べる値の中から選んでください"),
    ({"op": "move", "id": "nope", "position": [1, 1]}, "その物体が見つかりません(ページを読み込み直してください)"),
    ({"op": "move", "position": [1, 1]}, "項目が足りません(id)"),
    ({"op": "move", "id": "chair", "position": [1, 1, 1]}, "位置は x と y の 2 つで送ってください"),
    ({"op": "move", "id": "chair", "position": 5}, "位置の形式が正しくありません"),
    ({"op": "select", "id": "chair", "index": 99}, "その候補はありません"),
    ({"op": "restore", "version": 99}, "その版は残っていません"),
    ({"op": "zzz", "id": "chair"}, "この操作には対応していません"),
])
def test_ja_maps_what_the_page_gets(scene, req, want):  # noqa: F811
    try:
        server.edit(scene, req)
    except (KeyError, ValueError, IndexError, TypeError) as e:
        got = server._ja(e)
    assert got == want
    assert "pydantic" not in got and "Traceback" not in got and "Error" not in got


def test_ja_unknown_goes_in_brackets_without_url_or_class():
    got = server._ja(ValueError("something odd\nFor further information visit https://x.dev/y"))
    assert got == "変更できません(something odd)"
    assert len(server._ja(ValueError("x" * 300))) <= len("変更できません()") + 80
    assert server._ja(json.JSONDecodeError("Expecting value", "", 0)) == "送られた内容を読み取れません"
