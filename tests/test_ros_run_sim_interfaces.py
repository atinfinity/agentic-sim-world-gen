"""ros_run.py --simulation-interfaces: what a client may open and add, and the services that replace Isaac Sim's.
Isaac Sim, rclpy and simulation_interfaces are fakes here; the real ones were run by hand (docs/use-ros2.md)."""

import asyncio
import importlib.util
import math
import sys
import types
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

PATH = Path(__file__).resolve().parent.parent / "scripts" / "isaac" / "ros_run.py"
ROOT = "https://assets.example/Isaac/6.1"


@pytest.fixture
def rr():
    spec = importlib.util.spec_from_file_location("ros_run", PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def usd(tmp_path):
    """robot.usda of "open" in a folder with other things."""
    for name in ("open", "other", "no-robot", ".hidden", "a b"):
        (tmp_path / "w" / name / "ros").mkdir(parents=True)
        if name != "no-robot":
            (tmp_path / "w" / name / "ros" / "robot.json").write_text("{}")
        (tmp_path / "w" / name / "ros" / "robot.usda").write_text("#usda 1.0")
    (tmp_path / "w" / "link").symlink_to(tmp_path / "w" / "other")
    chair = tmp_path / "w" / "open" / "assets" / "chair"
    chair.mkdir(parents=True)
    (chair / "model.usda").write_text("#usda 1.0")
    (chair / "photo.png").write_text("")
    (tmp_path / "w" / "open" / "scene.usda").write_text("#usda 1.0")
    (chair / "out.usda").symlink_to(tmp_path / "w" / "open" / "scene.usda")
    return tmp_path / "w" / "open" / "ros" / "robot.usda"


def test_worlds(rr, usd):
    worlds = rr.sim_worlds(usd)
    assert list(worlds) == ["open", "other"]
    other = worlds["other"]
    for uri in ("other", str(other), str(other.parent.parent), other.as_uri()):
        assert rr.find_world(uri, worlds) == other
    for uri in ("", "link", "no-robot", "../w/other", str(other) + "/", str(other.parent / ".." / "ros" / "robot.usda"),
                "https://x.example/w.usd", "/etc/passwd", str(other.parent)):
        assert rr.find_world(uri, worlds) is None, uri
    assert rr.sim_worlds(usd.parent.parent / "scene.usda") == {}  # not <scene>/ros/robot.usda: no neighbours


def test_assets(rr, usd):
    assert rr.asset_uri("/Isaac/Props/a_1.usd", usd, ROOT + "/") == ROOT + "/Isaac/Props/a_1.usd"
    assert rr.asset_uri(ROOT + "/Isaac/Props/a_1.usd", usd, ROOT) == ROOT + "/Isaac/Props/a_1.usd"
    assert rr.asset_uri("assets/chair/model.usda", usd, ROOT) == str((usd.parent.parent / "assets/chair/model.usda").resolve())
    for uri in ("", "/Isaac/../x.usd", "/Isaac/a.usd?x=.usd", "/Isaac/%2e%2e/a.usd", "/etc/x.usd", "https://x.example/a.usd",
                "file:///Isaac/a.usd", ROOT + ".evil.example/Isaac/a.usd", "assets/../scene.usda", "scene.usda",
                "assets/chair/out.usda", "assets/chair/none.usda", "assets/chair/photo.png", str(usd)):
        assert rr.asset_uri(uri, usd, ROOT) is None, uri
    assert "assets/chair/model.usda" in rr.scene_assets(usd) and "assets/chair/photo.png" not in rr.scene_assets(usd)


def pose(x=0.0, w=1.0):
    return NS(position=NS(x=x, y=0.0, z=0.0), orientation=NS(x=0.0, y=0.0, z=0.0, w=w))


def test_pose(rr):
    assert rr.bad_pose(pose()) is None
    assert "finite" in rr.bad_pose(pose(x=math.nan)) and "quaternion" in rr.bad_pose(pose(w=0.0))


def test_no_hang_while_a_world_loads(rr):
    calls = []
    hang = rr.HangWatch(0.1, lambda: calls.append(1))
    hang.start()
    hang.hold()
    rr.time.sleep(0.4)
    assert not calls
    hang.start()  # the next world: the same thread goes on
    rr.time.sleep(0.4)
    assert calls == [1]


class Msg:
    """A message: constants of the class, any field."""

    def __init__(self, **kw):
        self.__dict__.update(kw)


class Result(Msg):
    RESULT_FEATURE_UNSUPPORTED, RESULT_OK, RESULT_NOT_FOUND, RESULT_INCORRECT_STATE, RESULT_OPERATION_FAILED = range(5)


class Response(Msg):
    UNSUPPORTED_FORMAT, NO_RESOURCE, RESOURCE_PARSE_ERROR = 101, 102, 103
    ALREADY_IN_TARGET_STATE, INCORRECT_TRANSITION = 101, 103

    def __init__(self):
        super().__init__(result=Result(result=None), state=NS(state=None))


ROBOT = {"frames": {"base_link": "base_link", "base_scan": "base_scan"}, "camera": {"prim": "/World/Robot/cam"}}


@pytest.fixture
def sim(rr, usd, monkeypatch):
    """(services by name, run, the timeline's state in a list, what the extension did itself, the prims)."""
    services, did, state, prims, order = {}, [], ["playing"], {"/World": False}, []

    class Executor:
        def __init__(self):
            self.nodes = []
            self.add_node = self.nodes.append

    class Manager:
        services, action_servers, node = {"load_world": 1}, {"simulate_steps": 1}, "node"
        executor = NS(_is_shutdown=False, wake=lambda: order.append(("wake", Manager.executor._is_shutdown)), shutdown=lambda: order.append("shutdown"))
        executor_thread = NS(join=lambda t: order.append("ended"), is_alive=lambda: "ended" not in order)

        def unregister_service(self, name):
            order.append("unregister")
            self.services.pop(name)

        def unregister_action_server(self, name):
            order.append("unregister")
            self.action_servers.pop(name)

        def _spin(self):
            order.append(("spin", self.executor.nodes, len(services)))

    manager = Manager()

    class Base:
        def __init__(self):
            self.timeline = NS(is_stopped=lambda: state[0] == "stopped", is_playing=lambda: state[0] == "playing")
            self._initialize_ros2_services()

        def _initialize_ros2_services(self):
            for n in ("GetSimulatorFeatures", "GetSimulationState", "SetSimulationState", "LoadWorld", "UnloadWorld", "ResetSimulation",
                      "GetAvailableWorlds", "GetCurrentWorld", "StepSimulation", "DeleteEntity", "GetEntityState", "GetEntitiesStates",
                      "SetEntityState"):
                h = "_handle_" + "".join("_" + c.lower() if c.isupper() else c for c in n)[1:]
                self._register_service_if_available(n, getattr(self, h))

        def _import_interfaces(self, types_, kind):
            pass

        def _register_service_if_available(self, name, handler):
            services[name] = handler

        async def own(self, request, response):
            did.append(request)
            response.result = Result(result=1)
            return response

        _handle_get_simulation_state = _handle_set_simulation_state = _handle_step_simulation = _handle_delete_entity = own

        async def state(self, request, response):
            did.append(views._physics_sim_view__warp)
            response.of = await sc.get_entity_state(request.entity)
            response.result = Result(result=1)
            return response

        _handle_get_entity_state = _handle_get_entities_states = _handle_set_entity_state = state

        async def _handle_get_simulator_features(self, request, response):
            response.features = NS(features=[40, 42, 43], custom_info="")
            return response

        async def _spawn_single_entity_core(self, name, renaming, uri, string, namespace, pose):
            did.append(uri)
            return 1, "", "/" + name

    def prim(path):
        return NS(GetPath=lambda: path, HasAttribute=lambda a: prims[path], GetTypeName=lambda: "Xform")

    stage = NS(GetPseudoRoot=lambda: NS(GetChildren=lambda: [prim(p) for p in prims]), GetPrimAtPath=lambda p: p in prims,
               Traverse=lambda: [prim(p) for p in (*prims, "/Render/Vars", "/OmniverseKit_Persp")])
    views = NS(_physics_sim_view__warp="the robot's")
    dropped = []

    def new_view(kind, stage_id):
        view = NS(set_subspace_roots=lambda root: None, invalidate=lambda: dropped.append(view))
        return view

    async def state_of(path):
        return path

    sc = NS(get_entity_state=state_of, ROS2ServiceManager=lambda: manager, SimulationControl=Base, asyncio=asyncio,
            stage_utils=NS(get_current_stage=lambda: stage, get_stage_id=lambda s: 1, delete_prim=prims.pop))
    links = ["/World/Robot", "/World/Robot/base_link", "/World/Robot/base_scan", "/World/Robot/cam"]

    def link(path):
        return NS(GetPath=lambda: path, GetName=lambda: path.rpartition("/")[2]) if path in links else None

    asset = NS(GetPrimAtPath=link, GetDefaultPrim=lambda: True, Traverse=lambda: [NS(GetTypeName=lambda: did_type[0])])
    did_type = ["Mesh"]

    def open_asset(url):
        if "none" in url:
            raise RuntimeError("a long text of USD")
        return asset

    msg = {"Result": Result, "SimulationState": NS(STATE_STOPPED=0, STATE_PAUSED=2, STATE_QUITTING=3, STATE_LOADING_WORLD=5),
           "SimulatorFeatures": NS(WORLD_UNLOADING=43, WORLD_TAGS=42), "WorldResource": Msg, "Resource": Msg, "Spawnable": Msg,
           "SpawnResult": NS(NAME_INVALID=102, UNSUPPORTED_FORMAT=103, NO_RESOURCE=104, UNSUPPORTED_ASSETS=108, INVALID_POSE=109)}
    for name, attrs in {
            "omni": {}, "warp": {}, "omni.physics": {}, "omni.physics.tensors": {"create_simulation_view": new_view},
            "isaacsim.core.simulation_manager": {"SimulationManager": views},
            "isaacsim.core.utils.extensions": {"enable_extension": lambda e: None},
            "isaacsim.ros2.sim_control.impl": {"simulation_control": sc},
            "rclpy": {}, "rclpy.executors": {"MultiThreadedExecutor": Executor},
            "isaacsim.storage.native": {"get_assets_root_path": lambda: ROOT},
            "pxr": {"Sdf": NS(Path=NS(IsValidPathString=lambda p: p.startswith("/"))), "Usd": NS(Stage=NS(Open=open_asset), PrimRange=lambda p: [link(k) for k in links if k.startswith(p.GetPath())]),
                    "Gf": None, "UsdPhysics": None, "UsdGeom": NS(GetStageMetersPerUnit=lambda s: 1.0, GetStageUpAxis=lambda s: "Z")},
            "simulation_interfaces": {"msg": NS(**msg)}, "simulation_interfaces.msg": msg}.items():
        mod = types.ModuleType(name)
        mod.__dict__.update(attrs)
        if name.startswith("omni."):
            setattr(sys.modules[name.rpartition(".")[0]], name.rpartition(".")[2], mod)
        monkeypatch.setitem(sys.modules, name, mod)
    monkeypatch.setattr(rr, "load_robot", lambda u: ROBOT)
    monkeypatch.setattr(rr, "ready_bodies", lambda prim: None)
    args, run, stop = NS(usd=str(usd), prim="/World/Robot", people=0), {"ask": None, "robots": {"/World/Robot": "/World/Robot/base_link", "/World/robot2": "/World/robot2/base_link"}}, []
    control = rr.sim_control(args, stop, run)
    assert not Manager.services and not Manager.action_servers  # the extension's own are gone
    manager.executor_thread.join(10)
    # its thread would die, and no service answer, if it still ran when they go; the new one serves what is there now
    assert order == [("wake", True), "ended", "shutdown", "unregister", "unregister", ("spin", ["node"], len(services))]
    return NS(services=services, run=run, stop=stop, state=state, did=did, prims=prims, sc=sc, control=control, type=did_type, links=links, views=views, dropped=dropped)


def ask(sim, name, opened=False, **request):
    """The response; the main loop opens what is asked for if `opened`, else nothing may be asked for."""
    async def go():
        t = asyncio.ensure_future(sim.services[name](Msg(**request), Response()))
        for _ in range(5):
            await asyncio.sleep(0)
        if opened:
            assert not t.done()  # it answers when the scene is there
            other = await sim.services["GetSimulationState"](Msg(), Response())
            assert other.state.state == 5
            assert (await sim.services["StepSimulation"](Msg(steps=1), Response())).result.result == Result.RESULT_INCORRECT_STATE
            seen.append({k: sim.run["ask"][k] for k in ("usd", "play")})
            sim.run["ask"]["done"].set_result(None)
            sim.run["ask"] = None
        return await t

    seen: list = []
    r = asyncio.run(go())
    assert sim.run["ask"] is None
    return (r, seen[0]) if opened else r


def test_entities_are_the_prims_of_the_usd_stage(sim):
    sim.prims["/box"] = sim.prims["/Render_box"] = True
    assert sim.sc.get_filtered_entities(None) == (["/World", "/box", "/Render_box"], "")  # not from the Fabric stage
    assert sim.sc.get_filtered_entities(None, "^/b") == (["/box"], "")
    assert sim.sc.get_filtered_entities(None, "(")[1].startswith("Invalid regex")


def test_load_world(sim, usd):
    other = str(usd.parents[2] / "other" / "ros" / "robot.usda")
    r, opened = ask(sim, "LoadWorld", True, uri="other", resource_string="")
    assert r.result.result == Result.RESULT_OK and r.world.name == "other" and opened == {"usd": other, "play": False}
    assert ask(sim, "LoadWorld", uri="/etc/x.usd", resource_string="").result.result == Result.RESULT_NOT_FOUND
    assert ask(sim, "LoadWorld", uri="", resource_string="").result.result == Response.NO_RESOURCE


def test_a_world_with_a_bad_robot_is_not_opened(rr, sim, monkeypatch):
    def bad(usd):
        raise ValueError("run add-robot again")

    monkeypatch.setattr(rr, "load_robot", bad)
    r = ask(sim, "LoadWorld", uri="other", resource_string="")
    assert r.result.result == Response.RESOURCE_PARSE_ERROR and "add-robot" in r.result.error_message
    monkeypatch.setattr(rr, "load_robot", lambda usd: {**ROBOT, "others": [{"prim": "/World/robot9"}]})  # not in the stage
    r = ask(sim, "LoadWorld", uri="other", resource_string="")
    assert r.result.result == Response.RESOURCE_PARSE_ERROR and "/World/robot9 not found" in r.result.error_message
    monkeypatch.setattr(rr, "load_robot", lambda usd: ROBOT)
    for gone in ("cam", "base_link", "base_scan"):  # play_world() would end ros_run.py, with the open scene closed already
        sim.links.remove(f"/World/Robot/{gone}")
        r = ask(sim, "LoadWorld", uri="other", resource_string="")
        assert r.result.result == Response.RESOURCE_PARSE_ERROR and gone in r.result.error_message
        sim.links.append(f"/World/Robot/{gone}")


def test_no_world_is_opened_while_an_object_is_added(sim):
    sim.control.spawning = 1
    for name, more in (("ResetSimulation", {"scope": 0, "SCOPE_DEFAULT": 0, "SCOPE_ALL": 255}), ("LoadWorld", {"uri": "other", "resource_string": ""})):
        assert ask(sim, name, **more).result.result == Result.RESULT_INCORRECT_STATE
    sim.control.spawning, sim.run["ask"] = 0, {"usd": "x"}
    assert asyncio.run(sim.control._spawn_single_entity_core("box", False, "/Isaac/x.usd", "", "", None))[0] == Result.RESULT_INCORRECT_STATE
    assert not sim.did and sim.control.spawning == 0


def test_reset(sim, usd):
    scopes = {"SCOPE_DEFAULT": 0, "SCOPE_SPAWNED": 4, "SCOPE_ALL": 255}
    for scope in (0, 255):
        r, opened = ask(sim, "ResetSimulation", True, scope=scope, **scopes)
        assert r.result.result == Result.RESULT_OK and opened == {"usd": str(usd), "play": True}
    for scope in (1, 2):
        assert ask(sim, "ResetSimulation", scope=scope, **scopes).result.result == Result.RESULT_FEATURE_UNSUPPORTED
    sim.prims["/box"] = True
    assert ask(sim, "ResetSimulation", scope=4, **scopes).result.result == Result.RESULT_OK
    assert list(sim.prims) == ["/World"]


def test_states(sim, usd):
    def to(state, **kw):
        return ask(sim, "SetSimulationState", state=NS(state=state), **kw)

    assert to(1).result.result == Response.ALREADY_IN_TARGET_STATE
    r, opened = to(0, opened=True)  # never the timeline's own stop, which ends ros_run.py with code 3
    assert opened == {"usd": str(usd), "play": False} and r.result.result == Result.RESULT_OK and not sim.did
    sim.state[0] = "stopped"
    assert to(2).result.result == Response.INCORRECT_TRANSITION and not sim.did
    assert ask(sim, "StepSimulation", steps=1).result.result == Result.RESULT_OPERATION_FAILED
    assert to(1).result.result == Result.RESULT_OK and len(sim.did) == 1


def test_not_supported(sim):
    for name in ("UnloadWorld", "GetNamedPoses", "GetNamedPoseBounds", "SetEntityInfo"):
        assert ask(sim, name).result.result == Result.RESULT_FEATURE_UNSUPPORTED
    assert ask(sim, "GetSimulatorFeatures").features.features == [40]


def test_delete_only_what_was_added(sim):
    assert ask(sim, "DeleteEntity", entity="/World").result.result == Result.RESULT_OPERATION_FAILED
    assert ask(sim, "DeleteEntity", entity="/none").result.result == Result.RESULT_NOT_FOUND
    sim.prims["/box"] = True
    assert ask(sim, "DeleteEntity", entity="/box").result.result == Result.RESULT_OK


def test_states_of_entities_do_not_use_the_view_of_the_robot(sim):
    """PhysX drops a whole view when a body in it is deleted: /odom and /scan stopped."""
    state = NS(pose=pose())
    for name in ("GetEntityState", "GetEntitiesStates", "SetEntityState"):
        assert ask(sim, name, entity="/box", state=state).result.result == Result.RESULT_OK
        assert sim.did[-1] is sim.dropped[-1] and sim.views._physics_sim_view__warp == "the robot's"
    assert len(sim.dropped) == 3
    for change in ({"entity": "/World/Robot"}, {"entity": "/World/Robot/base_link"}, {"entity": "/World/robot2"}, {"entity": "/World"}, {"entity": "/"}, {"state": NS(pose=pose(x=math.inf))}):
        r = ask(sim, "SetEntityState", **{"entity": "/box", "state": state, **change})
        assert r.result.result == Result.RESULT_OPERATION_FAILED and len(sim.did) == 3
    assert ask(sim, "GetEntityState", entity="/World/Robot").of == "/World/Robot/base_link"  # its prim does not move
    assert ask(sim, "GetEntityState", entity="/World/robot2").of == "/World/robot2/base_link"
    sim.views._physics_sim_view__warp = None  # stopped
    assert ask(sim, "GetEntityState", entity="/box").result.result == Result.RESULT_OK and sim.did[-1] is None


@pytest.mark.parametrize(("change", "code"), [
    ({}, 1), ({"name": "", "allow_renaming": True}, 1), ({"name": ""}, 102), ({"name": "World/Robot/x"}, 102), ({"uri": ""}, 104),
    ({"uri": "", "resource_string": "<sdf/>"}, 103), ({"uri": "https://x.example/a.usd"}, 104), ({"uri": "/Isaac/none.usd"}, 104),
    ({"frame": "base_link"}, 109),
    ({"pose": pose(w=0.0)}, 109), ({"type": "OmniGraph"}, 108)])
def test_spawn(sim, change, code):
    a = {"name": "box", "allow_renaming": False, "uri": "/Isaac/Props/003_box.usd", "resource_string": "", "frame": "", "pose": pose(),
         "type": "Mesh", **change}
    sim.type[0] = a["type"]
    stamped = NS(header=NS(frame_id=a["frame"]), pose=a["pose"])
    got = asyncio.run(sim.control._spawn_single_entity_core(a["name"], a["allow_renaming"], a["uri"], a["resource_string"], "", stamped))
    assert got[0] == code and sim.did == ([ROOT + "/Isaac/Props/003_box.usd"] if code == 1 else [])
    if code == 1:
        assert got[2] == "/" + (a["name"] or "entity_003_box")
    assert sim.control.spawning == 0
