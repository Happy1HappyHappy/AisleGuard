"""Topic / link health for the patrol log. No ROS imports.

patrol_node records every message it receives here and, at fixed points of a run
(before driving, before and after the photo, every few seconds while driving), logs one
line per check: the rate and age of each topic, the age of the latest TF, how many bytes
per second the network interface receives, and the laptop's load. That line shows
whether the robot stopped sending (/odom, /tf), the link is full (rx MB/s), or the laptop
is busy (load) when Nav2 falls behind. It also compares the commanded velocity (/cmd_vel)
with how far the robot really moved, and lists the Create 3 hazards (/hazard_detection),
e.g. BACKUP_LIMIT when the base refuses to drive further backward.
"""
from __future__ import annotations

import os
import threading
from collections import deque
from dataclasses import dataclass
from typing import Callable, Deque, Dict, List, Optional, Tuple


@dataclass
class TopicStats:
    count: int              # messages received in the window
    hz: float               # count / window
    age: Optional[float]    # s since the last message; None if never received


class TopicMonitor:
    """Arrival times per topic name, over a sliding window."""

    def __init__(self, window_s: float = 5.0, clock: Optional[Callable[[], float]] = None):
        import time
        self.window_s = float(window_s)
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._arrivals: Dict[str, Deque[float]] = {}
        self._last: Dict[str, float] = {}

    def tick(self, name: str) -> None:
        now = self._clock()
        with self._lock:
            q = self._arrivals.setdefault(name, deque())
            q.append(now)
            self._last[name] = now
            self._trim(q, now)

    def _trim(self, q: Deque[float], now: float) -> None:
        while q and now - q[0] > self.window_s:
            q.popleft()

    def stats(self, name: str) -> TopicStats:
        now = self._clock()
        with self._lock:
            q = self._arrivals.get(name)
            if q is not None:
                self._trim(q, now)
            count = len(q) if q else 0
            last = self._last.get(name)
        return TopicStats(count, count / self.window_s if self.window_s > 0 else 0.0,
                          None if last is None else now - last)


class NetRate:
    """Receive / transmit bytes per second of one interface, from /proc/net/dev."""

    def __init__(self, iface: str = '', proc_path: str = '/proc/net/dev',
                 clock: Optional[Callable[[], float]] = None):
        import time
        self._clock = clock or time.monotonic
        self._proc = proc_path
        self.iface = iface or default_iface(proc_path)
        self._lock = threading.Lock()
        self._samples: Deque[Tuple[float, int, int]] = deque(maxlen=120)

    def sample(self) -> None:
        """Call about once a second (a timer)."""
        counters = read_iface_bytes(self.iface, self._proc) if self.iface else None
        if counters is None:
            return
        with self._lock:
            self._samples.append((self._clock(), counters[0], counters[1]))

    def rate(self, window_s: float) -> Optional[Tuple[float, float]]:
        """(rx, tx) bytes/s over about the last `window_s`; None with < 2 samples."""
        with self._lock:
            samples = list(self._samples)
        if len(samples) < 2:
            return None
        t1, rx1, tx1 = samples[-1]
        first = samples[0]
        for s in samples:
            if t1 - s[0] <= window_s:
                first = s
                break
        t0, rx0, tx0 = first
        if t1 - t0 <= 0:
            return None
        return (max(0, rx1 - rx0) / (t1 - t0), max(0, tx1 - tx0) / (t1 - t0))


def read_iface_bytes(iface: str, proc_path: str = '/proc/net/dev') -> Optional[Tuple[int, int]]:
    """(rx bytes, tx bytes) of `iface`, or None if it is not there."""
    try:
        with open(proc_path) as f:
            lines = f.readlines()
    except OSError:
        return None
    for line in lines[2:]:
        name, _, rest = line.partition(':')
        if name.strip() == iface:
            fields = rest.split()
            if len(fields) >= 9:
                return int(fields[0]), int(fields[8])
    return None


def default_iface(proc_path: str = '/proc/net/dev',
                  wireless_path: str = '/proc/net/wireless') -> str:
    """The first wireless interface, else the busiest non-loopback one, else ''."""
    try:
        with open(wireless_path) as f:
            for line in f.readlines()[2:]:
                name = line.partition(':')[0].strip()
                if name:
                    return name
    except OSError:
        pass
    best, best_rx = '', -1
    try:
        with open(proc_path) as f:
            lines = f.readlines()[2:]
    except OSError:
        return ''
    for line in lines:
        name, _, rest = line.partition(':')
        name = name.strip()
        fields = rest.split()
        if not name or name == 'lo' or not fields:
            continue
        rx = int(fields[0])
        if rx > best_rx:
            best, best_rx = name, rx
    return best


def load_average(path: str = '/proc/loadavg') -> Optional[float]:
    """1-minute load average, or None."""
    try:
        with open(path) as f:
            return float(f.read().split()[0])
    except (OSError, ValueError, IndexError):
        return None


@dataclass
class TopicExpectation:
    """How to judge one topic in the health line."""
    name: str               # short label in the log
    min_hz: float = 0.0     # warn below this rate (0: only report)
    max_age: float = 0.0    # warn when the last message is older (0: only report)


def format_topic(label: str, s: TopicStats) -> str:
    if s.age is None:
        return f'{label}=never'
    return f'{label}={s.hz:.1f}Hz/{s.age:.1f}s'


def judge(exp: TopicExpectation, s: TopicStats) -> Optional[str]:
    """A short problem description, or None if the topic looks healthy."""
    if exp.min_hz <= 0 and exp.max_age <= 0:
        return None
    if s.age is None:
        return f'{exp.name}: nothing received'
    if exp.max_age > 0 and s.age > exp.max_age:
        return f'{exp.name}: last message {s.age:.1f} s ago'
    if exp.min_hz > 0 and s.hz < exp.min_hz:
        return f'{exp.name}: {s.hz:.1f} Hz (< {exp.min_hz:g})'
    return None


class Samples:
    """Timestamped values over a sliding window (cmd_vel, robot pose, hazards)."""

    def __init__(self, window_s: float = 5.0, clock: Optional[Callable[[], float]] = None,
                 maxlen: int = 5000):
        import time
        self.window_s = float(window_s)
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._q: Deque[Tuple[float, object]] = deque(maxlen=maxlen)

    def add(self, value: object) -> None:
        with self._lock:
            self._q.append((self._clock(), value))

    def values(self) -> List[Tuple[float, object]]:
        now = self._clock()
        with self._lock:
            while self._q and now - self._q[0][0] > self.window_s:
                self._q.popleft()
            return list(self._q)


# irobot_create_msgs/HazardDetection.type
HAZARD_NAMES = {0: 'BACKUP_LIMIT', 1: 'BUMP', 2: 'CLIFF', 3: 'STALL', 4: 'WHEEL_DROP',
                5: 'OBJECT_PROXIMITY'}
# Hazards that stop the Create 3 from driving (OBJECT_PROXIMITY is only the IR sensors).
HAZARD_EFFECT = {
    'BACKUP_LIMIT': 'the Create 3 refuses to drive further backward',
    'BUMP': 'bumper pressed',
    'CLIFF': 'cliff sensor triggered',
    'STALL': 'wheels stalled',
    'WHEEL_DROP': 'a wheel dropped',
}


@dataclass
class CmdSummary:
    count: int
    mean_vx: float          # m/s
    reverse_share: float    # share of commands with vx < -0.01
    max_abs_wz: float       # rad/s


def summarize_cmd(samples: List[Tuple[float, object]]) -> Optional[CmdSummary]:
    """Samples of (vx, wz) -> summary; None if no commands."""
    if not samples:
        return None
    vx = [float(v[0]) for _, v in samples]
    wz = [abs(float(v[1])) for _, v in samples]
    return CmdSummary(len(vx), sum(vx) / len(vx), sum(1 for v in vx if v < -0.01) / len(vx),
                      max(wz))


def displacement(samples: List[Tuple[float, object]]) -> Optional[Tuple[float, float]]:
    """Samples of (x, y, ...) -> (straight-line distance first -> last, seconds spanned)."""
    if len(samples) < 2:
        return None
    (t0, p0), (t1, p1) = samples[0], samples[-1]
    return ((p1[0] - p0[0]) ** 2 + (p1[1] - p0[1]) ** 2) ** 0.5, t1 - t0


def motion_parts(hazards: List[Tuple[float, object]], cmd: Optional[CmdSummary],
                 moved: Optional[Tuple[float, float]], min_cmd_vx: float = 0.05,
                 min_moved: float = 0.10) -> Tuple[List[str], List[str]]:
    """Log fields and problems for hazards, commanded velocity and actual motion."""
    parts: List[str] = []
    problems: List[str] = []
    counts: Dict[str, int] = {}
    for _, name in hazards:
        counts[str(name)] = counts.get(str(name), 0) + 1
    if counts:
        parts.append('hazards=' + ','.join(f'{k}:{v}' for k, v in sorted(counts.items())))
        for name, n in sorted(counts.items()):
            if name in HAZARD_EFFECT:
                problems.append(f'hazard {name} x{n} ({HAZARD_EFFECT[name]})')
    if cmd is not None:
        parts.append(f'cmd_vel vx={cmd.mean_vx:+.2f} reverse={cmd.reverse_share:.0%} '
                     f'wz<={cmd.max_abs_wz:.2f}')
    if moved is not None:
        parts.append(f'moved={moved[0]:.2f}m/{moved[1]:.0f}s')
        if (cmd is not None and abs(cmd.mean_vx) >= min_cmd_vx and moved[0] < min_moved
                and moved[1] >= 2.0):
            problems.append(f'commanded vx {cmd.mean_vx:+.2f} m/s but moved {moved[0]:.2f} m '
                            f'in {moved[1]:.0f} s')
    return parts, problems


def health_line(phase: str, topics: List[Tuple[TopicExpectation, TopicStats]],
                tf_ages: Dict[str, Optional[float]], tf_max_age: float,
                net: Optional[Tuple[float, float]], iface: str, net_warn_bps: float,
                load: Optional[float], load_warn: float,
                extra: Optional[List[str]] = None,
                extra_problems: Optional[List[str]] = None) -> Tuple[str, List[str]]:
    """The log line and the list of problems found (empty: healthy)."""
    parts = [format_topic(exp.name, s) for exp, s in topics]
    problems = [p for p in (judge(exp, s) for exp, s in topics) if p]
    for name, age in tf_ages.items():
        if age is None:
            parts.append(f'tf[{name}]=none')
            problems.append(f'tf {name}: no transform')
        else:
            parts.append(f'tf[{name}]={age:.2f}s')
            if tf_max_age > 0 and age > tf_max_age:
                problems.append(f'tf {name}: latest is {age:.2f} s old')
    if net is not None:
        parts.append(f'{iface or "net"} rx={net[0] / 1e6:.2f}MB/s tx={net[1] / 1e6:.2f}MB/s')
        if net_warn_bps > 0 and net[0] > net_warn_bps:
            problems.append(f'{iface or "net"} receiving {net[0] / 1e6:.1f} MB/s')
    if load is not None:
        parts.append(f'load={load:.2f}')
        if load_warn > 0 and load > load_warn:
            problems.append(f'load {load:.1f} (> {load_warn:g})')
    if extra:
        parts.extend(extra)
    if extra_problems:
        problems.extend(extra_problems)
    line = f'health [{phase}] ' + ' '.join(parts)
    if problems:
        line += ' | PROBLEMS: ' + '; '.join(problems)
    return line, problems


def cpu_count() -> int:
    return os.cpu_count() or 1
