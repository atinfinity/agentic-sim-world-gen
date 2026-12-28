"""--people of ros_run.py: where the people start and go."""

import importlib.util
import itertools
import math
from pathlib import Path

import pytest

PATH = Path(__file__).resolve().parent.parent / "scripts" / "isaac" / "ros_run.py"


@pytest.fixture(scope="module")
def rr():
    spec = importlib.util.spec_from_file_location("ros_run", PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def points(rr):
    """A navmesh of 6 x 4 m in a box of 10 x 6 m, and a small part of its own that the people cannot reach."""
    def closest(x, y):
        if x > 8:
            return (max(x, 9.0), y, 0.0), 7
        return (min(max(x, 0.0), 6.0), min(max(y, 0.0), 4.0), 0.0), 0

    return rr.walkable_points(closest, (-1, -1, 9.5, 5))


def test_points_on_the_largest_part(points):
    assert len(points) > 300
    assert all(0 <= x <= 6 and 0 <= y <= 4 for x, y, _ in points)


def test_no_navmesh(rr):
    assert rr.walkable_points(lambda x, y: (None, -1), (0, 0, 5, 5)) == []
    with pytest.raises(ValueError, match="only 0 fit"):
        rr.start_points([], 1, 0, (0, 0))


def test_starts_apart(rr, points):
    robot = (3.0, 2.0)
    starts = rr.start_points(points, 5, 1, robot)
    assert all(math.dist(a[:2], b[:2]) >= rr.PEOPLE_START_GAP for a, b in itertools.combinations([robot, *starts], 2))


def test_too_many_people(rr, points):
    with pytest.raises(ValueError, match="no room for 200 people"):
        rr.start_points(points, 200, 1, (3.0, 2.0))


def test_a_person_is_the_same_whatever_the_number(rr, points):
    assert rr.start_points(points, 4, 1, (3.0, 2.0))[:2] == rr.start_points(points, 2, 1, (3.0, 2.0))
    way = [list(itertools.islice(rr.walk(points, seed, k), 20)) for seed, k in ((1, 0), (1, 0), (1, 1), (2, 0))]
    assert way[0] == way[1] and way[0] != way[2] and way[0] != way[3]


def test_walks_are_long(rr, points):
    way = list(itertools.islice(rr.walk(points, 3, 0), 200))
    assert all(math.dist(a[:2], b[:2]) >= rr.PEOPLE_WALK for a, b in itertools.pairwise(way))


def test_a_small_room(rr):
    """No point 2 m away: the farthest one."""
    way = rr.walk([(0.0, 0.0, 0.0), (0.5, 0.0, 0.0), (1.0, 0.0, 0.0)], 0, 0)
    assert all(math.dist(a[:2], b[:2]) >= 0.5 for a, b in itertools.pairwise(itertools.islice(way, 20)))


def test_a_person_who_cannot_get_on_is_sent_elsewhere(rr):
    p = {}
    assert not rr.stands_still(p, 0.0, (1.0, 1.0))
    assert not rr.stands_still(p, 2.9, (1.1, 1.0))
    assert rr.stands_still(p, 3.0, (1.1, 1.0))
    assert not rr.stands_still(p, 3.1, (1.1, 1.0))  # one new point at a time
    assert rr.stands_still(p, 6.0, (1.0, 1.0))
    assert not rr.stands_still(p, 9.0, (1.5, 1.0))  # on the way again
