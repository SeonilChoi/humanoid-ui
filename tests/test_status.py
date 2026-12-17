"""Status view: link state from message age, enum mapping, and the two-commanders warning."""

from humanoid_interfaces import ros2

from humanoid_ui.status import CommanderTracker, StatusView, robot_dict


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def status(**kw):
    base = dict(major=1, minor=0, stamp=0.0, seq=1, mode=0, policy=2, stop_level=0, switching=False, fallen=False,
                pose_settled=True, watchdog_tripped=False, last_command_seq=0, cmd_vx=0.0, cmd_vy=0.0, cmd_wz=0.0,
                meas_vx=0.0, meas_vy=0.0, meas_wz=0.0, battery_soc=-1.0)
    base.update(kw)
    return ros2.RobotStatus(**base)


def test_one_gateway_is_one_commander():
    c = CommanderTracker(window=1.0)
    for n in range(20):
        c.heartbeat(n, 0.1 * n)
    assert c.count(2.0) == 1


def test_two_interleaved_gateways_are_two_commanders():
    c = CommanderTracker(window=1.0)
    for n in range(10):
        c.heartbeat(n, 0.1 * n)
        c.heartbeat(500 + n, 0.1 * n + 0.05)
    assert c.count(1.0) == 2


def test_restarted_gateway_counts_once_after_the_window():
    c = CommanderTracker(window=1.0)
    for n in range(10):
        c.heartbeat(100 + n, 0.1 * n)
    for n in range(10):  # restart: counter back to 0
        c.heartbeat(n, 2.0 + 0.1 * n)
    assert c.count(3.0) == 1


def test_link_state_follows_status_age():
    clk = Clock()
    v = StatusView("zenoh", "tcp/127.0.0.1:7447", stale_after=0.5, commander_window=1.0, clock=clk)
    assert v.snapshot()["link"] == "never"
    v.on_status(status())
    clk.t += 0.3
    assert v.snapshot()["link"] == "ok"
    clk.t += 0.5
    snap = v.snapshot()
    assert snap["link"] == "lost" and abs(snap["age"] - 0.8) < 1e-9
    assert snap["robot"]["policy"] == "stand"  # the last state is kept, but marked by its age


def test_mock_robot_has_no_status_link():
    assert StatusView("mock", None, 0.5, 1.0).snapshot()["link"] == "none"


def test_robot_dict_maps_enums_and_unknown_battery():
    d = robot_dict(status(mode=1, policy=1, stop_level=2, battery_soc=-1.0))
    assert (d["mode"], d["policy"], d["stop_level"], d["battery_soc"]) == ("joystick", "walk", "emergency", None)
    assert robot_dict(status(policy=0, battery_soc=0.42))["policy"] == "none"
    assert robot_dict(status(mode=9))["mode"] == "unknown(9)"
