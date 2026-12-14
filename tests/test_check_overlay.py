"""The objects the last Isaac Sim check flagged, outlined on the page's top view."""

import json
import os

from agentic_sim_world_gen import service
from agentic_sim_world_gen.preview import page
from tests.test_nav import fake, make  # noqa: F401
from tests.test_usability import DOOR

OBJS = [{"id": "shelf", "query": "shelf", "layout": {"against_wall": "north"}},
        {"id": "desk", "query": "desk", "layout": {"against_wall": "south"}}]


def test_marks_only_for_a_current_failed_check():
    rep = {"unstable": ["shelf/Asset/body", "/World/Room/Walls/w0"], "sunk": ["desk", "?"],
           "no_collider": ["desk/Asset/body"]}
    m = page.check_marks({"check": "ng", "report": rep})
    lab = dict(page.PHYSICS_KINDS)
    assert m == {"shelf": [lab["unstable"]], "desk": [lab["sunk"], lab["no_collider"]]}
    assert page.check_marks({"check": "stale", "report": rep}) == {}
    assert page.check_marks({"check": "ng", "report": None}) == {}


def test_marks_for_the_purpose_checks():
    """Grasp / visibility lists name objects; a blocked path names a goal, so what blocked it is marked."""
    rep = {"unstable": ["shelf/Asset/body"], "sunk": [], "grasp_mass": ["cup"], "blocked_paths": ["dock:a"],
           "purpose_detail": {"blocked_by": {"dock:a": ["desk", "?", "/World/Room/Walls/w0"]}}}
    m = page.check_marks({"check": "ng", "report": rep})
    lab = dict(page.PHYSICS_KINDS)
    assert m == {"shelf": [lab["unstable"]], "cup": [lab["grasp_mass"]], "desk": [page.BLOCKS_PATH]}


def test_mark_svg_outlines_the_object():
    svg = ('<svg><g class="wg-obj edit" data-kind="k" data-id="a&amp;b" data-x="1"><polygon/></g>'
           '<g class="wg-obj" data-id="c"><polygon/></g></svg>')
    out = page.mark_svg(svg, {"a&b": ["fell through", "no collider"]})
    assert '<g class="wg-obj edit chk" data-check="Isaac Sim check: fell through, no collider" data-kind="k" data-id="a&amp;b" data-x="1">' in out
    assert "<title>Isaac Sim check: fell through, no collider</title><polygon/>" in out
    assert '<g class="wg-obj" data-id="c"><polygon/></g>' in out
    assert page.mark_svg(svg, {}) == svg


def test_page_marks_the_flagged_object(tmp_path):
    d = make(tmp_path, OBJS, openings=DOOR)
    (d / "scene.usda").write_text("#usda 1.0\n")
    (d / "check.json").write_text(json.dumps({"objects": {}, "unstable": ["shelf"], "sunk": [], "no_collider": []}))
    t = os.path.getmtime(d / "scene.resolved.json") + 5
    for f in ("scene.usda", "check.json"):
        os.utime(d / f, (t, t))
    html = page.render(service.load(d), d, [], {}, "0")
    assert 'class="wg-obj edit chk"' in html and html.count(" chk\"") == 1
    assert 'data-id="shelf"' in html.split(" chk\"")[1][:200]
