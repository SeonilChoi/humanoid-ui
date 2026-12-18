# humanoid-ui

The operator web screen of the humanoid robot: the robot's status, and text commands that go through an LLM.
Design: `humanoid-ws/docs/system-architecture.md` ch.9 (operator screen), `docs/decisions.md` D16, D20, D38.

- **Status:** mode, running policy, stop level, fallen, watchdog, commanded and measured velocity, battery, last
  policy switch. Every value carries its age; when the robot status is older than `status.stale_after` (or the
  screen loses its own server) the status panel is replaced by "Link lost" and the time of the last status.
- **Text commands:** the sentence goes to the LLM API, and the LLM reaches the robot only through the tools
  of `humanoid-llm-gateway`, which this screen runs as an MCP server over stdio. The gateway's checks, task ids,
  rate limit and audit log apply unchanged. Moving tools (`walk`, `set_stand_pose`, `switch_policy`) wait for
  the operator's Approve / Decline on the screen; `stop`, `cancel`, `get_status` and `wait_for_task` do not.
- **One commander per robot:** the screen counts the commanders sending heartbeats to the robot and warns when
  there is more than one. Do not drive the same robot from this screen and another LLM client session at once.

Not a safety function: the screen has no control that drives the robot directly, and stopping is the emergency
stop and the joystick. There is no login yet, so the server only binds to a loopback address.

## Stages

| Stage | Status source | Commands |
|---|---|---|
| 2-3 (now, development) | I3 on Zenoh, read only (`humanoid/robot_status`, `policy_switched`, `gateway_heartbeat`) | LLM + gateway on the client PC |
| 4 | I8 (operator screen <-> behavior manager) | operator requests (cancel, approve, pause) over I8; text through the LLM |
| 5 | served by the robot (login, TLS, session expiry) | the own client: voice and text |

## Setup

```
uv venv
uv pip install -e ../humanoid-interfaces -e .[test]
uv run pytest
```

The gateway needs its own venv (`../humanoid-llm-gateway/.venv`, see its README).

LLM API for text commands: `chat.provider` and `chat.model` in `config/ui.yaml`. The default is `gemini`
(`gemini-3.8-flash`, key in `GEMINI_API_KEY` from Google AI Studio); `anthropic` is the other one
(`ant auth login` or `ANTHROPIC_API_KEY`). Without a key the status view still works and the chat says what is
missing. On the Gemini free tier, prompts may be used to improve Google's products: do not send personal data
through it.

## Run

1. Set `robot.kind: zenoh` in the gateway config (`config/gateway.yaml` of humanoid-llm-gateway). The screen reads
   the robot address from there, so it is written in one place.
2. Start the simulated robot (humanoid-sim), for example the kinematic one:
   `../humanoid-llm-gateway/.venv/Scripts/humanoid-sim-robot --backend kinematic --listen tcp/127.0.0.1:7447`
3. `.venv/Scripts/humanoid-ui` (or `python -m humanoid_ui.server --config config/ui.yaml`), then open
   http://127.0.0.1:8080.

If the screen starts before the robot, the gateway refuses to start (no robot status); the screen says so and starts
the gateway again on the next message.

Settings: `config/ui.yaml` (model, effort, approval of moving tools, stale time). `chat.fallbacks` turns on the
server-side refusal fallback (beta `server-side-fallback-2026-07-01`, `fallbacks: "default"`).
