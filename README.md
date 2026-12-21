# humanoid-ui

로봇 운영자의 웹 화면이다. 로봇 상태를 보여 주고, 글로 쓴 명령을 LLM에게 보낸다.

- 설계: `humanoid-ws/docs/design.md` 9장(운영자 화면)
- **안전 기능이 아니다.** 로봇을 직접 조종하는 기능이 없다. 멈추는 것은 비상정지와 조이스틱이다.
- 로그인이 아직 없어서 서버는 루프백 주소(`127.0.0.1`)에만 뜬다.

## 화면

| 부분 | 내용 |
|---|---|
| 상태 | 모드, 정책, 정지 단계, 넘어짐, 감시 타이머, 명령·측정 속도, 배터리, 마지막 정책 전환 |
| 글 명령 | 문장을 LLM API로 보낸다. LLM은 게이트웨이의 도구로만 로봇을 움직인다 |
| 명령하는 곳 | 로봇에 생존 신호를 보내는 곳의 수. 둘 이상이면 경고한다 |

- 모든 값에 얼마나 오래됐는지가 붙는다. 로봇 상태가 `status.stale_after`보다 오래되면 "Link lost"와 마지막 갱신 시각만 보인다.
- 화면은 `humanoid-llm-gateway`를 MCP 서버(stdio)로 실행한다. 게이트웨이의 검사, 작업 ID, 호출 한도, 감사 로그가 그대로 적용된다.
- 움직이는 도구(`walk`, `set_stand_pose`, `switch_policy`)는 운영자가 화면에서 승인해야 실행된다. `stop`, `cancel`, `get_status`, `wait_for_task`는 묻지 않는다.
- 한 로봇은 한 곳에서만 명령한다. 이 화면과 다른 LLM 클라이언트로 같은 로봇을 동시에 움직이지 않는다.

## 단계

| 단계 | 상태를 받는 곳 | 명령 |
|---|---|---|
| 2~3 (지금, 개발) | Zenoh, 읽기만 (`humanoid/robot_status`, `policy_switched`, `gateway_heartbeat`) | PC의 LLM + 게이트웨이 |
| 4 | 행동 관리자 | 운영자 요청(취소, 승인, 일시 정지), 글은 LLM으로 |
| 5 | 로봇이 화면을 제공(로그인, TLS, 세션 만료) | 자체 클라이언트: 음성과 글 |

## 설치

```
python -m venv .venv
.venv/bin/pip install -e ../humanoid-interfaces -e .[test]      # Windows: .venv\Scripts\pip
.venv/bin/python -m pytest
```

- 게이트웨이도 설치해야 한다(`../humanoid-llm-gateway`, 그쪽 README).
- 기본은 게이트웨이 폴더의 `.venv`를 쓴다. 다른 가상환경을 쓰려면 `config/ui.yaml`의 `gateway.python`에 Python 경로를 적는다.

## LLM API

`config/ui.yaml`의 `chat.provider`와 `chat.model`로 고른다.

| `chat.provider` | 모델 (`chat.model`) | 키 |
|---|---|---|
| `gemini` (기본) | `gemini-3.8-flash` | 환경 변수 `GEMINI_API_KEY` (Google AI Studio) |
| `anthropic` | 예: `claude-opus-5-5` | `ant auth login` 또는 `ANTHROPIC_API_KEY` |

- 키가 없어도 상태 화면은 동작하고, 대화창이 무엇이 없는지 알려 준다.
- 키는 저장소와 설정 파일에 넣지 않는다. 환경 변수로만 넣는다.
- Gemini 무료 등급은 보낸 글이 Google 제품 개선에 쓰일 수 있다. 개인정보를 보내지 않는다.
- Gemini 서버가 바쁘면(500, 502, 503, 504) 2초, 5초, 10초 뒤에 다시 보낸다. 그래도 안 되면 오류를 보인다.

## 실행

1. 게이트웨이 설정(`humanoid-llm-gateway/config/gateway.yaml`)에서 `robot.kind: zenoh`로 바꾼다. 화면은 로봇 주소를 거기서 읽는다.
2. 시뮬레이션 로봇을 켠다(humanoid-sim). 물리 없는 버전:
   `../humanoid-llm-gateway/.venv/bin/humanoid-sim-robot --backend kinematic --listen tcp/127.0.0.1:7447`
3. 화면 서버를 켠다: `.venv/bin/humanoid-ui` (설정 파일을 고르려면 `--config config/ui.yaml`)
4. 브라우저에서 http://127.0.0.1:8080 을 연다.

- 화면이 로봇보다 먼저 켜지면 게이트웨이가 시작되지 않는다(로봇 상태 없음). 화면이 그렇게 알려 주고, 다음 메시지를 보낼 때 다시 시작한다.
- 시뮬레이터가 다른 PC에 있으면 SSH 터널로 잇는다(게이트웨이 README).

## 설정

`config/ui.yaml`

| 항목 | 뜻 |
|---|---|
| `server.host`, `server.port` | 화면 서버 주소. 로그인이 생기기 전에는 루프백만 |
| `gateway.config` | 게이트웨이 설정 파일 |
| `status.stale_after` | 이 시간 동안 로봇 상태가 없으면 "Link lost" |
| `chat.confirm_moving_tools` | 움직이는 도구를 운영자가 승인할지 |
| `chat.approval_timeout` | 승인을 기다리는 시간. 답이 없으면 거절 |
| `chat.effort`, `chat.fallbacks` | `anthropic`만 쓰는 설정 |
