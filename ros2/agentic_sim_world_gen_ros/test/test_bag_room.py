"""bag_room / bag_world: a room of boxes, seen by a ray caster, is found again from the scans and the depth pictures."""

import itertools
import json
import math
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from agentic_sim_world_gen_ros import bag_room, bag_world
from agentic_sim_world_gen_ros.bag_room import Bag, Track
from agentic_sim_world_gen_ros.nav2_eval import EvalError
from agentic_sim_world_gen_ros.outputs import OutputsError
from test_people_eval import Client, bringups  # noqa: F401  (a fixture)

W, D, H = 5.0, 4.0, 2.5
# x0, x1, y0, y1, height: a sofa on the back wall, a cabinet on the left one, a table in the middle
THINGS = {"sofa": (1.5, 3.5, 3.1, 4.0, 0.8), "cabinet": (0.0, 0.4, 1.4, 2.2, 1.8), "table": (2.4, 3.2, 1.6, 2.1, 0.7)}
SCAN_Z, CAM_Z = 0.4, 0.5
ROUTE = [(1.0, 0.6, 0.0), (3.9, 0.7, 0.0), (4.3, 0.9, 1.6), (4.3, 2.6, 1.9), (3.6, 2.6, 3.1), (1.2, 2.6, 3.1), (1.0, 2.5, -1.6), (1.0, 0.8, -1.5)]
FX, SIZE = 60.0, (96, 72)


def cast(o: np.ndarray, d: np.ndarray) -> np.ndarray:
    """How far the rays o + t d go (t)."""
    with np.errstate(divide="ignore", invalid="ignore"):
        far = np.min([np.where(d[:, i] > 0, (s - o[i]) / d[:, i], np.where(d[:, i] < 0, -o[i] / d[:, i], np.inf)) for i, s in enumerate((W, D, H))], axis=0)
        for x0, x1, y0, y1, h in THINGS.values():
            a, b = (np.array([x0, y0, 0]) - o) / d, (np.array([x1, y1, h]) - o) / d
            near, end = np.nanmax(np.minimum(a, b), 1), np.nanmin(np.maximum(a, b), 1)
            far = np.where((near < end) & (near > 0), np.minimum(far, near), far)
    return far


def drive() -> np.ndarray:
    """(t, x, y, yaw) every 0.2 s; it stands 2 s at each corner."""
    rows, t = [], 0.0
    for a, b in itertools.pairwise(ROUTE):
        n = max(2, int(max(math.dist(a[:2], b[:2]) / 0.06, abs(b[2] - a[2]) / 0.15)))
        for i in range(n):
            rows.append((t, *(np.array(a) + (np.array(b) - a) * (i + 1) / n)))
            t += 0.2
        for _ in range(10):
            rows.append((t, *b))
            t += 0.2
    return np.array(rows)


def record(start: tuple[float, float, float] = (1.0, 0.6, 0.35), camera: bool = True, rays_n: int = 360, noise: float = 0.005) -> Bag:
    """The drive as a bag; the map's frame is `start` in the room."""
    rng = np.random.default_rng(1)
    inv = bag_world.inverse(start)
    base, scans, depth, pictures = Track("map"), [], [], []
    v, u = np.mgrid[0:SIZE[1], 0:SIZE[0]]
    rays = np.stack([(u.ravel() + 0.5 - SIZE[0] / 2) / FX, (v.ravel() + 0.5 - SIZE[1] / 2) / FX, np.ones(u.size)], 1)
    for t, x, y, a in drive():
        p = bag_world.join(inv, (x, y, a))
        base.t.append(t)
        base.xyz.append((p[0], p[1], 0.0))
        base.q.append((0.0, 0.0, math.sin(p[2] / 2), math.cos(p[2] / 2)))
        ang = np.arange(rays_n) * math.tau / rays_n
        d = np.stack([np.cos(ang + a), np.sin(ang + a), np.zeros(rays_n)], 1)
        r = cast(np.array([x, y, SCAN_Z]), d) + rng.normal(0, noise, rays_n)
        scans.append((t, "scan", 0.0, math.tau / rays_n, 0.05, 20.0, r.astype(np.float32)))
        if camera:
            fwd, right = np.array([math.cos(a), math.sin(a), 0]), np.array([math.sin(a), -math.cos(a), 0])
            m = np.stack([right, [0, 0, -1], fwd], 1)
            depth.append((t, "optical", cast(np.array([x, y, CAM_Z]), rays @ m.T).reshape(SIZE[1], SIZE[0])))
            o, d = np.array([x, y, CAM_Z]), rays @ m.T
            hit = o + d * cast(o, d)[:, None]
            x0, x1, y0, y1, h = THINGS["sofa"]
            red = (hit > np.array([x0, y0, 0.0]) - 0.01).all(1) & (hit < np.array([x1, y1, h]) + 0.01).all(1)
            pictures.append((t, (red[:, None] * np.array([255, 0, 0])).astype(np.uint8).reshape(SIZE[1], SIZE[0], 3)))
    tf = {"base_link": base, "scan": Track("base_link", [0.0], [(0, 0, SCAN_Z)], [(0, 0, 0, 1)]),
          "optical": Track("base_link", [0.0], [(0, 0, CAM_Z)], [(-0.5, 0.5, -0.5, 0.5)])}
    return Bag(tf, {"scan", "optical"}, scans, pictures, depth, (FX, FX, SIZE[0] / 2, SIZE[1] / 2) if camera else None)


@pytest.fixture(scope="module")
def bag() -> Bag:
    return record()


@pytest.fixture(scope="module")
def room(bag: Bag) -> bag_room.Room:
    return bag_room.rebuild(bag)


def test_the_room_and_its_furniture_are_found(room: bag_room.Room) -> None:
    assert (room.width, room.depth, room.height) == (pytest.approx(W, abs=0.03), pytest.approx(D, abs=0.03), pytest.approx(H, abs=0.03))
    x, y, a = room.path[0, 1:4]
    first = drive()[0, 1:4]
    assert (x, y, a) == (pytest.approx(first[0], abs=0.03), pytest.approx(first[1], abs=0.03), pytest.approx(first[2], abs=0.01))
    assert len(room.boxes) == len(THINGS)
    for x0, x1, y0, y1, h in THINGS.values():
        b = min(room.boxes, key=lambda k: math.dist((k.x, k.y), ((x0 + x1) / 2, (y0 + y1) / 2)))
        assert math.dist((b.x, b.y), ((x0 + x1) / 2, (y0 + y1) / 2)) < 0.05
        assert (b.long, b.short) == (pytest.approx(max(x1 - x0, y1 - y0), abs=0.08), pytest.approx(min(x1 - x0, y1 - y0), abs=0.08))
        assert b.height == pytest.approx(h, abs=0.05)
    sofa, cabinet, table = room.boxes[0], *sorted(room.boxes[1:], key=lambda k: k.x)
    assert (sofa.facing_deg, sofa.guess, cabinet.facing_deg, cabinet.guess, table.guess) == (-90, False, 0, False, True)


def drifting(bag: Bag, every: int) -> Bag:
    """The same drive with odometry that turns 3 deg/m too far, and a map->odom that is right only at every `every`-th scan."""
    odom, fix = Track("odom"), Track("map")
    k, way = bag.tf["base_link"], 0.0
    for i, (t, p, q) in enumerate(zip(k.t, k.xyz, k.q)):
        way += math.dist(p, k.xyz[max(i - 1, 0)])
        off = (0.02 * way, -0.01 * way, math.radians(3) * way)
        o = bag_world.join(off, (p[0], p[1], 2 * math.atan2(q[2], q[3])))
        odom.t.append(t)
        odom.xyz.append((o[0], o[1], 0.0))
        odom.q.append((0.0, 0.0, math.sin(o[2] / 2), math.cos(o[2] / 2)))
        if every and i % every == 0:
            seen = bag_world.inverse(off)
        if every:
            fix.t.append(t)
            fix.xyz.append((seen[0], seen[1], 0.0))
            fix.q.append((0.0, 0.0, math.sin(seen[2] / 2), math.cos(seen[2] / 2)))
    tf = {**bag.tf, "base_link": odom, **({"odom": fix} if every else {})}
    return Bag(tf, bag.static, list(bag.scans), bag.pictures, bag.depth, bag.k)


@pytest.mark.parametrize("every", [60, 0])
def test_align_takes_the_drift_out(bag: Bag, every: int) -> None:
    """every = 0: a bag without SLAM."""
    bad = drifting(bag, every)
    good = bag_room.align(bad)
    want = bag_room.path(bag)
    assert np.hypot(*(bag_room.path(bad) - want)[:, 1:3].T).max() > 0.05
    assert np.hypot(*(bag_room.path(good) - want)[:, 1:3].T).max() < 0.03
    room = bag_room.rebuild(good)
    assert (room.width, room.depth) == (pytest.approx(W, abs=0.04), pytest.approx(D, abs=0.04)) and len(room.boxes) == len(THINGS)


@pytest.mark.parametrize(("rays_n", "noise", "missing"), [(1440, 0.02, 0.0), (1600, 0.03, 0.0), (1440, 0.01, 0.7)])
def test_a_fine_scanner_with_noise(rays_n: int, noise: float, missing: float, capsys: pytest.CaptureFixture[str]) -> None:
    b, rng = record(camera=False, rays_n=rays_n, noise=noise), np.random.default_rng(3)
    b.scans[:] = [(*s[:6], np.where(rng.random(rays_n) < missing, np.inf, s[6])) for s in b.scans]
    good = bag_room.align(drifting(b, 60))
    assert "fit" not in capsys.readouterr().err
    r = bag_room.rebuild(good)
    assert (r.width, r.depth) == (pytest.approx(W, abs=0.08), pytest.approx(D, abs=0.08))


def test_a_scanner_upside_down(bag: Bag) -> None:
    down = {**bag.tf, "scan": Track("base_link", [0.0], [(0, 0, SCAN_Z)], [(1, 0, 0, 0)])}
    scans = [(t, f, 0.0, s, lo, hi, np.roll(r[::-1], 1)) for t, f, _, s, lo, hi, r in bag.scans]  # it counts the other way round
    room = bag_room.rebuild(bag_room.align(Bag(down, bag.static, scans, bag.pictures, bag.depth, bag.k)))
    assert (room.width, room.depth) == (pytest.approx(W, abs=0.04), pytest.approx(D, abs=0.04)) and len(room.boxes) == len(THINGS)


def test_a_first_scan_with_nearly_no_hits(bag: Bag) -> None:
    bad = drifting(bag, 60)
    bad.scans[0] = (*bad.scans[0][:6], np.where(np.arange(360) < 15, bad.scans[0][6], np.inf))
    off = (bag_room.path(bag_room.align(bad)) - bag_room.path(bag))[:, 1:3]
    assert np.hypot(*(off - off[0]).T).max() < 0.05


def test_odometry_that_jumped_and_slam_noticed(bag: Bag) -> None:
    bad = drifting(bag, 1)
    odom, fix = bad.tf["base_link"], bad.tf["odom"]
    for i in range(len(odom.t) // 2, len(odom.t)):
        odom.xyz[i] = (odom.xyz[i][0] + 1.0, *odom.xyz[i][1:])
        a = 2 * math.atan2(fix.q[i][2], fix.q[i][3])
        fix.xyz[i] = (fix.xyz[i][0] - math.cos(a), fix.xyz[i][1] - math.sin(a), 0.0)
    p, want = bag_room.path(bag_room.align(bad)), bag_room.path(bag)
    assert len(p) >= len(want) - 1  # the scan of the jump itself may be left out
    assert np.hypot(*(p - want[np.searchsorted(want[:, 0], p[:, 0])])[:, 1:3].T).max() < 0.05


def jumped(bag: Bag, by: float, share: float, slam_after_s: float | None) -> Bag:
    """The odometry jumps by `by` m after `share` of the drive; SLAM corrects it some seconds later, or never."""
    bad = drifting(bag, 1)
    odom, fix = bad.tf["base_link"], bad.tf["odom"]
    first = int(len(odom.t) * share)
    for i in range(first, len(odom.t)):
        odom.xyz[i] = (odom.xyz[i][0] + by, *odom.xyz[i][1:])
        if slam_after_s is not None and odom.t[i] >= odom.t[first] + slam_after_s:
            a = 2 * math.atan2(fix.q[i][2], fix.q[i][3])
            fix.xyz[i] = (fix.xyz[i][0] - by * math.cos(a), fix.xyz[i][1] - by * math.sin(a), 0.0)
    return bad


@pytest.mark.parametrize(("by", "share", "slam_after_s"), [(1.5, 0.85, None), (0.7, 0.85, None), (0.7, 0.5, 1.0), (1.5, 0.5, 1.0)])
def test_scans_from_an_unknown_place_make_no_walls(bag: Bag, capsys: pytest.CaptureFixture[str], by: float, share: float,
                                                   slam_after_s: float | None) -> None:
    good = bag_room.align(jumped(bag, by, share, slam_after_s))
    r = bag_room.rebuild(good)
    assert len(good.scans) < len(bag.scans) and "left out" in capsys.readouterr().err
    assert r.width == pytest.approx(5.0, abs=0.03) and r.depth == pytest.approx(4.0, abs=0.03) and len(r.boxes) == 3


def test_tf_without_the_odometry(bag: Bag) -> None:
    bad = Bag({k: v for k, v in bag.tf.items() if k not in ("base_link", "odom")}, bag.static, bag.scans)
    with pytest.raises(OutputsError, match="never moves in tf"):
        bag_room.align(bad)


def test_a_fixed_joint_on_tf_is_not_the_map(bag: Bag) -> None:
    n = len(bag.tf["base_link"].t)
    foot = bag_room.Track("base_link", list(bag.tf["base_link"].t), [(0.0, 0.0, -0.1)] * n, [(0.0, 0.0, 0.0, 1.0)] * n)
    tf = {**{k: v for k, v in bag.tf.items() if k != "odom"}, "base_footprint": foot}
    odd = Bag(tf, bag.static, bag.scans, base="base_footprint")
    p = bag_room.path(bag_room.align(odd))
    assert np.ptp(p[:, 1]) > 1.0


def test_the_depth_that_fits_the_color_picture() -> None:
    image, info = "sensor_msgs/msg/Image", "sensor_msgs/msg/CameraInfo"
    c = "/camera/camera"
    types = {f"{c}/depth/image_rect_raw": image, f"{c}/depth/camera_info": info, f"{c}/color/image_raw": image,
             f"{c}/color/camera_info": info, f"{c}/aligned_depth_to_color/image_raw": image,
             f"{c}/aligned_depth_to_color/camera_info": info}
    assert bag_room.camera_topics(types) == (
        [f"{c}/aligned_depth_to_color/image_raw"], [f"{c}/color/image_raw"], [f"{c}/aligned_depth_to_color/camera_info"])
    assert bag_room.camera_topics({k: v for k, v in types.items() if "aligned" not in k}) == (
        [f"{c}/depth/image_rect_raw"], [f"{c}/color/image_raw"], [f"{c}/depth/camera_info"])


def test_scans_that_do_not_fit_leave_tf_as_it_is(bag: Bag, capsys: pytest.CaptureFixture[str]) -> None:
    rng = np.random.default_rng(0)
    odd = Bag(bag.tf, bag.static, [(*s[:6], np.roll(s[6], rng.integers(360)) * rng.uniform(0.3, 3)) for s in bag.scans])
    assert bag_room.align(odd) is odd and "do not fit" in capsys.readouterr().err


@pytest.mark.parametrize("frame", ["scan", "optical"])
def test_a_sensor_tf_does_not_know(bag: Bag, frame: str) -> None:
    bad = Bag({k: v for k, v in bag.tf.items() if k != frame}, bag.static, bag.scans, bag.pictures, bag.depth, bag.k)
    with pytest.raises(OutputsError, match=f"{frame}.*tf_static"):
        bag_room.align(bad)


def test_no_pose_outside_the_time_of_tf(bag: Bag) -> None:
    t = bag.tf["base_link"].t
    assert bag_room.pose(bag, "scan", t[0] - 1) is None and bag_room.pose(bag, "scan", t[-1] + 1) is None
    assert bag_room.pose(bag, "scan", t[3]) is not None


def test_a_corridor_has_no_place_along_it() -> None:
    p = np.concatenate([np.stack([np.linspace(-3, 3, 200), np.full(200, y)], 1) for y in (-1.0, 1.0)])
    n = np.tile([0.0, 1.0], (400, 1))
    assert bag_room._fit(p, n, np.zeros(3), p, n) is None


def test_the_stops_of_the_route(room: bag_room.Room) -> None:
    assert len(room.stops) == len(ROUTE) - 1
    for got, want in zip(room.stops, ROUTE[1:]):
        assert math.dist(got[:2], want[:2]) < 0.04 and abs(got[2] - want[2]) < 0.02


def test_without_a_camera_there_are_no_heights() -> None:
    room = bag_room.rebuild(record(camera=False))
    assert room.height is None and len(room.boxes) == 3 and all(b.height == 0 for b in room.boxes)
    spec = bag_world.spec_of(room, "r")
    assert "height" not in spec["room"] and all("min_size" not in o for o in spec["objects"])


def test_the_pictures_show_the_box(bag: Bag, room: bag_room.Room) -> None:
    cut = bag_room.views(bag, room, room.boxes[0])
    assert cut and all(min(c.shape[:2]) > 20 for c in cut)
    assert all((c[..., 0] == 255).mean() > 0.4 for c in cut)  # the sofa is red
    assert all((c[..., 0] == 255).mean() < 0.2 for c in bag_room.views(bag, room, min(room.boxes, key=lambda b: b.x)))


def test_a_turned_box_stays_turned() -> None:
    rng = np.random.default_rng(0)
    p = rng.uniform(-1, 1, (3000, 2)) * (0.6, 0.3) @ bag_room.turn(math.radians(30)).T + (2, 2)
    x, y, a, b, deg = bag_room._rectangle(p)
    assert (x, y) == (pytest.approx(2, abs=0.02), pytest.approx(2, abs=0.02))
    assert deg == pytest.approx(30, abs=1.5)
    assert (a, b) == (pytest.approx(1.2, abs=0.05), pytest.approx(0.6, abs=0.05))


def test_half_a_room_is_an_error(bag: Bag) -> None:
    few = Bag(bag.tf, bag.static, [(t, f, 0.0, s, lo, hi, r[:25]) for t, f, _, s, lo, hi, r in bag.scans[:3]])
    with pytest.raises(OutputsError, match="opposite walls"):
        bag_room.rebuild(few)


# --- bag_world ------------------------------------------------------------------------------------------


def scene(d: Path, things: dict[str, tuple[float, ...]], start: tuple[float, float, float], size: tuple[float, float] = (W, D)) -> Path:
    (d / "ros").mkdir(parents=True)
    (d / "ros" / "robot.json").write_text(json.dumps({"format_version": 1, "model": "nova_carter", "pose": {
        "x": start[0], "y": start[1], "yaw_deg": math.degrees(start[2])}}))
    objects = [{"id": k, "query": k, "position": [(a + b) / 2, (c + e) / 2]} for k, (a, b, c, e, _) in things.items()]
    placements = [{"object_id": k, "selected": 0, "candidates": [{"name": k, "bbox_min": [0, 0, 0], "bbox_max": [
        (b - a) * 100, h * 100, (e - c) * 100], "meters_per_unit": 0.01, "up_axis": "Y"}]} for k, (a, b, c, e, h) in things.items()]
    objects.append({"id": "lamp", "query": "lamp", "position": [1, 1], "z": 2.0})
    (d / "scene.resolved.json").write_text(json.dumps({"format_version": 1, "placements": placements, "spec": {
        "name": d.name, "room": {"width": size[0], "depth": size[1]}, "objects": objects}}))
    return d



@pytest.fixture
def folder(tmp_path: Path, bag: Bag, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(bag_room, "load", lambda *a, **k: bag)
    bag_world.read("b", tmp_path / "read")
    return tmp_path / "read"


def test_read_writes_a_spec(folder: Path) -> None:
    spec = json.loads((folder / "spec.json").read_text())
    room = json.loads((folder / "room.json").read_text())
    assert spec["room"] == {"width": pytest.approx(W, abs=0.03), "depth": pytest.approx(D, abs=0.03), "height": pytest.approx(H, abs=0.03)}
    sofa = spec["objects"][0]
    assert sofa["id"] == "thing1" and sofa["position"] == pytest.approx([2.5, 3.55], abs=0.05) and sofa["facing_deg"] == -90
    assert all(lo < v < hi for lo, v, hi in zip(sofa["min_size"], (2.0, 0.9, 0.8), sofa["max_size"]))
    assert len(room["stops"]) == len(ROUTE) - 1 and (folder / "room.png").is_file()
    assert all((folder / f).is_file() for t in room["things"] for f in t["pictures"]) and room["things"][0]["pictures"]
    (folder / "spec.json").unlink()
    with pytest.raises(OutputsError, match="room.json exists already"):
        bag_world.read("b", folder)


def test_the_same_room_compares_as_the_same(folder: Path, tmp_path: Path) -> None:
    a = scene(tmp_path / "a", THINGS, tuple(drive()[0, 1:4]))
    r = bag_world.compare(folder, "b2", a, a)
    assert r["route"]["apart"]["max_m"] < 0.05 and r["scan"]["original_seen_again"] > 0.99
    o = r["original"]
    assert all(abs(v) < 0.04 for v in o["walls_off_m"].values()) and list(o["walls_off_m"]) == ["x0", "x1", "y0", "y1"]
    assert o["not_compared"] == ["lamp"] and not o["rebuilt"]["missing"] and not o["measured"]["missing"] and not o["measured"]["extra"]
    assert all(f["center_off_m"] < 0.05 and abs(f["height_diff_m"]) < 0.05 for f in o["measured"]["furniture"] + o["rebuilt"]["furniture"])
    assert (folder / "compare.json").is_file() and (folder / "compare.png").is_file()


def test_the_second_route_starts_where_its_scene_says(folder: Path, tmp_path: Path) -> None:
    x, y, yaw = drive()[0, 1:4]
    a = scene(tmp_path / "a", THINGS, (x + 0.3, y, yaw))
    assert bag_world.compare(folder, "b2", a)["route"]["apart"]["max_m"] == pytest.approx(0.3, abs=0.05)


def test_a_moved_and_a_forgotten_piece_are_told(folder: Path, tmp_path: Path) -> None:
    first = tuple(drive()[0, 1:4])
    a = scene(tmp_path / "a", THINGS, first)
    x0, x1, y0, y1, h = THINGS["table"]
    b = scene(tmp_path / "b", {"thing1": THINGS["sofa"], "thing3": (x0 + 0.2, x1 + 0.2, y0, y1, h + 0.1)}, first)
    r = bag_world.compare(folder, "b2", b, a)["original"]["rebuilt"]
    assert r["missing"] == ["cabinet"] and r["extra"] == []
    table = next(f for f in r["furniture"] if f["original"] == "table")
    assert (table["found"], table["center_off_m"], table["height_diff_m"]) == ("thing3", pytest.approx(0.2, abs=0.03), 0.1)


def test_wall_errors_of_a_room_read_turned_by_90_deg() -> None:
    to = (D, 0.0, math.pi / 2)  # the x axis of the original is the y axis of the room found
    assert bag_world.wall_errors({"width": W, "depth": D}, to, D + 0.1, W - 0.2) == {"x0": 0, "x1": 0.1, "y0": 0, "y1": -0.2}


def test_poses_there_and_back() -> None:
    p = (1.0, 2.0, 0.7)
    assert bag_world.join(p, bag_world.inverse(p)) == pytest.approx((0, 0, 0))
    assert bag_world.join(p, bag_world.join(bag_world.inverse(p), (3.0, -1.0, 2.0))) == pytest.approx((3.0, -1.0, 2.0))


def test_goals_on_the_command_line(capsys: pytest.CaptureFixture[str]) -> None:
    assert bag_world._goals("1,2,90 3,4,-180") == [(1, 2, pytest.approx(math.pi / 2)), (3, 4, pytest.approx(-math.pi))]
    assert bag_world.main(["record", "s", "--isaac-python", "p", "-o", "b", "--goals", "1,2"]) == 1
    assert "x,y,yaw_deg" in capsys.readouterr().err


def test_a_route_that_is_none(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    for text in ("{", "{}"):
        (tmp_path / "room.json").write_text(text)
        assert bag_world.main(["record", "s", "--isaac-python", "p", "-o", str(tmp_path / "b"), "--route", str(tmp_path)]) == 1
        assert "not one of bag_world read" in capsys.readouterr().err


class Slam(Client):
    """Drives in slam_toolbox's map, whose origin is the robot's start."""

    def __init__(self, bad: tuple[float, float] | None = None) -> None:
        super().__init__(0, {bad: {"go": {"status": "aborted", "error_code": 1, "error_msg": ""}}} if bad else None)
        self.goals: list[dict[str, float]] = []

    def go(self, goal: dict[str, float], limit_s: float, on_feedback: object = None) -> dict:
        self.goals.append(goal)
        return super().go(goal, limit_s, lambda *a: None)


class Recorder:
    ok = True

    def __init__(self, scene_dir: Path, topics: list[str], path: Path) -> None:
        self.path, self.topics = path, topics

    def start(self) -> "Recorder":
        self.path.mkdir(parents=True)
        return self

    def stop(self) -> dict:
        return {"path": str(self.path), "ok": self.ok, "problem": "not closed"}


def drive_to(log: list, tmp_path: Path, client: Slam, recorder: type = Recorder) -> dict:
    now = [0.0]
    return bag_world.record("s1", "/v/bin/python", [(1.0, 2.0, math.pi / 2)], tmp_path / "new" / "bag", {"scan_drop": "0.5"},
                            make_client=lambda s: client, make_recorder=recorder, clock=lambda: now[0],
                            sleep=lambda s: now.__setitem__(0, now[0] + s))


def test_record_drives_in_the_map_of_slam(bringups: list, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    monkeypatch.setattr(bag_world, "start_of", lambda s: (1.0, 0.5, math.pi / 2))
    c = Slam()
    r = drive_to(bringups, tmp_path, c)
    assert bringups == [{"slam": "true", "scan_drop": "0.5"} | {k: v for k, v in bringups[0].items() if k not in ("slam", "scan_drop")}, "stop"]
    assert c.goals == [{"x": pytest.approx(1.5), "y": pytest.approx(0), "yaw_deg": pytest.approx(0)}]
    assert r["bag"] == str(tmp_path / "new" / "bag") and (tmp_path / "new" / "bag").is_dir() and r["goals"][0]["status"] == "succeeded"
    with pytest.raises(EvalError, match="exists already"):
        drive_to(bringups, tmp_path, c)


def test_a_bag_that_was_not_closed(bringups: list, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    monkeypatch.setattr(bag_world, "start_of", lambda s: (0.0, 0.0, 0.0))
    monkeypatch.setattr(Recorder, "ok", False)
    with pytest.raises(EvalError, match="not closed"):
        drive_to(bringups, tmp_path, Slam())
    assert bringups[-1] == "stop"


def test_load_reads_what_rosbag2_wrote(tmp_path: Path, bag: Bag) -> None:
    pytest.importorskip("rosbag2_py")
    import rosbag2_py
    from geometry_msgs.msg import TransformStamped
    from rclpy.serialization import serialize_message
    from sensor_msgs.msg import CameraInfo, Image, LaserScan
    from tf2_msgs.msg import TFMessage

    w = rosbag2_py.SequentialWriter()
    w.open(rosbag2_py.StorageOptions(uri=str(tmp_path / "b"), storage_id="mcap"), rosbag2_py.ConverterOptions("cdr", "cdr"))
    for i, (name, cls) in enumerate({"/tf": TFMessage, "/tf_static": TFMessage, "/scan": LaserScan, "/camera/image_raw": Image,
                                     "/camera/depth/image_raw": Image, "/camera/depth/camera_info": CameraInfo}.items()):
        kind = f"{cls.__module__.split('.')[0]}/msg/{cls.__name__}"
        w.create_topic(rosbag2_py.TopicMetadata(id=i, name=name, type=kind, serialization_format="cdr"))

    def put(topic: str, m: object, t: float) -> None:
        w.write(topic, serialize_message(m), int(t * 1e9))

    def stamp(h: object, t: float, frame: str) -> None:
        h.stamp.sec, h.stamp.nanosec, h.frame_id = int(t), round(t % 1 * 1e9), frame

    def link(child: str, i: int) -> TFMessage:
        k, x = bag.tf[child], TransformStamped()
        stamp(x.header, k.t[i], k.parent)
        x.child_frame_id = child
        v, r = x.transform.translation, x.transform.rotation
        (v.x, v.y, v.z), (r.x, r.y, r.z, r.w) = map(float, k.xyz[i]), map(float, k.q[i])
        return TFMessage(transforms=[x])

    for child in sorted(bag.static):
        put("/tf_static", link(child, 0), 0)
    info = CameraInfo()
    info.k = [FX, 0.0, SIZE[0] / 2, 0.0, FX, SIZE[1] / 2, 0.0, 0.0, 1.0]
    put("/camera/depth/camera_info", info, 0)
    n = 30
    for i in range(n):
        t, frame, a0, da, lo, hi, r = bag.scans[i]
        put("/tf", link("base_link", i), t)
        s = LaserScan(angle_min=a0, angle_increment=da, range_min=lo, range_max=hi, ranges=r.tolist())
        stamp(s.header, t, frame)
        put("/scan", s, t)
        d = bag.depth[i][2].astype("<f4")
        m = Image(height=SIZE[1], width=SIZE[0], encoding="32FC1", step=4 * SIZE[0], data=d.tobytes())
        stamp(m.header, t, "optical")
        put("/camera/depth/image_raw", m, t)
        m = Image(height=SIZE[1], width=SIZE[0], encoding="rgb8", step=3 * SIZE[0], data=bytes(3 * SIZE[0] * SIZE[1]))
        stamp(m.header, t, "optical")
        put("/camera/image_raw", m, t)
    w.close()
    got = bag_room.load(tmp_path / "b")
    assert (len(got.scans), len(got.pictures), len(got.depth), got.k, got.base) == (n, n // 5, n, bag.k, "base_link")
    assert got.static == bag.static and np.allclose(got.scans[5][-1], bag.scans[5][-1])
    assert np.allclose(got.depth[7][2], bag.depth[7][2][::4, ::4], atol=1e-3)
    assert np.allclose(bag_room.path(got), bag_room.path(bag)[:n], atol=1e-5)
    assert not bag_room.load(tmp_path / "b", pictures=False).depth
    with pytest.raises(OutputsError, match="not a closed"):
        bag_room.load(tmp_path)


def test_pictures_of_other_encodings() -> None:
    def im(encoding: str, a: np.ndarray, pad: int = 0) -> object:
        raw = np.pad(a.view(np.uint8).reshape(a.shape[0], -1), ((0, 0), (0, pad)))
        return SimpleNamespace(encoding=encoding, height=a.shape[0], width=a.shape[1], step=raw.shape[1], is_bigendian=0, data=raw.tobytes())

    mm = bag_room.picture(im("16UC1", np.array([[1500, 0]], "<u2"), pad=2))
    assert mm[0, 0] == pytest.approx(1.5) and np.isinf(mm[0, 1])
    assert bag_room.picture(im("bgra8", np.array([[[1, 2, 3, 4]]], np.uint8))).tolist() == [[[3, 2, 1]]]
    with pytest.raises(OutputsError, match="yuv422"):
        bag_room.picture(SimpleNamespace(encoding="yuv422"))
