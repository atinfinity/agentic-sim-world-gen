"""Seat entry checks: seat_entry_gap / seat_front_movable (no network, synthetic scenes)."""
import pytest

from agentic_sim_world_gen import service
from agentic_sim_world_gen.layout.usability import SEAT_CHAIR_GAP, SEAT_ENTRY_GAP
from tests.test_layout import rec

CATALOG = {
    "booth": [rec("booth", "seat", 1.4, 0.6, 0.9)],
    "chair": [rec("chair", "chair", 0.5, 0.5, 0.9)],
    "high chair": [rec("hchair", "chair", 0.4, 0.4, 0.9)],
    "table": [rec("table", "table", 0.8, 0.8, 0.74)],
}
SEAT_KINDS = {"seat_entry_gap", "seat_front_movable"}


@pytest.fixture(autouse=True)
def fake():
    service.set_provider(type("P", (), {"name": "f", "search": lambda self, q, limit=10, size=None: CATALOG.get(q, [])})())
    yield
    service.set_provider(None)


def make(tmp_path, objects, actors=True):
    spec = {"name": "t", "room": {"width": 8.0, "depth": 8.0, "height": 2.6}, "objects": objects}
    if actors:
        spec["actors"] = True
    return service.create_scene(spec, tmp_path / "t")


def seats(st, kind=None):
    return [i for i in st["usability"] if i["kind"] in ((kind,) if kind else SEAT_KINDS)]


def facing_north(o):
    """yaw so that the fake asset (front -Y at yaw 0) faces +Y."""
    return {**o, "yaw_deg": 180.0}


def booth_and_table(gap, depth=0.6, table_extra=None):
    # booth centre y=3.0, faces +Y: front edge at 3.0 + depth/2; the table (0.8 deep) starts `gap` further
    fy = 3.0 + depth / 2
    return [
        facing_north({"id": "booth", "query": "booth", "position": [4.0, 3.0], "seat": {"spots": 2}}),
        {"id": "table", "query": "table", "position": [4.0, fy + gap + 0.4], "fixed": True, **(table_extra or {})},
    ]


def test_constant():
    assert SEAT_ENTRY_GAP == 0.75
    assert SEAT_CHAIR_GAP == 1.0


@pytest.mark.parametrize("gap,reported", [(0.55, True), (0.65, True), (0.74, True), (0.75, False), (0.76, False),
                                          (1.2, False)])
def test_booth_entry_gap(tmp_path, gap, reported):
    st = make(tmp_path, booth_and_table(gap))
    got = seats(st, "seat_entry_gap")
    assert bool(got) == reported, st["usability"]
    if reported:
        assert got[0]["objects"] == ["booth"] and f"{gap:.2f}" in got[0]["detail"] and "table" in got[0]["detail"]


def test_flush_things_not_reported(tmp_path):
    # chair flush with a wall on its side / a table touching its side: neither is "in front"
    st = make(tmp_path, [
        facing_north({"id": "c1", "query": "chair", "position": [0.25, 3.0], "seat": {}}),
        facing_north({"id": "booth", "query": "booth", "position": [0.7, 5.0], "seat": {"spots": 2}}),
        facing_north({"id": "c2", "query": "chair", "position": [4.0, 3.0], "seat": {}}),
        {"id": "side", "query": "table", "position": [4.65, 3.6], "fixed": True}])
    assert seats(st) == [], st["usability"]


def test_thing_on_table_not_movable_blocker(tmp_path):
    def run(sub, on):
        lay = {"layout": {"on": "table"}} if on else {}
        return make(tmp_path / sub, booth_and_table(0.9) + [
            {"id": "high", "query": "high chair", "position": [4.0, 4.3], **lay}])

    assert seats(run("off", False), "seat_front_movable")  # control: the same thing on the floor is reported
    assert not seats(run("on", True), "seat_front_movable")


def test_chair_pulled_from_table(tmp_path):
    def run(gap):
        fy = 3.0 + 0.25
        return make(tmp_path / str(gap), [
            facing_north({"id": "chair", "query": "chair", "position": [4.0, 3.0], "seat": {}}),
            {"id": "table", "query": "table", "position": [4.0, fy + gap + 0.4], "fixed": True}])

    assert seats(run(0.5), "seat_entry_gap")
    assert not seats(run(0.8))


def test_wall_in_front_counts(tmp_path):
    st = make(tmp_path, [facing_north({"id": "chair", "query": "chair", "position": [4.0, 7.6], "seat": {}})])
    got = seats(st, "seat_entry_gap")
    assert got and "north" in got[0]["detail"]


def test_seat_facing_open_floor(tmp_path):
    st = make(tmp_path, [facing_north({"id": "chair", "query": "chair", "position": [4.0, 3.0], "seat": {}})])
    assert seats(st) == []


def test_movable_high_chair_in_front(tmp_path):
    st = make(tmp_path, [
        facing_north({"id": "booth", "query": "booth", "position": [4.0, 3.0], "seat": {"spots": 2}}),
        {"id": "high", "query": "high chair", "position": [4.0, 4.3]}])
    got = seats(st, "seat_front_movable")
    assert [i["objects"] for i in got] == [["booth", "high"]]
    assert not seats(st, "seat_entry_gap")  # 0.80 m free: enough to walk up


@pytest.mark.parametrize("fixed,reported", [(True, False), (False, True)])
def test_table_fixed_or_not(tmp_path, fixed, reported):
    st = make(tmp_path, booth_and_table(0.9, table_extra={"fixed": fixed}))
    assert bool(seats(st, "seat_front_movable")) == reported


def test_other_seat_is_fixed(tmp_path):
    st = make(tmp_path, [
        facing_north({"id": "booth", "query": "booth", "position": [4.0, 3.0], "seat": {"spots": 2}}),
        {"id": "chair", "query": "chair", "position": [4.0, 4.3], "seat": {}}])
    assert not seats(st, "seat_front_movable")


def test_no_actors_no_warnings(tmp_path):
    st = make(tmp_path, booth_and_table(0.3), actors=False)
    assert seats(st) == []


def test_array_of_seats(tmp_path):
    # three chairs in a row; the table (0.8 wide) stands in front of the middle one only
    st = make(tmp_path, [
        facing_north({"id": "row", "query": "chair", "position": [4.0, 3.0], "seat": {},
                      "array": {"count": 3, "spacing": 1.0}}),
        {"id": "table", "query": "table", "position": [4.0, 3.95], "fixed": True}])
    assert [i["objects"] for i in seats(st, "seat_entry_gap")] == [["row.r0c1"]]


def chair_and_table(gap, seat=True):
    chair = {"id": "chair", "query": "chair", "layout": {"in_front_of": "table", "gap": gap}}
    if seat:
        chair["seat"] = {"spots": 1}
    return [{"id": "table", "query": "table", "position": [4.0, 5.0], "fixed": True}, chair]


@pytest.mark.parametrize("gap,actors,seat,reported", [(0.75, True, True, False), (0.95, True, True, False),
                                                      (1.1, True, True, True), (0.75, False, True, True),
                                                      (0.75, True, False, True)])
def test_chair_far_with_seat(tmp_path, gap, actors, seat, reported):
    st = make(tmp_path, chair_and_table(gap, seat=seat), actors=actors)
    assert bool([i for i in st["usability"] if i["kind"] == "chair_far"]) == reported, st["usability"]


DOORWAY = {"id": "door", "kind": "door", "wall": "north", "offset": 3.5, "width": 1.0, "height": 2.0}


def doorway_scene(tmp_path, x):
    # chair front edge y=7.25+0.25 -> 0.5 m from the north wall (8.0); the doorway spans x 3..4 (offset = centre, from west)
    spec = {"name": "t", "actors": True, "room": {"width": 8.0, "depth": 8.0, "height": 2.6, "openings": [DOORWAY]},
            "objects": [facing_north({"id": "chair", "query": "chair", "position": [x, 7.25], "seat": {}})]}
    return service.create_scene(spec, tmp_path / "t")


def test_doorway_ahead_not_a_wall(tmp_path):
    st = doorway_scene(tmp_path, 3.5)
    assert not [i for i in seats(st, "seat_entry_gap") if "north" in i["detail"]], st["usability"]


def test_wall_piece_beside_doorway_still_counts(tmp_path):
    st = doorway_scene(tmp_path, 5.5)
    assert any("north" in i["detail"] for i in seats(st, "seat_entry_gap")), st["usability"]
