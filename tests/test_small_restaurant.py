"""The small restaurant example: examples/small_restaurant.json reads as a spec for people who walk and sit."""
import json
from pathlib import Path

from agentic_sim_world_gen.scene.spec import SceneSpec

EXAMPLES = Path(__file__).parent.parent / "examples"


def _spec():
    return SceneSpec.model_validate(json.loads((EXAMPLES / "small_restaurant.json").read_text()))


def test_small_restaurant_is_a_spec_for_people():
    spec = _spec()
    assert spec.actors is True
    assert any(o.kind == "door" for o in spec.room.openings)
    tables = [o for o in spec.objects if o.query == "dining table"]
    chairs = [o for o in spec.objects if o.seat is not None]
    assert 3 <= len(tables) <= 4 and all(o.fixed for o in tables)
    assert len(chairs) == 10 and all(o.query == "dining chair" for o in chairs)


def test_every_chair_faces_a_table_of_the_scene():
    spec = _spec()
    ids = {o.id for o in spec.objects if o.query == "dining table"}
    for o in spec.objects:
        if o.seat is not None:
            assert o.layout and o.layout.facing in ids, o.id


def test_seated_chairs_are_fixed_only_through_actors():
    spec = _spec()
    chairs = [o for o in spec.objects if o.seat is not None]
    # a chair's own `fixed` stays false; compose treats `seat` + `actors` as fixed (usd/compose.py)
    assert spec.actors is True and len(chairs) == 10 and not any(o.fixed for o in chairs)
    assert spec.room.place == "restaurant"


def test_every_chair_resolves_to_the_simready_dining_chair(tmp_path, monkeypatch):
    from agentic_sim_world_gen import service
    from agentic_sim_world_gen.assets import cards
    for v in ("ASSET_CARDS", "SOURCES", "SIMREADY_INDEX", "ISAAC_INDEX", "POLYHAVEN_INDEX", "KIND_TABLE"):
        monkeypatch.delenv(f"AGENTIC_SIM_WORLD_GEN_{v}", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr(service, "_provider", None)
    cards._load.cache_clear()
    try:
        chairs = [o for o in _spec().objects if o.seat is not None]
        assert len(chairs) == 10
        for o in chairs:
            found = service._find_candidates(o, 5)
            assert found[0]["source"] == "simready-central", o.id
            assert cards.key(found[0]["uri"]) == "simready_usd/dining_chair", o.id
    finally:
        monkeypatch.setattr(service, "_provider", None)
        cards._load.cache_clear()
