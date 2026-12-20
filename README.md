# my-agent

Claude Code용 개인 에이전트 플러그인 모음입니다. 사용자는 Creator 창 하나와만 대화합니다. Creator가 기획하고, 일은 역할 창(예: web, qa)에 SendMessage로 나눠 줍니다. 역할마다 쓸 수 있는 곳, push, MCP는 훅이 강제합니다.

## 들어 있는 것

| 플러그인 | 하는 일 |
|---|---|
| `my-agent` | Creator 역할, 역할을 만드는 `recruit` 스킬, 규칙을 강제하는 훅, 검증 서브에이전트 `verifier` |
| `obsidian-wiki` | 프로젝트마다 `doc/wiki` Obsidian 볼트. [claude-obsidian](https://github.com/AgriciDaniel/claude-obsidian) v3.1.0(MIT) 원본. `my-agent`가 의존성으로 같이 설치한다 |

## 설치 (프로젝트마다)

전역이 아니라 프로젝트마다 설치합니다. 프로젝트 폴더에서:

```
claude plugin marketplace add manlubo/my-agent --scope project
claude plugin install my-agent@my-agent --scope project
```

필요한 것: `python3` 명령. Windows에서는 위키 쓰기를 WSL(`wsl.exe`, 그 안의 `python3`)로 실행합니다. 플러그인을 고친 뒤에는 프로젝트에서 `claude plugin update my-agent@my-agent`로 받습니다.

## 첫 세션에 생기는 것

- `doc/wiki/`: 위키 볼트. `.claude-obsidian.json`으로 프로젝트에 연결된다.
- `doc/planning/ledger.md`: 작업 장부. git 저장소면 설치 시점 커밋을 기준 커밋으로 적는다.
- `.claude/agents/<역할>.md`: `doc/roles/<역할>.md`에서 훅이 만든다.

## 쓰는 법

1. Creator 창을 띄운다: `claude --agent creator`. 첫 메시지를 입력하면 훅이 창 이름을 `creator`로 붙인다. 창끼리는 이 이름으로 메시지를 보낸다. 프로젝트에 `creator`라는 역할을 따로 만들었다면 `my-agent:creator`로 쓴다.
2. 역할을 만든다: Creator에게 "web 역할 만들어 줘"처럼 말한다. `recruit` 스킬이 인터뷰, 평가 케이스, 시험(role-sim), 독립 채점(role-grader)을 거쳐 `doc/roles/<이름>.md`를 만든다.
3. 역할 창을 새 터미널에서 띄운다: `claude --agent <이름> -n <이름>`. Creator가 그 이름으로 SendMessage를 보내 명세를 준다. herdr 안에서는 Creator가 직접 띄운다: 같은 탭에서 쉬고 있는 pane을 쓰고, 없으면 pane을 나눈다(`scripts/panes.py`).
4. 역할 창은 승인 창을 띄우지 않는다. 승인이 필요한 호출은 Creator에게 요청하고, Creator가 사용자에게 묻는다. 승인은 그 호출 한 번에만 쓰인다(`doc/planning/permissions.md`). auto 모드에서는 분류기가 막은 호출이 같은 파일에 기록되고, 같은 절차로 승인받는다.
5. 테스트·빌드처럼 자주 도는 명령은 프로젝트 `.claude/settings.json`의 `permissions.allow`에 넣어 둔다(예: `"Bash(npm test *)"`, PowerShell 도구는 `"PowerShell(npm test *)"`). 그 명령은 승인 없이 돌고 모든 역할에 적용된다. `writes`·`push`·`mcp` 규칙은 그대로 강제된다. Creator가 그 프로젝트에서 처음 일을 넘길 때 넣을 줄을 찾아 제안한다.
6. 일을 맡긴 뒤에는 결과까지 멈추지 않는 것이 기본이다. Creator는 목표가 갈리거나 가정이 있거나 되돌리기 어려운 일일 때만 넘기기 전에 다섯 줄 이내로 한 번 확인한다. 명세에 완료 확인 방법과 애매할 때 기본값을 적어 역할 창이 묻지 않고 진행하게 하고, 역할 창의 사실 질문은 Creator가 답한다. 완료 보고는 Creator가 먼저 걸러서, 결과와 커밋 목록, push 여부를 한 번에 보여 준다. 글이나 디자인처럼 판정이 주관적인 일은 작은 견본부터 보여 준다.

## 역할 파일

```
---
description: 명세를 받아 src를 고치고 테스트를 통과시킨다
model: haiku
writes: [src, tests]
owns: [src]
push: false
mcp: []
---
# 역할: web
(실행 지시: 입력, 절차, 하지 않을 일, 애매할 때, 완료 기준)
```

- `writes`: 쓸 수 있는 곳. 제한 없이 쓰려면 `[*]`, 읽기 전용은 `[]`. 빼면 아무 데도 못 쓰고 훅이 오류로 알린다.
- `owns`: 이 역할만 쓰는 곳. `push`: 기본 `false`. `mcp`: 쓸 MCP 서버, 기본 없음, `[*]`는 전부.
- 평가 케이스는 `doc/roles/<이름>/evals.md`, 조사·가정·변경 이력은 `doc/roles/<이름>/notes.md`.

## 훅이 강제하는 규칙

- 역할은 `writes` 안에만 쓰고, 다른 역할의 `owns` 폴더는 못 쓴다.
- 위키, `doc/planning`, `doc/roles`는 Creator만 쓴다. 역할 파일은 사용자가 시작했거나 답한 턴에서만 바뀐다.
- push는 `push: true`인 역할만(기본은 Creator) 하고, 장부에 `보고됨`·`배포됨`인 커밋만 나간다. Creator의 push는 사용자 턴에서만 된다.
- MCP는 역할 파일의 `mcp` 목록만 쓴다.
- 역할 창이 부른 서브에이전트는 그 역할의 규칙을 따른다. 쓰기·push·MCP는 훅이 똑같이 막고, 역할 지시는 훅이 서브에이전트에게 넣어 준다(찾아보기만 하는 Explore·Plan은 제외). 검증은 `my-agent:verifier`가 그 역할의 완료 기준으로 판정한다.
- 서브에이전트의 모델은 부른 창의 모델을 물려받는다. 역할 창이 sonnet보다 높은 모델(opus, fable)로 돌 때만, 조각 작업(general-purpose)을 sonnet으로 부르라고 훅이 안내한다. 검증(`my-agent:verifier`)은 낮추지 않는다.
- 평가 중인 role-sim·role-grader는 `doc/roles`를 읽지 못한다.
- 역할끼리 질문하는 SendMessage는 막지 않는다. 다른 창의 메시지는 승인으로 치지 않는다.
- 셸 명령 검사는 실수를 막는 수준이다. 일부러 우회하는 것까지 막지는 않는다.

## 테스트

저장소 루트에서(Windows 기준):

```
python -I tests/test_roles.py
```

`tests/` 아래 7개 파일을 각각 실행한다.

herdr에서 pane을 격자로 나누려면 `hc`와 `herdr-app`이 PATH에 있어야 한다. 역할 창과 서브에이전트는 이 두 명령을 쓰지 못하고, Creator는 보는 명령(`hc ls`, `hc read` 등)만 쓴다. herdr가 띄우거나 입력하는 것은 훅 밖에서 돌고, pane에 넣은 글자는 사용자 입력으로 기록되기 때문이다.

herdr 안의 역할 창은 컨텍스트가 12만 토큰을 넘은 상태로 완료 보고를 보내면, 그 턴이 끝난 뒤 훅이 그 창에 `/clear`를 넣는다. 이름과 역할은 남고 규칙은 훅이 다시 넣어 준다. 부른 서브에이전트가 아직 돌고 있으면 그 결과를 받은 턴까지 미룬다. Creator 창과 herdr 밖의 창은 비우지 않고 알리기만 한다. Creator 창에는 위키 기록이 끝난 턴마다 "지금 `/clear` 해도 됩니다"라고 알린다. 진행 중인 일은 장부에, 결정은 위키에 있어서 새 대화가 거기서 이어진다.
