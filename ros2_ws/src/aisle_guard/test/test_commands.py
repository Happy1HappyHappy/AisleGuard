import json
import math

import pytest

from aisle_guard.commands import parse_start_command, predock_pose, status_message

START = {
    'cmd': 'start',
    'run_id': 12,
    'mode': 'patrol',
    'map_id': 1,
    'backend_url': 'http://192.168.1.10:8000',
    'dock_pose': {'x': 0.0, 'y': 0.0, 'yaw': 0.0},
    'checkpoints': [
        {'id': 4, 'order': 1, 'pose': {'x': 2.0, 'y': 0.0, 'yaw': 0.0},
         'area': {'id': 6, 'name': 'Exit B', 'polygon': [[2.5, -0.5], [3.0, -0.5], [3.0, 0.5]]}},
        {'id': 3, 'order': 0, 'pose': {'x': 1.2, 'y': -0.4, 'yaw': 1.57},
         'area': {'id': 5, 'name': 'Exit A',
                  'polygon': [[1.0, 0.5], [2.0, 0.5], [2.0, 1.2], [1.0, 1.2]],
                  'margin': 0.12}},
    ],
}


def test_parse_start_command_sorts_and_fills_defaults():
    ctx = parse_start_command(json.loads(json.dumps(START)), default_margin=0.15)
    assert ctx.run_id == 12 and ctx.mode == 'patrol' and ctx.total == 2
    assert [c['id'] for c in ctx.checkpoints] == [3, 4]
    assert ctx.checkpoints[1]['area']['margin'] == 0.15
    assert ctx.backend_url == 'http://192.168.1.10:8000'
    assert ctx.dock_pose == {'x': 0.0, 'y': 0.0, 'yaw': 0.0}


@pytest.mark.parametrize('bad', [
    {'run_id': 1, 'mode': 'dance', 'checkpoints': []},
    {'run_id': 1, 'checkpoints': [{'id': 1, 'pose': {'x': 0, 'y': 0},
                                   'area': {'id': 1, 'polygon': [[0, 0], [1, 1]]}}]},
    {'mode': 'patrol'},
])
def test_parse_start_command_rejects_bad_input(bad):
    with pytest.raises((ValueError, KeyError, TypeError)):
        parse_start_command(bad)


def test_status_message_matches_contract():
    ctx = parse_start_command(START)
    ctx.index, ctx.checkpoint_id = 0, 3
    msg = status_message(ctx, 'observing', result='clear', detail={'lidar_points': 0},
                         stamp=1.0)
    assert set(msg) == {'run_id', 'state', 'checkpoint_id', 'index', 'total', 'result',
                        'detail', 'message', 'stamp'}
    assert msg['checkpoint_id'] == 3 and msg['total'] == 2
    end = status_message(ctx, 'done', detail={'docked': True}, at_checkpoint=False)
    assert end['checkpoint_id'] is None and end['index'] is None
    with pytest.raises(ValueError):
        status_message(ctx, 'flying')


def test_predock_pose_is_in_front_of_the_dock():
    pre = predock_pose({'x': 1.0, 'y': 2.0, 'yaw': math.pi / 2}, 0.6)
    assert pre['x'] == pytest.approx(1.0)
    assert pre['y'] == pytest.approx(1.4)
    assert pre['yaw'] == pytest.approx(math.pi / 2)
