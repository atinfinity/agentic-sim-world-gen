"""sim_interfaces_check against a fake simulator."""

from types import SimpleNamespace as NS

import pytest
from agentic_sim_world_gen_ros.sim_interfaces_check import check, pick


class Sim:
    """What simulation_interfaces says a simulator does; `wrong` is the service that only says it does."""

    def __init__(self, wrong=""):
        self.wrong, self.state, self.things, self.calls = wrong, 1, ["/World"], []
        self.world, self.fall = "/w/open", 0.0

    def __call__(self, kind, **k):
        self.calls.append(kind)
        ok = kind != self.wrong
        if kind == "GetAvailableWorlds":
            return NS(worlds=[NS(name=n, world_resource=NS(uri=f"/w/{n}")) for n in ("a", "b")])
        if kind == "LoadWorld":
            self.world, self.state = k["uri"] if ok else self.world, 0  # a wrong one only stops
            return NS(world=NS(name="x"))
        if kind == "GetCurrentWorld":
            return NS(world=NS(world_resource=NS(uri=self.world)))
        if kind == "SetSimulationState":
            self.state = k["state"] if ok else self.state
        if kind == "GetSimulationState":
            return NS(state=NS(state=self.state))
        if kind == "SpawnEntity":
            self.things += ["/" + k["name"]] if ok else []
            self.at = NS(**dict(zip("xyz", k["at"])))
            return NS(entity_name="/" + k["name"])
        if kind == "GetEntityState":
            return NS(state=NS(pose=NS(position=NS(x=self.at.x, y=self.at.y, z=self.at.z - self.fall))))
        if kind == "GetEntities":
            return NS(entities=list(self.things))
        if kind == "ResetSimulation" and ok:
            self.things = ["/World"]


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)


def test_the_three_steps():
    sim, said = Sim(), []
    check(sim, "b", "/Isaac/x.usd", (1.0, 2.0, 0.1), 0.0, said.append)
    assert sim.world == "/w/b" and "/check_object, now at (1.000, 2.000, 0.100)" in said[1] and "gone" in said[-1]
    order = [c for c in sim.calls if c in ("LoadWorld", "SpawnEntity", "ResetSimulation")]
    assert order == ["LoadWorld", "SpawnEntity", "ResetSimulation"]


@pytest.mark.parametrize("wrong", ["LoadWorld", "SetSimulationState", "SpawnEntity", "ResetSimulation"])
def test_a_service_that_does_nothing_is_noticed(wrong):
    with pytest.raises(RuntimeError):
        check(Sim(wrong), None, "/Isaac/x.usd", (1.0, 2.0, 0.1), 0.0, lambda s: None)


def test_an_object_that_fell_through_the_floor_is_noticed():
    sim = Sim()
    sim.fall = 50.0
    with pytest.raises(RuntimeError, match="not where it was put"):
        check(sim, None, "/Isaac/x.usd", (1.0, 2.0, 0.1), 0.0, lambda s: None)


def test_pick():
    assert pick(["a", "b"], None) == 0 and pick(["a", "b"], "b") == 1
    for names, world in (([], None), (["a"], "c")):
        with pytest.raises(ValueError):
            pick(names, world)
