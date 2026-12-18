"""Read-only robot status for the screen.

Stage 2-3: the screen listens on I3 (robot status, policy switches, commander heartbeats) and never publishes.
Stage 4: this source is replaced by I8 (operator screen <-> behavior manager); the snapshot keeps its shape.

Every value carries its age, so the screen can tell "link lost" from a robot that is standing still
(system-architecture.md ch.9: stale state must not look current).
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

from humanoid_interfaces import ros2

STREAM_GAP = 5  # a heartbeat counter may skip this many values and still belong to the same commander


@dataclass
class _Stream:
    last: int
    t: float


class CommanderTracker:
    """Counts the commanders sending heartbeats on the link.

    Each gateway numbers its heartbeats 0, 1, 2, ... Two gateways on one robot show up as two interleaved counter
    sequences. One robot should have one commander at a time (the screen's chat and another LLM client session must not
    both drive it), so the screen warns when it sees more than one.
    """

    def __init__(self, window: float):
        self.window = window
        self._streams: list[_Stream] = []

    def heartbeat(self, counter: int, t: float) -> None:
        self._expire(t)
        for s in self._streams:
            if s.last < counter <= s.last + STREAM_GAP:
                s.last, s.t = counter, t
                return
        self._streams.append(_Stream(counter, t))

    def count(self, t: float) -> int:
        self._expire(t)
        return len(self._streams)

    def _expire(self, t: float) -> None:
        self._streams = [s for s in self._streams if t - s.t <= self.window]


def _enum(table: dict, v: int) -> str:
    e = table.get(v)
    return e.value if e is not None else f"unknown({v})"


def robot_dict(st: ros2.RobotStatus) -> dict:
    return {
        "mode": _enum(ros2.MODE_OF, st.mode),
        "policy": _enum(ros2.REQUEST_OF, st.policy) if st.policy else "none",
        "stop_level": _enum(ros2.STOP_OF, st.stop_level),
        "switching": bool(st.switching),
        "fallen": bool(st.fallen),
        "pose_settled": bool(st.pose_settled),
        "watchdog_tripped": bool(st.watchdog_tripped),
        "cmd": [st.cmd_vx, st.cmd_vy, st.cmd_wz],
        "meas": [st.meas_vx, st.meas_vy, st.meas_wz],
        "battery_soc": st.battery_soc if st.battery_soc >= 0 else None,
        "seq": st.seq,
        "last_command_seq": st.last_command_seq,
        "version": f"{st.major}.{st.minor}",
    }


class StatusView:
    """What the screen shows. Fed by the link source (threads) and read by the web server (event loop)."""

    def __init__(self, robot_kind: str, connect: Optional[str], stale_after: float, commander_window: float,
                 clock: Callable[[], float] = time.monotonic):
        self.robot_kind, self.connect = robot_kind, connect
        self.stale_after = stale_after
        self.clock = clock
        self._lock = threading.Lock()
        self._robot: Optional[dict] = None
        self._robot_t: Optional[float] = None
        self._switch: Optional[tuple[str, float]] = None
        self._commanders = CommanderTracker(commander_window)

    def on_status(self, st: ros2.RobotStatus) -> None:
        d = robot_dict(st)
        with self._lock:
            self._robot, self._robot_t = d, self.clock()

    def on_switched(self, msg: ros2.PolicySwitched) -> None:
        with self._lock:
            self._switch = (_enum(ros2.REQUEST_OF, msg.policy), self.clock())

    def on_heartbeat(self, hb: ros2.Heartbeat) -> None:
        with self._lock:
            self._commanders.heartbeat(int(hb.counter), self.clock())

    def snapshot(self) -> dict:
        now = self.clock()
        with self._lock:
            age = None if self._robot_t is None else now - self._robot_t
            if self.robot_kind != "zenoh":
                link = "none"
            elif age is None:
                link = "never"
            else:
                link = "ok" if age <= self.stale_after else "lost"
            return {
                "robot_kind": self.robot_kind,
                "connect": self.connect,
                "link": link,
                "age": age,
                "robot": self._robot,
                "commanders": self._commanders.count(now),
                "last_switch": None if self._switch is None
                else {"policy": self._switch[0], "age": now - self._switch[1]},
            }


class ZenohStatusSource:
    """Subscribes to I3 on the robot's address. Publishes nothing: the screen never commands over this link."""

    def __init__(self, view: StatusView, connect: str):
        import zenoh

        self.view = view
        cfg = {"mode": "peer", "scouting": {"multicast": {"enabled": False}}, "connect": {"endpoints": [connect]}}
        self.session = zenoh.open(zenoh.Config.from_json5(json.dumps(cfg)))
        self._subs = [
            self.session.declare_subscriber(ros2.KEY_ROBOT_STATUS, self._cb(ros2.RobotStatus, view.on_status)),
            self.session.declare_subscriber(ros2.KEY_POLICY_SWITCHED, self._cb(ros2.PolicySwitched, view.on_switched)),
            self.session.declare_subscriber(ros2.KEY_GATEWAY_HEARTBEAT, self._cb(ros2.Heartbeat, view.on_heartbeat)),
        ]

    @staticmethod
    def _cb(cls, fn):
        def cb(sample) -> None:
            try:
                fn(cls.deserialize(sample.payload.to_bytes()))
            except Exception:  # a malformed message must not kill the subscriber thread
                pass
        return cb

    def close(self) -> None:
        self.session.close()
