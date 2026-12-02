"""Obstacle-aware patrol route (GET /api/maps/{id}/route)."""

import numpy as np
from shapely.geometry import LineString

from app.viewing_pose import ViewingParams, route_legs
from conftest import make_grid
from test_api import DOCK, EXIT_AREA, SIDE_AREA, setup, upload_map  # noqa: F401

R = ViewingParams().robot_radius


def sampled(points, step=0.02):
    line = LineString(points)
    n = max(2, int(line.length / step))
    return np.array([[p.x, p.y] for p in (line.interpolate(i / n, normalized=True) for i in range(n + 1))])


def test_route_goes_around_a_wall():
    # Room x -1..7, y -1..5 with a wall at x 3.0..3.2 from the bottom up to y 3.4.
    grid = make_grid([(3.0, -1.0, 3.2, 3.4)])
    (points, length), = route_legs(grid, np.array([[1.0, 0.0], [5.0, 0.0]]), R)
    assert length is not None and length > 6.0       # the straight line would be 4 m
    path = sampled(points)
    assert path[:, 1].max() > 3.4                     # through the gap above the wall
    # Never through the wall, and keeps the robot's radius off it (one cell of slack).
    assert not grid.blocked_at(path).any()
    assert grid.clearance_at(path).min() >= R - grid.resolution


def test_route_keeps_off_walls_when_there_is_room():
    grid = make_grid([])
    (points, _), = route_legs(grid, np.array([[0.0, -0.5], [6.0, -0.5]]), R)
    # Start and end hug the bottom wall, but the middle moves out toward the inflation distance.
    middle = sampled(points)[len(sampled(points)) // 2]
    assert grid.clearance_at(middle[None])[0] > 0.35


def test_unreachable_leg_is_straight_and_flagged():
    grid = make_grid([(4.0, 1.0, 6.0, 1.1), (4.0, 3.0, 6.0, 3.1), (4.0, 1.0, 4.1, 3.1), (5.9, 1.0, 6.0, 3.1)])
    legs = route_legs(grid, np.array([[1.0, 2.0], [5.0, 2.0], [1.0, 0.0]]), R)
    assert legs[0] == ([[1.0, 2.0], [5.0, 2.0]], None)
    assert legs[1][1] is None  # out of the closed box is just as impossible


def test_route_api_follows_patrol_order(setup):  # noqa: F811
    client, _, _ = setup
    meta = upload_map(client)
    base = f"/api/maps/{meta['id']}"
    assert client.get(f"{base}/route").json()["legs"] == []
    for name, poly in (("Exit A", EXIT_AREA), ("Side door", SIDE_AREA)):
        client.post(f"{base}/areas", json={"name": name, "polygon": poly})
    client.put(f"{base}/dock_pose", json=DOCK)
    cps = client.get(f"{base}/checkpoints").json()
    route = client.get(f"{base}/route").json()
    legs = route["legs"]
    assert [l["from_checkpoint"] for l in legs] == [None, cps[0]["id"], cps[1]["id"]]
    assert [l["to_checkpoint"] for l in legs] == [cps[0]["id"], cps[1]["id"], None]
    assert all(l["reachable"] for l in legs)
    assert legs[0]["points"][0] == [DOCK["x"], DOCK["y"]] and legs[-1]["points"][-1] == [DOCK["x"], DOCK["y"]]
    assert route["total_m"] == round(sum(l["length_m"] for l in legs), 2)
    # Reordering changes the route; asking again gives the same answer (cached).
    client.put(f"{base}/checkpoint_order", json={"ids": [cps[1]["id"], cps[0]["id"]]})
    again = client.get(f"{base}/route").json()
    assert again["legs"][0]["to_checkpoint"] == cps[1]["id"]
    assert client.get(f"{base}/route").json() == again
    assert client.get("/api/maps/999/route").status_code == 404
