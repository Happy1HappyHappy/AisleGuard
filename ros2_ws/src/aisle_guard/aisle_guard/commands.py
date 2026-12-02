"""Parsing of /patrol/command and building of /patrol/status messages. No ROS imports.

See docs/interfaces.md §1.1 and §1.2.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

RUN_STATES = ('starting', 'undocking', 'navigating', 'observing', 'returning', 'docking',
              'done', 'failed', 'cancelled')
TERMINAL_STATES = ('done', 'failed', 'cancelled')
PATROL_RESULTS = ('clear', 'obstructed', 'unreachable', 'error')
SETUP_RESULTS = ('captured', 'unreachable', 'error')


@dataclass
class RunContext:
    run_id: int
    mode: str
    dock_pose: Optional[Dict[str, float]]
    checkpoints: List[Dict[str, Any]]
    backend_url: Optional[str] = None
    cancel: threading.Event = field(default_factory=threading.Event)
    index: Optional[int] = None
    checkpoint_id: Optional[int] = None
    # Result of the dock check before undocking (dock_check.DockCheckResult.as_detail()).
    dock_check: Optional[Dict[str, Any]] = None
    # False while the robot is still on the dock it started on (or has not moved at all):
    # a cancel then leaves it where it is instead of "returning" to the dock.
    away_from_dock: bool = False

    @property
    def total(self) -> int:
        return len(self.checkpoints)


def _parse_pose(obj: Any, what: str) -> Dict[str, float]:
    if not isinstance(obj, dict):
        raise ValueError(f'{what} must be an object with x, y, yaw')
    return {'x': float(obj['x']), 'y': float(obj['y']), 'yaw': float(obj.get('yaw', 0.0))}


def parse_start_command(cmd: Dict[str, Any], default_margin: float = 0.12) -> RunContext:
    """Validate a start command. Raises ValueError, KeyError or TypeError if invalid."""
    if cmd.get('cmd') not in (None, 'start'):
        raise ValueError('not a start command')
    run_id = int(cmd['run_id'])
    mode = str(cmd.get('mode', 'patrol'))
    if mode not in ('patrol', 'setup'):
        raise ValueError(f'unknown mode {mode!r}')
    dock = cmd.get('dock_pose')
    dock_pose = _parse_pose(dock, 'dock_pose') if dock is not None else None
    raw = cmd.get('checkpoints') or []
    if not isinstance(raw, list):
        raise ValueError('checkpoints must be a list')
    checkpoints = []
    for i, cp in enumerate(raw):
        area = cp['area']
        polygon = [[float(pt[0]), float(pt[1])] for pt in area['polygon']]
        if len(polygon) < 3:
            raise ValueError(f'checkpoint {cp.get("id")} has a polygon with < 3 vertices')
        checkpoints.append({
            'id': int(cp['id']),
            'order': int(cp.get('order', i)),
            'pose': _parse_pose(cp['pose'], 'checkpoint pose'),
            'area': {
                'id': int(area['id']),
                'name': str(area.get('name', '')),
                'polygon': polygon,
                'margin': float(area.get('margin', default_margin)),
            },
        })
    checkpoints.sort(key=lambda c: c['order'])
    return RunContext(run_id=run_id, mode=mode, dock_pose=dock_pose, checkpoints=checkpoints,
                      backend_url=cmd.get('backend_url') or None)


def status_message(ctx: RunContext, state: str, result: Optional[str] = None,
                   detail: Optional[Dict[str, Any]] = None, message: str = '',
                   at_checkpoint: bool = True, stamp: Optional[float] = None
                   ) -> Dict[str, Any]:
    """Build the §1.2 status document."""
    if state not in RUN_STATES:
        raise ValueError(f'unknown state {state!r}')
    return {
        'run_id': ctx.run_id,
        'state': state,
        'checkpoint_id': ctx.checkpoint_id if at_checkpoint else None,
        'index': ctx.index if at_checkpoint else None,
        'total': ctx.total,
        'result': result,
        'detail': detail or {},
        'message': message,
        'stamp': time.time() if stamp is None else stamp,
    }


def predock_pose(dock_pose: Dict[str, float], distance: float) -> Dict[str, float]:
    """Pose `distance` m in front of the dock, facing it (dock_pose faces the dock)."""
    import math
    yaw = float(dock_pose['yaw'])
    return {'x': float(dock_pose['x']) - distance * math.cos(yaw),
            'y': float(dock_pose['y']) - distance * math.sin(yaw),
            'yaw': yaw}
