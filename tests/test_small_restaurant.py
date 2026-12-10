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
