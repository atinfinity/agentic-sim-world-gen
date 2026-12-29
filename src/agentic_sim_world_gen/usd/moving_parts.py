"""The drawers and doors of the furniture in a composed scene: what moves, on which axis and how far."""

from __future__ import annotations

from typing import Any


def read(stage, root: str = "/World/Objects") -> list[dict[str, Any]]:
    """[{path (the rigid body that moves), bodies (it and all that is fastened to it), kind ("slide" / "turn"), axis (a unit vector;
    the part opens along it, or turns around it by the right hand), at (a point on it, [m]), opens (how far, m or deg)}].
    A joint is a row if it lets a part go as far as a drawer or a door does (reset_parts.opens) and one of its two sides
    is loose without it."""
    from pxr import Gf, Usd, UsdGeom, UsdPhysics

    from agentic_sim_world_gen.usd.reset_parts import opens

    top = stage.GetPrimAtPath(root)
    if not top:
        return []
    joints = {}  # path -> its bodies; "" = the world, which is anything that is no rigid body
    near: dict[str, set[str]] = {}  # body -> its joints
    roots = set()
    for p in Usd.PrimRange(top, Usd.TraverseInstanceProxies()):
        if p.HasAPI(UsdPhysics.ArticulationRootAPI):
            roots.add(str(p.GetPath()))
        if not p.IsA(UsdPhysics.Joint) or UsdPhysics.Joint(p).GetJointEnabledAttr().Get() is False:
            continue
        ends = []
        for rel in (UsdPhysics.Joint(p).GetBody0Rel(), UsdPhysics.Joint(p).GetBody1Rel()):
            body = stage.GetPrimAtPath(t[0]) if (t := rel.GetTargets()) else None
            # compose switches the bodies of what hangs on a wall off
            moves = body and body.HasAPI(UsdPhysics.RigidBodyAPI) and UsdPhysics.RigidBodyAPI(body).GetRigidBodyEnabledAttr().Get() is not False
            ends.append(str(body.GetPath()) if moves else "")
        joints[str(p.GetPath())] = ends
        for b in ends:
            near.setdefault(b, set()).add(str(p.GetPath()))

    def side(body: str, without: str) -> set[str]:
        """The bodies that hang together with this one; "" among them if it is fastened to the world."""
        seen, todo = {body}, [body]
        while todo:
            b = todo.pop()
            for j in near[b] - {without} if b else ():
                new = set(joints[j]) - seen
                seen |= new
                todo += new
        return seen

    xf = UsdGeom.XformCache()
    out = []
    for path, (b0, b1) in joints.items():
        prim = stage.GetPrimAtPath(path)
        if (how := opens(prim)) is None:
            continue
        kind, axis, far, _ = how
        moves, body = side(b1, path), b1
        if "" in moves or (moves & roots and b0):
            moves, body, far = side(b0, path), b0, -far
        if "" in moves or {b0, b1} <= moves:
            continue  # it holds on both sides
        at = Gf.Vec3d(UsdPhysics.Joint(prim).GetLocalPos0Attr().Get())
        if targets := UsdPhysics.Joint(prim).GetBody0Rel().GetTargets():
            at = xf.GetLocalToWorldTransform(stage.GetPrimAtPath(targets[0])).Transform(at)
        out.append({"path": body, "bodies": sorted(moves), "kind": kind, "axis": tuple(axis * (1 if far > 0 else -1)),
                    "at": tuple(at), "opens": abs(far)})
    return out
