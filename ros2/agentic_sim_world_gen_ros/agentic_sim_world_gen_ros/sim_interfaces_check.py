"""sim_interfaces_check: load a world, add an object, reset. It knows nothing but simulation_interfaces.

    sim_interfaces_check --at 4.0 1.1 0.12 --uri /Isaac/Props/YCB/Axis_Aligned_Physics/003_cracker_box.usd [--world rest]

No topic, no name and no service of agentic-sim-world-gen is used, so any simulator that has these services should do. For ros_run.py
start it with --simulation-interfaces (simulation_interfaces:=true in the launch file). Prints one line per step.
Exit code: 0 all steps did what they say, 1 not (the line that failed says why), 2 a service is not there.
"""

from __future__ import annotations

import argparse
import math
import sys
import time

NAME = "check_object"


def pick(names: list[str], world: str | None) -> int:
    """The world to load: the one named, else the first. ValueError if it is not there."""
    if world is None and names:
        return 0
    if world not in names:
        raise ValueError(f"no world {world or ''} among {names}")
    return names.index(world)


def check(call, world: str | None, uri: str, at: tuple[float, float, float], hold: float, say=print) -> None:
    """The steps. call(name of the srv, **fields of the request) gives the response, or raises RuntimeError if its result is
    not ok. `hold`: seconds before and after the object is there, to look at it."""
    def state() -> int:
        return call("GetSimulationState").state.state

    def objects() -> list[str]:
        return [e for e in call("GetEntities").entities if e.rsplit("/", 1)[-1] == NAME]

    worlds = call("GetAvailableWorlds").worlds
    w = worlds[pick([w.name for w in worlds], world)]
    t = time.monotonic()
    loaded = call("LoadWorld", uri=w.world_resource.uri).world
    say(f"loaded {loaded.name} in {time.monotonic() - t:.1f} s")
    if (now := call("GetCurrentWorld").world.world_resource.uri) != w.world_resource.uri:
        raise RuntimeError(f"{now} is open, not {w.world_resource.uri}")
    if (s := state()) != 0:
        raise RuntimeError(f"a loaded world has to be stopped (0), not in state {s}")
    call("SetSimulationState", state=1)
    if (s := state()) != 1:
        raise RuntimeError(f"it does not play: state {s}")
    time.sleep(hold)
    name = call("SpawnEntity", name=NAME, uri=uri, at=at).entity_name
    time.sleep(max(hold, 1.0))
    p = call("GetEntityState", entity=name).state.pose.position
    say(f"added {name}, now at ({p.x:.3f}, {p.y:.3f}, {p.z:.3f})")
    if not objects() or math.dist((p.x, p.y, p.z), at) > 0.5:
        raise RuntimeError(f"{name} is not where it was put, {at}")
    t = time.monotonic()
    call("ResetSimulation")
    say(f"reset in {time.monotonic() - t:.1f} s")
    if left := objects():
        raise RuntimeError(f"still there after the reset: {left}")
    if (s := state()) != 1:
        raise RuntimeError(f"it does not play after the reset: state {s}")
    say("the object is gone, the simulation plays")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--world", help="name of the world (default: the first of get_available_worlds)")
    ap.add_argument("--uri", required=True, help="the object: one of get_spawnables, or what else the simulator takes")
    ap.add_argument("--at", required=True, type=float, nargs=3, metavar=("X", "Y", "Z"), help="where to put it [m]")
    ap.add_argument("--hold", type=float, default=0.0, help="seconds to wait before and after the object is added")
    ap.add_argument("--timeout", type=float, default=300.0, help="seconds for one call; a world may load for minutes")
    args = ap.parse_args()

    import rclpy
    from geometry_msgs.msg import Point, Pose, PoseStamped, Quaternion
    from simulation_interfaces import srv
    from simulation_interfaces.msg import SimulationState

    rclpy.init()
    node = rclpy.create_node("sim_interfaces_check")
    names = {"GetAvailableWorlds": "get_available_worlds", "GetCurrentWorld": "get_current_world", "LoadWorld": "load_world", "SetSimulationState": "set_simulation_state",
             "GetSimulationState": "get_simulation_state", "SpawnEntity": "spawn_entity", "GetEntityState": "get_entity_state",
             "GetEntities": "get_entities", "ResetSimulation": "reset_simulation"}
    clients = {k: node.create_client(getattr(srv, k), n) for k, n in names.items()}
    for c in clients.values():
        if not c.wait_for_service(args.timeout):
            print(f"no service {c.srv_name}", file=sys.stderr)
            sys.exit(2)

    def call(kind: str, **fields):
        if "at" in fields:
            pose = Pose(position=Point(**dict(zip("xyz", fields.pop("at")))), orientation=Quaternion(w=1.0))
            fields["initial_pose"] = PoseStamped(pose=pose)
        if kind == "SetSimulationState":
            fields["state"] = SimulationState(state=fields["state"])
        f = clients[kind].call_async(getattr(srv, kind).Request(**fields))
        rclpy.spin_until_future_complete(node, f, timeout_sec=args.timeout)
        if not f.done():
            raise RuntimeError(f"{names[kind]}: no answer in {args.timeout:g} s")
        r = f.result()
        if r.result.result != 1:
            raise RuntimeError(f"{names[kind]}: result {r.result.result} {r.result.error_message}")
        return r

    try:
        check(call, args.world, args.uri, tuple(args.at), args.hold, lambda s: print(s, flush=True))
    except (RuntimeError, ValueError) as e:
        print(f"failed: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
