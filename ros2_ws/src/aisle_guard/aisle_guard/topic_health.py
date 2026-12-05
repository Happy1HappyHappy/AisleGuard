"""Topic / link health for the patrol log. No ROS imports.

patrol_node records every message it receives here and, at fixed points of a run
(before driving, before and after the photo, every few seconds while driving), logs one
line per check: the rate and age of each topic, the age of the latest TF, how many bytes
per second the network interface receives, and the laptop's load. That line shows
whether the robot stopped sending (/odom, /tf), the link is full (rx MB/s), or the laptop
is busy (load) when Nav2 falls behind.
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


def health_line(phase: str, topics: List[Tuple[TopicExpectation, TopicStats]],
                tf_ages: Dict[str, Optional[float]], tf_max_age: float,
                net: Optional[Tuple[float, float]], iface: str, net_warn_bps: float,
                load: Optional[float], load_warn: float,
                extra: Optional[List[str]] = None) -> Tuple[str, List[str]]:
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
    line = f'health [{phase}] ' + ' '.join(parts)
    if problems:
        line += ' | PROBLEMS: ' + '; '.join(problems)
    return line, problems


def cpu_count() -> int:
    return os.cpu_count() or 1
