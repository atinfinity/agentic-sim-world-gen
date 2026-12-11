"""knee._clear looks the grids up in its own loops: tuck_depth gives the depths it gave before."""

import math
import random

from agentic_sim_world_gen.layout import knee


def test_tuck_depth_as_before():
    """Depths that tuck_depth gave before the lookups were written out (made with the previous _clear on random grids)."""
    import json
    from pathlib import Path

    cases = json.loads((Path(__file__).parent / "fixtures" / "knee_tuck.json").read_text())
    assert sum(c["depth"] > 0 for c in cases) >= 10
    for c in cases:
        a = c["a"]
        assert knee.tuck_depth(c["desk"], (a[0], a[1]), a[2], a[3], a[4], c["chair"], a[5], a[6], a[7], a[8], a[9],
                               None, a[10]) == c["depth"]


def _clear_as_before(desk, desk_pos, desk_yaw, chair, cpos, chair_yaw, u0, u1, side, u, v, z_step, v0=0.0):
    """_clear before the lookups were written out: every look-up through at(_local(...))."""
    nu = max(1, math.ceil((u1 - u0) / knee.SAMPLE))
    nv = max(1, math.ceil(2 * side / knee.SAMPLE))
    for a in range(nu + 1):
        uu = u0 + (u1 - u0) * a / nu
        for b in range(nv + 1):
            vv = v0 - side + 2 * side * b / nv
            w = (desk_pos[0] + u[0] * uu + v[0] * vv, desk_pos[1] + u[1] * uu + v[1] * vv)
            top = knee.at(chair, "hi", *knee._local(w, cpos, chair_yaw))
            if top is None:
                continue
            for du, dv in ((0.0, 0.0), (-knee.SIDE_CLEAR, 0.0), (0.0, knee.SIDE_CLEAR), (0.0, -knee.SIDE_CLEAR)):
                q = (w[0] + u[0] * du + v[0] * dv, w[1] + u[1] * du + v[1] * dv)
                under = knee.at(desk, "lo", *knee._local(q, desk_pos, desk_yaw))
                if under is not None and top + z_step + knee.CLEAR > under:
                    return False
    return True


def test_clear_as_before_on_random_grids():
    """_clear's own look-ups against at(_local(...)), on small grids where cell edges and yaws vary."""
    rnd = random.Random(1)
    agree = {True: 0, False: 0}
    for _ in range(400):
        n, m = rnd.randint(2, 8), rnd.randint(2, 8)
        cell = rnd.choice((0.02, 0.03, 0.05))

        def grid(n=n, m=m, cell=cell):
            rows = [[None if rnd.random() < 0.3 else round(rnd.uniform(0.2, 0.8), 3) for _ in range(n)]
                    for _ in range(m)]
            return {"x0": -cell * n / 2, "y0": -cell * m / 2, "cell": cell, "lo": rows, "hi": rows[::-1]}

        desk, chair = grid(), grid()
        dpos, cpos = (rnd.uniform(0, 2), rnd.uniform(0, 2)), None
        dyaw, cyaw, toward = (rnd.uniform(-180, 180) for _ in range(3))
        u, v = knee._unit(toward), knee._unit(toward + 90.0)
        cpos = (dpos[0] + u[0] * rnd.uniform(0, 0.2), dpos[1] + u[1] * rnd.uniform(0, 0.2))
        args = (desk, dpos, dyaw, chair, cpos, cyaw, rnd.uniform(-0.1, 0.05), rnd.uniform(0.06, 0.15),
                rnd.uniform(0.02, 0.1), u, v, rnd.uniform(-0.3, 0.3), rnd.uniform(-0.05, 0.05))
        got = knee._clear(*args)
        assert got == _clear_as_before(*args)
        agree[got] += 1
    assert min(agree.values()) >= 40  # both answers are tried
