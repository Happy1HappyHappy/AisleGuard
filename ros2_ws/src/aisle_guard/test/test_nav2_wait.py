"""nav2_wait.wait_for_steps with a fake clock (no ROS)."""

import pytest

from aisle_guard.nav2_wait import Nav2NotReady, WaitStep, wait_for_steps


class Clock:
    def __init__(self):
        self.t = 0.0

    def now(self):
        return self.t

    def poll(self):
        self.t += 0.1


class Cancelled(Exception):
    pass


def never_cancelled():
    pass


def ready_after(clock, t):
    return lambda: clock.t >= t - 1e-9


def test_steps_pass_in_order_and_each_waiting_step_is_announced():
    clock = Clock()
    seen = []
    steps = [WaitStep('amcl active', lambda: True),
             WaitStep('amcl pose', ready_after(clock, 1.0)),
             WaitStep('bt_navigator active', ready_after(clock, 2.5))]
    wait_for_steps(steps, timeout_s=10, check_cancel=never_cancelled, poll=clock.poll,
                   on_step=lambda s: seen.append((s.name, round(clock.t, 1))), now=clock.now)
    assert seen == [('amcl pose', 0.0), ('bt_navigator active', 1.0)]
    assert clock.t == pytest.approx(2.5)


def test_timeout_names_the_stuck_step_and_its_hint():
    clock = Clock()
    steps = [WaitStep('amcl active', lambda: True),
             WaitStep('AMCL to have a pose', lambda: False, hint='check /odom')]
    with pytest.raises(Nav2NotReady) as err:
        wait_for_steps(steps, timeout_s=3, check_cancel=never_cancelled, poll=clock.poll,
                       now=clock.now)
    assert err.value.step.name == 'AMCL to have a pose'
    assert 'after 3 s' in str(err.value) and 'check /odom' in str(err.value)
    assert clock.t == pytest.approx(3.0)


def test_timeout_is_shared_by_all_steps():
    clock = Clock()
    steps = [WaitStep('a', ready_after(clock, 2.0)), WaitStep('b', ready_after(clock, 4.0))]
    with pytest.raises(Nav2NotReady) as err:
        wait_for_steps(steps, timeout_s=3, check_cancel=never_cancelled, poll=clock.poll,
                       now=clock.now)
    assert err.value.step.name == 'b'


def test_cancel_is_seen_within_one_poll_even_when_nothing_is_ready():
    clock = Clock()

    def check_cancel():
        if clock.t >= 1.0 - 1e-9:
            raise Cancelled()

    with pytest.raises(Cancelled):
        wait_for_steps([WaitStep('never', lambda: False)], timeout_s=90,
                       check_cancel=check_cancel, poll=clock.poll, now=clock.now)
    assert clock.t == pytest.approx(1.0)


def test_cancel_wins_over_a_ready_step():
    calls = []

    def check_cancel():
        raise Cancelled()

    with pytest.raises(Cancelled):
        wait_for_steps([WaitStep('ready', lambda: calls.append(1) or True)], timeout_s=5,
                       check_cancel=check_cancel, poll=lambda: None)
    assert calls == []


def test_all_ready_returns_without_polling():
    polls = []
    wait_for_steps([WaitStep('a', lambda: True), WaitStep('b', lambda: True)], timeout_s=0,
                   check_cancel=never_cancelled, poll=lambda: polls.append(1))
    assert polls == []
