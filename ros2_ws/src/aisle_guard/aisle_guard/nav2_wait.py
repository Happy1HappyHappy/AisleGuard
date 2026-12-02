"""Wait for Nav2 to come up, step by step, without blocking cancel (no ROS imports).

BasicNavigator.waitUntilNav2Active() blocks with no timeout: it waits forever for a
service and for each state query, so a run that is cancelled (or a Nav2 that never
activates, e.g. AMCL without odometry) hangs the patrol in "starting". Here each step is
a cheap, non-blocking check that the caller polls between short spins, so cancel is seen
within one poll and a stuck step ends the run with a message naming it.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable, Optional, Sequence


@dataclass(frozen=True)
class WaitStep:
    name: str                    # shown while waiting, e.g. "AMCL to have a pose"
    ready: Callable[[], bool]    # non-blocking; True once this step is done
    hint: str = ''               # why it may be stuck, added to the timeout message


class Nav2NotReady(Exception):
    """A step did not become ready within the timeout."""

    def __init__(self, step: WaitStep, timeout_s: float):
        message = f'Nav2 not ready after {timeout_s:.0f} s: waiting for {step.name}'
        if step.hint:
            message += f' ({step.hint})'
        super().__init__(message)
        self.step = step


def wait_for_steps(steps: Sequence[WaitStep], *, timeout_s: float,
                   check_cancel: Callable[[], None], poll: Callable[[], None],
                   on_step: Optional[Callable[[WaitStep], None]] = None,
                   now: Callable[[], float] = time.monotonic) -> None:
    """Pass every step in order within `timeout_s` seconds in total.

    `check_cancel` raises to abort (it is called before every check), `poll` does one
    short unit of work between checks (spin the node for ~0.1 s), and `on_step` is told
    each time a new step starts waiting (not called for steps that are ready at once).
    """
    deadline = now() + max(0.0, timeout_s)
    for step in steps:
        announced = False
        while True:
            check_cancel()
            if step.ready():
                break
            if now() >= deadline:
                raise Nav2NotReady(step, timeout_s)
            if not announced and on_step is not None:
                on_step(step)
                announced = True
            poll()
