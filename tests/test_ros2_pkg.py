"""ros2_package: <scene>/ros2_pkg/<name>/ from nav/ and ros/robot.json; offline, no Isaac Sim."""

import ast
import importlib.util
import json
import re
import types
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
import yaml

from agentic_sim_world_gen import cli, ros2_pkg, service

EXPECTED = {"package.xml", "CMakeLists.txt", "launch/bringup.launch.py", "launch/loopback_pose.py", "maps/map.pgm",
            "maps/map.yaml", "params/nav2_params.yaml", "params/fastdds.xml", "rviz/world.rviz", "isaac/ros_run.py",
            "agentic_sim_world_gen.json"}
ROBOT = {"format_version": 1, "model": "turtlebot3_burger", "prim": "/World/Robot",
         "pose": {"x": 1.5, "y": -2.0, "z": 0.01, "yaw_deg": 90.0}, "place": "entrance",
         "topics": {"clock": "/clock", "tf": "/tf", "scan": "/scan", "odom": "/odom", "cmd_vel": "/cmd_vel"},
         "frames": {"odom": "odom", "base_link": "base_link", "base_scan": "base_scan"}, "radius": 0.105}


def make(root: Path, name: str = "Cafe", robot: dict | None = None) -> Path:
    d = root / name
    (d / "nav").mkdir(parents=True)
    (d / "ros").mkdir()
    (d / "scene.usda").write_text("#usda 1.0\n")
    (d / "nav" / "map.pgm").write_bytes(b"P5\n2 2\n255\n\x00\xff\xff\x00")
    (d / "nav" / "map.yaml").write_text("image: map.pgm\nresolution: 0.05\norigin: [0, 0, 0]\n")
    (d / "nav" / "nav.json").write_text(json.dumps({"made_from": "", "robot": {"radius": 0.2}}))
    (d / "ros" / "robot.json").write_text(json.dumps(robot or ROBOT))
    return d


@pytest.fixture
def scene(tmp_path):
    return make(tmp_path)


def test_writes_every_file(scene):
    r = service.ros2_package(scene)
    assert r["ok"], r
    assert r["name"] == "cafe"
    assert set(r["files"]) == EXPECTED
    pkg = scene / "ros2_pkg" / "cafe"
    assert {str(p.relative_to(pkg)) for p in pkg.rglob("*") if p.is_file()} == EXPECTED
    assert (pkg / "maps" / "map.pgm").read_bytes() == (scene / "nav" / "map.pgm").read_bytes()
    assert json.loads((pkg / "agentic_sim_world_gen.json").read_text())["name"] == "cafe"


@pytest.mark.parametrize("raw,want", [("Cafe", "cafe"), ("My Cafe  2", "my_cafe_2"), ("3rd floor", "world_3rd_floor"),
                                      ("a--b__c", "a_b_c"), ("日本語", "world"), ("", "world")])
def test_normalize_name(raw, want):
    assert ros2_pkg.normalize_name(raw) == want


def test_name_option_and_folder_name(tmp_path):
    d = make(tmp_path, "Big Room")
    assert service.ros2_package(d)["name"] == "big_room"
    assert service.ros2_package(d, "My-Pkg")["name"] == "my_pkg"
    assert (d / "ros2_pkg" / "my_pkg").is_dir()


def test_no_at_sign_left(scene):
    service.ros2_package(scene)
    for f in (scene / "ros2_pkg" / "cafe").rglob("*"):
        if f.is_file() and f.suffix != ".pgm":
            assert not re.search(r"@[A-Z][A-Z0-9_]*@", f.read_text()), f


def test_nav2_params_match_robot(scene):
    service.ros2_package(scene)
    p = yaml.safe_load((scene / "ros2_pkg" / "cafe" / "params" / "nav2_params.yaml").read_text())
    assert p["bt_navigator"]["ros__parameters"]["default_server_timeout"] == 200  # 20 ms aborts goals on a busy CPU
    assert p["amcl"]["ros__parameters"]["initial_pose"] == {"x": 1.5, "y": -2.0, "z": 0.0, "yaw": pytest.approx(1.5708, abs=1e-4)}
    for c in ("local_costmap", "global_costmap"):
        assert p[c][c]["ros__parameters"]["robot_radius"] == 0.105
    amcl = p["amcl"]["ros__parameters"]
    assert (amcl["base_frame_id"], amcl["odom_frame_id"], amcl["global_frame_id"], amcl["scan_topic"]) == \
        ("base_link", "odom", "map", "/scan")
    assert p["bt_navigator"]["ros__parameters"]["robot_base_frame"] == "base_link"
    assert p["local_costmap"]["local_costmap"]["ros__parameters"]["global_frame"] == "odom"


def test_frames_follow_robot_json(tmp_path):
    robot = {**ROBOT, "frames": {"odom": "my_odom", "base_link": "my_base", "base_scan": "my_scan"},
             "topics": {**ROBOT["topics"], "scan": "/lidar"}}
    d = make(tmp_path, robot=robot)
    service.ros2_package(d)
    text = (d / "ros2_pkg" / "cafe" / "params" / "nav2_params.yaml").read_text()
    p = yaml.safe_load(text)
    assert p["amcl"]["ros__parameters"]["base_frame_id"] == "my_base"
    assert p["amcl"]["ros__parameters"]["scan_topic"] == "/lidar"
    assert "base_footprint" not in "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("#"))


def test_launch_py(scene):
    service.ros2_package(scene)
    src = (scene / "ros2_pkg" / "cafe" / "launch" / "bringup.launch.py").read_text()
    tree = ast.parse(src)
    declared = {n.args[0].value for n in ast.walk(tree)
                if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "DeclareLaunchArgument"}
    assert declared == {"sim", "nav2", "rviz", "isaac_python", "scene_dir", "seconds", "loopback"}
    assert str(scene) in src



def test_urdf_robot_reached_through_scene_dir(scene):
    """A URDF robot keeps its assets in <scene>/ros/urdf/, next to ros/robot.usda: sim:=true opens that usda
    from scene_dir, so nothing of ros/urdf/ is copied into (or needed by) the package."""
    (scene / "ros" / "urdf").mkdir(parents=True)
    (scene / "ros" / "urdf" / "robot.usda").write_text("#usda 1.0\n")
    service.ros2_package(scene)
    pkg = scene / "ros2_pkg" / "cafe"
    assert not any("urdf" in str(p.relative_to(pkg)) for p in pkg.rglob("*"))
    assert 'scene / "ros" / "robot.usda"' in (pkg / "launch" / "bringup.launch.py").read_text()


def _load_launch(path: Path, monkeypatch, share: Path):
    """The generated launch file with stand-in launch / launch_ros modules: each action records its arguments."""
    import sys

    class Act:
        def __init__(self, *a, **kw):
            self.a, self.kw = a, kw

    class Conf(Act):
        def perform(self, context):
            return context.get(self.a[0], "false") if self.a[0] == "loopback" else context[self.a[0]]

    names = {"launch": ["LaunchDescription"],
             "launch.actions": ["DeclareLaunchArgument", "ExecuteProcess", "IncludeLaunchDescription", "LogInfo",
                                "OpaqueFunction", "RegisterEventHandler", "SetEnvironmentVariable", "Shutdown"],
             "launch.conditions": ["IfCondition"], "launch.event_handlers": ["OnProcessExit"],
             "launch.launch_description_sources": ["PythonLaunchDescriptionSource"],
             "launch.substitutions": ["PathJoinSubstitution"], "launch_ros.actions": ["Node"],
             "launch_ros.substitutions": ["FindPackageShare"], "nav2_common.launch": ["RewrittenYaml"]}
    monkeypatch.setitem(sys.modules, "nav2_common", types.ModuleType("nav2_common"))
    for mod, cls in names.items():
        m = types.ModuleType(mod)
        for c in cls:
            setattr(m, c, type(c, (Act,), {}))
        monkeypatch.setitem(sys.modules, mod, m)
    sys.modules["launch.substitutions"].LaunchConfiguration = Conf
    sys.modules["nav2_common.launch"].RewrittenYaml.perform = lambda self, context: ("rewritten", self.kw)
    ament = types.ModuleType("ament_index_python.packages")
    ament.get_package_share_directory = lambda name: str(share)
    monkeypatch.setitem(sys.modules, "ament_index_python", types.ModuleType("ament_index_python"))
    monkeypatch.setitem(sys.modules, "ament_index_python.packages", ament)
    spec = importlib.util.spec_from_file_location("bringup_module", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return vars(mod)


def test_launch_shuts_down_without_isaac_python_or_when_isaac_exits(scene, monkeypatch, tmp_path):
    """sim:=true: no isaac_python ends the launch with the reason; Isaac Sim's exit ends the launch."""
    service.ros2_package(scene)
    pkg = scene / "ros2_pkg" / "cafe"
    (scene / "ros" / "robot.usda").write_text("#usda 1.0\n")
    ns = _load_launch(pkg / "launch" / "bringup.launch.py", monkeypatch, pkg)
    ctx = {"sim": "true", "isaac_python": "", "scene_dir": str(scene), "seconds": "30"}
    log, stop = ns["_sim"](ctx)
    assert type(stop).__name__ == "Shutdown" and "isaac_python" in stop.kw["reason"]
    assert type(log).__name__ == "LogInfo" and log.kw["msg"] == stop.kw["reason"]
    isaac, handler = ns["_sim"]({**ctx, "isaac_python": str(tmp_path / "bin" / "python")})
    assert type(isaac).__name__ == "ExecuteProcess" and isaac.kw["cmd"][0] == str(tmp_path / "bin" / "python")
    assert type(handler).__name__ == "RegisterEventHandler"
    on_exit = handler.a[0]
    assert type(on_exit).__name__ == "OnProcessExit" and on_exit.kw["target_action"] is isaac
    assert [type(a).__name__ for a in on_exit.kw["on_exit"]] == ["Shutdown"]
    assert ns["_sim"]({**ctx, "sim": "false"}) == []  # sim:=false: nothing waits for Isaac Sim
    decl = {a.a[0]: a.kw for a in ns["generate_launch_description"]().a[0] if type(a).__name__ == "DeclareLaunchArgument"}
    assert decl["isaac_python"]["default_value"] == ""


def test_launch_localization(scene, monkeypatch):
    """Without loopback: Nav2 with AMCL on the map, or a static map -> odom at the start pose, in simulation time."""
    service.ros2_package(scene)
    pkg = scene / "ros2_pkg" / "cafe"
    ns = _load_launch(pkg / "launch" / "bringup.launch.py", monkeypatch, pkg)
    (nav2,) = ns["_localization"]({"nav2": "true"})
    args = dict(nav2.kw["launch_arguments"])
    assert args == {"map": str(pkg / "maps" / "map.yaml"), "params_file": str(pkg / "params" / "nav2_params.yaml"),
                    "use_sim_time": "true", "autostart": "true"}
    (tf,) = ns["_localization"]({"nav2": "false"})
    x, y, z, yaw = ns["START"]
    assert tf.kw["executable"] == "static_transform_publisher" and tf.kw["parameters"] == [{"use_sim_time": True}]
    assert tf.kw["arguments"] == ["--x", str(x), "--y", str(y), "--z", str(z), "--yaw", str(yaw),
                                  "--frame-id", "map", "--child-frame-id", "odom"]


def test_launch_loopback(scene, monkeypatch):
    """nav2_loopback_sim in place of Isaac Sim and AMCL; it starts after /map is out, on the system's clock."""
    fr = {**ROBOT["frames"], "base_link": "my_base", "base_scan": "lidar"}
    topics = {**ROBOT["topics"], "scan": "/lidar", "odom": "/wheel_odom", "cmd_vel": "/base/cmd_vel"}
    (scene / "ros" / "robot.json").write_text(json.dumps({**ROBOT, "frames": fr, "topics": topics}))
    service.ros2_package(scene)
    pkg = scene / "ros2_pkg" / "cafe"
    ns = _load_launch(pkg / "launch" / "bringup.launch.py", monkeypatch, pkg)
    on = {"sim": "true", "nav2": "true", "loopback": "true"}
    assert ns["_sim"](on) == []  # sim's default is true: loopback:=true alone is enough
    profile = "FASTRTPS_DEFAULT_PROFILES_FILE"
    monkeypatch.setenv(profile, "/mine.xml")  # the user's own profile stays
    assert not any(type(a).__name__ == "SetEnvironmentVariable" for a in ns["_localization"](on))
    monkeypatch.delenv(profile)
    acts = ns["_localization"](on)
    assert type(acts[0]).__name__ == "SetEnvironmentVariable"  # before any node
    assert acts[0].a == (profile, str(pkg / "params" / "fastdds.xml"))
    dds = ET.parse(acts[0].a[1]).getroot()
    assert dds.findtext(".//{*}send_buffers/{*}dynamic") == "true"
    assert dds.find(".//{*}participant").get("is_default_profile") == "true"  # without it nothing uses the profile
    nodes = {a.kw["name"]: a.kw for a in acts if type(a).__name__ == "Node"}
    assert set(nodes) == {"map_server", "lifecycle_manager_map_server"}  # no static map -> odom
    (wait,) = [a for a in acts if type(a).__name__ == "ExecuteProcess"]
    ends = {id(a.a[0].kw["target_action"]): a.a[0].kw["on_exit"] for a in acts if type(a).__name__ == "RegisterEventHandler"}

    def after(step, code=0, down=False, ends=ends):
        return ends[id(step)](types.SimpleNamespace(returncode=code, process_name="step-1"),
                              types.SimpleNamespace(is_shutdown=down))

    assert "/map" in wait.kw["cmd"]
    sim, pose = after(wait)
    assert sim.kw["package"] == "nav2_loopback_sim" and sim.kw["parameters"][1] == {"scan_frame_id": "my_base"}
    assert dict(sim.kw["remappings"]) == {"scan": "/lidar", "odom": "/wheel_odom", "cmd_vel": "/base/cmd_vel"}
    x, y, _, yaw = ns["START"]
    assert pose.kw["cmd"] == ["python3", str(pkg / "launch" / "loopback_pose.py"), str(x), str(y), str(yaw), "odom"]
    ast.parse((pkg / "launch" / "loopback_pose.py").read_text())
    assert not any(type(a).__name__ == "IncludeLaunchDescription" for a in acts)  # Nav2 waits for the robot's tf
    (inc,) = after(pose)
    for step in (wait, pose):
        assert after(step, down=True) == after(step, code=-2, down=True) == []  # Ctrl-C: nothing new is started
        (stop,) = after(step, code=1)
        assert type(stop).__name__ == "Shutdown" and "step-1 failed (exit code 1)" in stop.kw["reason"]
    server, manager = (next(a for a in acts if a.kw.get("name") == n) for n in ("map_server", "lifecycle_manager_map_server"))
    for node in (server, manager, sim):
        assert [type(a).__name__ for a in after(node)] == ["Shutdown"] and after(node, down=True) == []
    args = dict(inc.kw["launch_arguments"])
    assert (args["slam"], args["use_localization"], args["use_sim_time"]) == ("False", "False", "false")
    # every node on the system's clock: a jump from 0 to it makes a waiting costmap give up
    wall = ("rewritten", {"source_file": str(pkg / "params" / "nav2_params.yaml"), "param_rewrites": {"use_sim_time": "false"}})
    assert args["params_file"] == sim.kw["parameters"][0] == nodes["map_server"]["parameters"][0] == wall
    assert not any("use_sim_time" in d for n in (sim.kw, *nodes.values()) for d in n["parameters"] if isinstance(d, dict))
    bare = ns["_localization"]({**on, "nav2": "false"})
    ends2 = {id(a.a[0].kw["target_action"]): a.a[0].kw["on_exit"] for a in bare if type(a).__name__ == "RegisterEventHandler"}
    _, pose2 = after(bare[-1], ends=ends2)
    assert after(pose2, ends=ends2) == []  # a function: launch (Jazzy) fails on an empty list
    params = yaml.safe_load((pkg / "params" / "nav2_params.yaml").read_text())
    assert params["loopback_simulator"]["ros__parameters"]["use_sim_time"] is False


def test_package_xml(scene):
    service.ros2_package(scene)
    root = ET.parse(scene / "ros2_pkg" / "cafe" / "package.xml").getroot()
    assert root.findtext("name") == "cafe"
    assert {e.text for e in root.findall("exec_depend")} >= {"launch", "launch_ros", "nav2_bringup", "rviz2"}


def test_missing_inputs(scene):
    for f, how in (("scene.usda", "compose"), ("nav/map.yaml", "nav-map"), ("nav/map.pgm", "nav-map"),
                   ("ros/robot.json", "add-robot")):
        (scene / f).rename(scene / (f + ".x"))
        r = service.ros2_package(scene)
        assert r["ok"] is False
        assert f"run agentic-sim-world-gen {how}" in r["error"]
        (scene / (f + ".x")).rename(scene / f)
    assert service.ros2_package(scene)["ok"]


def test_robot_json_too_new_or_broken(scene):
    rf = scene / "ros" / "robot.json"
    rf.write_text(json.dumps({**ROBOT, "format_version": 2}))
    r = service.ros2_package(scene)
    assert not r["ok"] and "format_version" in r["error"]
    rf.write_text("{")
    assert not service.ros2_package(scene)["ok"]
    assert not (scene / "ros2_pkg").exists()


def test_warnings(scene):
    (scene / "nav" / "nav.json").write_text(json.dumps({"made_from": "other", "robot": {"radius": 0.05}}))
    r = service.ros2_package(scene)
    assert r["ok"]
    assert len(r["warnings"]) == 2


def test_robot_json_without_numeric_radius(scene):
    rf = scene / "ros" / "robot.json"
    for bad in ({k: v for k, v in ROBOT.items() if k != "radius"}, {**ROBOT, "radius": "0.1"}, [1]):
        rf.write_text(json.dumps(bad))
        r = service.ros2_package(scene)
        assert r["ok"] is False and ("radius" in r["error"] or "JSON object" in r["error"])
    assert not (scene / "ros2_pkg").exists()


def test_nav_json_missing_or_broken_has_own_warning(scene):
    nf = scene / "nav" / "nav.json"
    nf.unlink()
    r = service.ros2_package(scene)
    assert r["ok"] and r["warnings"] == ["nav/nav.json not found; run nav_map again"]
    nf.write_text("{")
    r = service.ros2_package(scene)
    assert r["ok"] and r["warnings"] == ["nav/nav.json is not valid JSON; run nav_map again"]
    nf.write_text("[]")
    r = service.ros2_package(scene)
    assert r["ok"] and r["warnings"] == ["nav/nav.json is not a JSON object; run nav_map again"]


def test_regenerate_replaces_whole(scene):
    service.ros2_package(scene)
    pkg = scene / "ros2_pkg" / "cafe"
    (pkg / "old.txt").write_text("x")
    (pkg / "maps" / "stale.pgm").write_text("x")
    r = service.ros2_package(scene)
    assert r["ok"]
    assert not (pkg / "old.txt").exists() and not (pkg / "maps" / "stale.pgm").exists()
    assert {str(p.relative_to(pkg)) for p in pkg.rglob("*") if p.is_file()} == EXPECTED
    assert [p.name for p in (scene / "ros2_pkg").iterdir()] == ["cafe"]


def test_cli_json(scene, capsys):
    assert cli.main(["ros2-pkg", str(scene), "--name", "Foo Bar", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] and out["name"] == "foo_bar" and set(out["files"]) == EXPECTED


def test_cli_plain_and_failure(scene, tmp_path, capsys):
    assert cli.main(["ros2-pkg", str(scene)]) == 0
    assert "cafe" in capsys.readouterr().out
    (scene / "ros" / "robot.json").unlink()
    assert cli.main(["ros2-pkg", str(scene), "--json"]) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False and "run agentic-sim-world-gen add-robot" in out["error"]


def _template_tokens(name):
    return set(re.findall(r"@([A-Z_]+)@", (ros2_pkg.DATA / name).read_text()))


def test_tokens_match_header():
    """Every @X@ in nav2_params.jazzy.yaml is listed in its header, and every listed token is used."""
    text = (ros2_pkg.DATA / "nav2_params.jazzy.yaml").read_text()
    head = text.split("\namcl:", 1)[0].split("# Tokens", 1)[1]
    listed = set()
    for line in head.splitlines()[1:]:
        m = re.match(r"#   ([A-Z_]+(?: [A-Z_]+)*)(?:\s{2,}|$)", line)
        if m:
            listed |= set(m.group(1).split())
    used = _template_tokens("nav2_params.jazzy.yaml")
    assert used == listed


def test_tokens_filled_by_code(scene):
    """The tokens the code replaces are exactly the ones the templates use (none unknown, none unused)."""
    seen: set[str] = set()
    orig = ros2_pkg._fill

    def spy(text, tokens, what):
        if what in ("nav2_params", "world.rviz"):
            seen.update(tokens)
            assert set(re.findall(r"@([A-Z_]+)@", text)) <= set(tokens), what
        return orig(text, tokens, what)

    ros2_pkg._fill = spy
    try:
        service.ros2_package(scene)
    finally:
        ros2_pkg._fill = orig
    assert seen == _template_tokens("nav2_params.jazzy.yaml") | _template_tokens("world.rviz")


def _maintainer(scene):
    m = ET.parse(scene / "ros2_pkg" / "cafe" / "package.xml").getroot().find("maintainer")
    return m.text, m.get("email")


def test_maintainer_default(scene):
    assert service.ros2_package(scene)["ok"]
    assert _maintainer(scene) == ("agentic-sim-world-gen", "maintainer@example.com")
    assert "&#" not in (scene / "ros2_pkg" / "cafe" / "package.xml").read_text()


def test_maintainer_given_and_escaped(scene):
    assert service.ros2_package(scene, maintainer="Jane Doe <jane@lab.example.org>")["ok"]
    assert _maintainer(scene) == ("Jane Doe", "jane@lab.example.org")
    assert service.ros2_package(scene, maintainer="A&B <C> D <a@b.c>")["ok"] is False  # < and > cannot be in the name
    assert service.ros2_package(scene, maintainer="Tom & Jerry's \"Lab\" <tj@b.co>")["ok"]
    assert _maintainer(scene) == ("Tom & Jerry's \"Lab\"", "tj@b.co")
    assert service.ros2_package(scene, maintainer="R&D (a) <rd+x@b.co>")["ok"]
    assert _maintainer(scene) == ("R&D (a)", "rd+x@b.co")


@pytest.mark.parametrize("bad", ["", "Jane", "jane@example.com", "<jane@example.com>", "Jane <jane>", "Jane <jane@x>",
                                 "Jane <a b@x.y>", "Jane <a@x.y> extra"])
def test_maintainer_bad_form(scene, bad):
    r = service.ros2_package(scene, maintainer=bad)
    assert r["ok"] is False and "Name <email>" in r["error"]
    assert not (scene / "ros2_pkg").exists()


def test_cli_maintainer(scene, capsys):
    assert cli.main(["ros2-pkg", str(scene), "--maintainer", "Jane <j@x.org>"]) == 0
    assert _maintainer(scene) == ("Jane", "j@x.org")
    capsys.readouterr()
    assert cli.main(["ros2-pkg", str(scene), "--maintainer", "nope"]) == 1
    assert "Name <email>" in capsys.readouterr().out


def test_rviz_view_fits_map(scene):
    """world.rviz opens centered on the map, zoomed so the whole map fits the map pane (not the fixed scale 40)."""
    service.ros2_package(scene)
    pkg = scene / "ros2_pkg" / "cafe"
    meta = yaml.safe_load((pkg / "maps" / "map.yaml").read_text())
    x, y, scale = ros2_pkg.map_view(pkg / "maps")
    view = yaml.safe_load((pkg / "rviz" / "world.rviz").read_text())["Visualization Manager"]["Views"]["Current"]
    assert (view["X"], view["Y"], view["Scale"]) == (round(x, 4), round(y, 4), round(scale, 4))
    lines = [ln for ln in (pkg / "maps" / "map.pgm").read_bytes().split(b"\n")[:4] if not ln.startswith(b"#")]
    w_px, h_px = (int(v) for v in lines[1].split())
    w, h = w_px * meta["resolution"], h_px * meta["resolution"]
    assert x == pytest.approx(meta["origin"][0] + w / 2) and y == pytest.approx(meta["origin"][1] + h / 2)
    assert w * scale <= ros2_pkg.RVIZ_VIEW_PX[0] and h * scale <= ros2_pkg.RVIZ_VIEW_PX[1]
    assert max(w * scale / ros2_pkg.RVIZ_VIEW_PX[0], h * scale / ros2_pkg.RVIZ_VIEW_PX[1]) == pytest.approx(0.85)


def _displays(scene, name="cafe"):
    rviz = yaml.safe_load((scene / "ros2_pkg" / name / "rviz" / "world.rviz").read_text())
    return rviz["Visualization Manager"]["Displays"]


def test_rviz_camera_image_only_with_a_camera(tmp_path):
    """an Image display of the camera topic when robot.json has a camera (add-robot --camera), else none."""
    plain = make(tmp_path / "a")
    assert service.ros2_package(plain)["ok"]
    assert "rviz_default_plugins/Image" not in [d["Class"] for d in _displays(plain)]
    cam = {"prim": "/World/Robot/x/agentic_sim_world_gen_camera", "width": 640, "height": 480, "hz": 10, "hfov_deg": 69.0,
           "topics": {"image": "/cam/rgb", "depth": "/cam/depth", "camera_info": "/cam/info",
                      "depth_camera_info": "/cam/depth_info"},
           "frames": {"link": "camera_link", "optical": "camera_optical_frame"}}
    d = make(tmp_path / "b", robot={**ROBOT, "topics": {**ROBOT["topics"], "camera_image": "/cam/rgb"}, "camera": cam})
    assert service.ros2_package(d)["ok"]
    (img,) = [x for x in _displays(d) if x["Class"] == "rviz_default_plugins/Image"]
    assert img["Topic"]["Value"] == "/cam/rgb" and img["Enabled"] is True
    assert [x["Class"] for x in _displays(d) if x["Class"] != "rviz_default_plugins/Image"] == \
        [x["Class"] for x in _displays(plain)]


def test_nova_carter_nav2_params(tmp_path):
    """Nova Carter's radius from robot.json and its own inflation radius (3x 0.66 would close doorways)."""
    robot = {**ROBOT, "model": "nova_carter", "radius": 0.66,
             "frames": {"odom": "odom", "base_link": "base_link", "base_scan": "front_2d_lidar"}}
    d = make(tmp_path, robot=robot)
    service.ros2_package(d)
    p = yaml.safe_load((d / "ros2_pkg" / "cafe" / "params" / "nav2_params.yaml").read_text())
    for c in ("local_costmap", "global_costmap"):
        prm = p[c][c]["ros__parameters"]
        assert prm["robot_radius"] == 0.66 and prm["inflation_layer"]["inflation_radius"] == 1.0
