"""topic_health with a fake clock and fake /proc files (no ROS)."""

import pytest

from aisle_guard.topic_health import (NetRate, TopicExpectation, TopicMonitor, TopicStats,
                                      default_iface, health_line, judge, load_average,
                                      read_iface_bytes)

PROC_NET_DEV = """Inter-|   Receive                                                |  Transmit
 face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets errs drop fifo colls carrier compressed
    lo: 5000 10 0 0 0 0 0 0 5000 10 0 0 0 0 0 0
  eno1: 100 1 0 0 0 0 0 0 200 2 0 0 0 0 0 0
 wlo1: {rx} 900 0 0 0 0 0 0 {tx} 800 0 0 0 0 0 0
"""
PROC_WIRELESS = """Inter-| sta-|   Quality        |   Discarded packets               | Missed | WE
 face | tus | link level noise |  nwid  crypt   frag  retry   misc | beacon | 22
 wlo1: 0000   60.  -50.  -256        0      0      0      0      0        0
"""


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def test_rate_and_age_over_the_window():
    clock = Clock()
    m = TopicMonitor(window_s=5.0, clock=clock)
    for _ in range(50):          # 10 Hz for 5 s
        m.tick('scan')
        clock.t += 0.1
    s = m.stats('scan')
    assert s.hz == pytest.approx(10.0, abs=0.3)
    assert s.age == pytest.approx(0.1)
    clock.t += 10.0              # then silence
    s = m.stats('scan')
    assert s.count == 0 and s.hz == 0.0 and s.age == pytest.approx(10.1)
    assert m.stats('odom').age is None


def test_judge():
    assert judge(TopicExpectation('dock_status'), TopicStats(0, 0.0, None)) is None
    assert 'nothing' in judge(TopicExpectation('odom', 5.0), TopicStats(0, 0.0, None))
    assert '2.0 Hz' in judge(TopicExpectation('odom', 5.0), TopicStats(10, 2.0, 0.1))
    assert judge(TopicExpectation('odom', 5.0), TopicStats(100, 20.0, 0.05)) is None
    assert 'ago' in judge(TopicExpectation('scan', 0.0, 1.0), TopicStats(0, 0.0, 3.0))


def test_proc_net_dev(tmp_path):
    dev = tmp_path / 'dev'
    dev.write_text(PROC_NET_DEV.format(rx=1000, tx=50))
    wl = tmp_path / 'wireless'
    wl.write_text(PROC_WIRELESS)
    assert read_iface_bytes('wlo1', str(dev)) == (1000, 50)
    assert read_iface_bytes('nope', str(dev)) is None
    assert default_iface(str(dev), str(wl)) == 'wlo1'
    assert default_iface(str(dev), str(tmp_path / 'missing')) == 'wlo1'  # busiest non-lo

    clock = Clock()
    net = NetRate('wlo1', str(dev), clock=clock)
    net.sample()
    assert net.rate(5.0) is None
    for i in range(1, 11):       # 7 MB/s in, 0.1 MB/s out
        clock.t += 1.0
        dev.write_text(PROC_NET_DEV.format(rx=1000 + i * 7_000_000, tx=50 + i * 100_000))
        net.sample()
    rx, tx = net.rate(5.0)
    assert rx == pytest.approx(7e6) and tx == pytest.approx(1e5)


def test_load_average(tmp_path):
    f = tmp_path / 'loadavg'
    f.write_text('1.25 0.80 0.50 2/300 1234\n')
    assert load_average(str(f)) == 1.25
    assert load_average(str(tmp_path / 'missing')) is None


def test_health_line_lists_problems():
    topics = [(TopicExpectation('scan', 3.0), TopicStats(35, 7.0, 0.1)),
              (TopicExpectation('odom', 5.0), TopicStats(0, 0.0, 12.0))]
    line, problems = health_line('after-photo cp=3', topics,
                                 {'odom->base_link': 1.4, 'map->odom': None}, 0.5,
                                 (6.8e6, 1e5), 'wlo1', 3e6, 1.0, 8.0, ['cameras=off'])
    assert line.startswith('health [after-photo cp=3] scan=7.0Hz/0.1s odom=0.0Hz/12.0s')
    assert 'wlo1 rx=6.80MB/s' in line and 'cameras=off' in line
    assert problems == ['odom: 0.0 Hz (< 5)', 'tf odom->base_link: latest is 1.40 s old',
                        'tf map->odom: no transform', 'wlo1 receiving 6.8 MB/s']

    line, problems = health_line('before-drive', topics[:1], {'odom->base_link': 0.05}, 0.5,
                                 (2e4, 1e4), 'wlo1', 3e6, 0.5, 8.0)
    assert problems == [] and 'PROBLEMS' not in line


def test_reversing_into_the_backup_limit_is_reported():
    from aisle_guard.topic_health import Samples, displacement, motion_parts, summarize_cmd
    clock = Clock()
    cmd, pose, hazards = Samples(5.0, clock), Samples(5.0, clock), Samples(5.0, clock)
    for i in range(50):              # 5 s of "back up at 0.2 m/s" while standing still
        cmd.add((-0.2, 0.1))
        hazards.add('BACKUP_LIMIT')
        if i % 10 == 0:
            pose.add((0.36, -0.71))
        clock.t += 0.1
    pose.add((0.37, -0.71))
    s = summarize_cmd(cmd.values())
    assert s.mean_vx == pytest.approx(-0.2) and s.reverse_share == 1.0
    moved = displacement(pose.values())
    assert moved[0] == pytest.approx(0.01) and moved[1] >= 4.0
    parts, problems = motion_parts(hazards.values(), s, moved)
    assert parts[0] == 'hazards=BACKUP_LIMIT:50'
    assert 'reverse=100%' in parts[1] and parts[2].startswith('moved=0.01m/')
    assert problems[0].startswith('hazard BACKUP_LIMIT x50')
    assert problems[1].startswith('commanded vx -0.20 m/s but moved 0.01 m')

    clock.t += 10.0                  # old samples leave the window
    assert summarize_cmd(cmd.values()) is None and displacement(pose.values()) is None


def test_moving_robot_and_ir_proximity_are_not_problems():
    from aisle_guard.topic_health import motion_parts, CmdSummary
    parts, problems = motion_parts([(0.0, 'OBJECT_PROXIMITY')], CmdSummary(100, 0.25, 0.0, 0.3),
                                   (1.2, 5.0))
    assert problems == [] and parts[0] == 'hazards=OBJECT_PROXIMITY:1'
