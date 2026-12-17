# 팀원 PC 설치 안내서

**처음부터 끝까지 순서대로 따라 하면 내 PC에서 Hermes와 코딩 에이전트가 팀 규칙대로 돈다**

모든 명령은 Windows PowerShell에서 실행한다. 중간에 막히면 9장의 설치 점검 명령이 빠진 곳을 알려 준다.

| 순서 | 할 일 | 걸리는 시간 |
|---|---|---|
| 1장 | 준비물 확인 | 5분 |
| 2장 | 팀 저장소 받기 | 5분 |
| 3장 | 코딩 에이전트 설치와 로그인 | 10분 |
| 4장 | Hermes 설치와 ChatGPT(Codex) 구독 연결 | 15분 |
| 5장 | Discord 봇과 채널 연결 | 20분 |
| 6장 | Plane 접속 정보 넣기 | 10분 |
| 7장 | push 전 비밀값 점검 설치 | 2분 |
| 8장 | 세션 시작 훅 신뢰 | 2분 |
| 9장 | 설치 점검 명령 실행 | 1분 |
| 10장 | 코딩 에이전트에게 설치를 맡길 때 | - |

## 1. 준비물

1. **계정 네 가지**
   - GitHub 계정: 팀 저장소(`encore-ai-campus/MLO01-FINAL-5TEAM`)에 접근 권한이 있어야 한다.
   - ChatGPT 구독 계정: Hermes가 쓴다.
   - Claude 또는 ChatGPT 구독 계정: 코딩 에이전트(Claude Code 또는 Codex)가 쓴다.
   - Discord 계정과, 팀 Discord 서버에서 봇을 초대할 권한(서버 관리 권한이 없으면 PM에게 부탁한다).
2. **프로그램 두 가지**
   - Git for Windows: https://git-scm.com/downloads/win 에서 받아 설치한다.
   - Python 3.12 이상: https://www.python.org/downloads/ 에서 받아 설치한다. 설치 화면에서 "Add python.exe to PATH"를 켠다.
3. **설치 확인**
   - 새 PowerShell을 열고 `git --version`과 `python --version`이 버전을 보여 주는지 확인한다.

## 2. 팀 저장소 받기

1. **저장소를 내 PC에 받음**
   - 작업할 폴더에서 아래를 실행한다. GitHub 로그인 창이 뜨면 로그인한다.
   - `git clone https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM.git`
2. **dev 브랜치로 이동**
   - `cd MLO01-FINAL-5TEAM`
   - `git switch dev`
   - 이후 모든 명령은 이 폴더(저장소 루트)에서 실행한다.

## 3. 코딩 에이전트 설치와 로그인

Claude Code와 Codex CLI 중 구독하고 있는 것을 하나 이상 설치한다. 둘 다 설치해도 된다.

### 3.1 Claude Code

1. **Claude Code 설치**
   - `irm https://claude.ai/install.ps1 | iex`
   - 관리자 권한은 필요 없다. 설치가 끝나면 새 PowerShell을 연다.
2. **설치 확인**
   - `claude --version`이 버전을 보여 주면 된다.
3. **구독 계정으로 로그인**
   - 저장소 루트에서 `claude`를 실행하고 브라우저 안내를 따라 로그인한다.
   - 로그인 상태 확인: `claude auth status`(로그인했으면 종료 코드 0)

### 3.2 Codex CLI

1. **Codex CLI 설치**
   - `powershell -ExecutionPolicy ByPass -c "irm https://chatgpt.com/codex/install.ps1 | iex"`
   - npm을 쓰는 경우: `npm install -g @openai/codex`
2. **ChatGPT 계정으로 로그인**
   - `codex`를 실행하고 "Sign in with ChatGPT"를 고른다.
   - 로그인 상태 확인: `codex login status`

## 4. Hermes 설치와 구독 연결

### 4.1 설치

1. **Hermes 설치**
   - `iex (irm https://raw.githubusercontent.com/NousResearch/hermes-agent/main/scripts/install.ps1)`
   - 관리자 권한은 필요 없다. `%LOCALAPPDATA%\hermes`에 깔리고 `hermes` 명령이 등록된다.
   - 설치가 끝나면 새 PowerShell을 연다.
2. **설치 확인**
   - `hermes doctor`를 실행한다. 문제가 없으면 종료 코드 0이다.
   - 문제가 나오면 `hermes doctor --fix`를 실행한다.

### 4.2 ChatGPT(Codex) 구독 연결

1. **모델 제공처를 ChatGPT 구독으로 선택**
   - `hermes model`을 실행하고 "ChatGPT or Codex Subscription"을 고른다.
   - 출력된 주소를 브라우저에서 열고 화면의 코드를 입력해 ChatGPT 계정으로 로그인한다.
2. **이미 Codex CLI에 로그인했다면**
   - Hermes가 `~/.codex/auth.json`의 로그인을 가져올 수 있다. 가져오기: `hermes import-agent codex`
3. **로그인 상태 확인**
   - `hermes auth status openai-codex`를 실행해 로그인으로 나오는지 눈으로 확인한다.

## 5. Discord 봇과 채널 연결

팀원마다 봇이 하나씩 필요하다. 내 봇은 내 PC의 Hermes에만 연결한다.

### 5.1 봇 만들기

1. **봇 만들기**
   - https://discord.com/developers/applications 에서 New Application을 눌러 앱을 만든다. 이름은 "이름-hermes"처럼 누구 봇인지 알 수 있게 짓는다.
2. **Bot 화면 설정**
   - Public Bot을 켜고, Require OAuth2 Code Grant는 끈다.
   - Privileged Gateway Intents에서 Message Content Intent와 Server Members Intent를 켜고 Save Changes를 누른다.
   - Message Content Intent를 켜지 않으면 Discord가 연결을 거부한다.
3. **봇 토큰 복사**
   - Reset Token을 눌러 나온 토큰을 복사한다. 한 번만 보이므로 5.2의 3번에서 바로 쓴다.
   - 토큰은 채팅, 문서, 커밋에 붙여 넣지 않는다.
4. **내 서버에 초대**
   - 아래 주소의 `YOUR_APP_ID`를 앱의 Application ID로 바꿔 브라우저에서 열고, 팀 서버를 골라 승인한다.
   - `https://discord.com/oauth2/authorize?client_id=YOUR_APP_ID&scope=bot+applications.commands&permissions=309237763136`

### 5.2 내 채널과 사용자 연결

1. **내 전용 채널 확인**
   - 팀 Discord 서버에서 내 담당자 채널의 이름을 확인한다. 채널이 없으면 PM에게 만들어 달라고 한다.
   - 봇이 그 채널을 읽고 쓸 수 있게 채널 권한에서 내 봇을 추가한다.
2. **ID 복사**
   - Discord 설정 > 고급에서 개발자 모드를 켠다.
   - 내 이름을 우클릭해 "사용자 ID 복사", 기획자 이름을 우클릭해 "사용자 ID 복사", 내 채널을 우클릭해 "채널 ID 복사"를 한다.
3. **Hermes에 연결**
   - `hermes gateway setup`을 실행하고 Discord를 고른다. 토큰을 물으면 5.1의 3번에서 복사한 토큰을 붙여 넣는다.
   - 설정은 Hermes 데이터 폴더(`%LOCALAPPDATA%\hermes`)의 `.env` 파일에 저장된다.
4. **내 글과 기획자 글만 받게 제한**
   - `.env` 파일에 아래 이름의 값을 채운다. 사용자 ID는 쉼표로 이어 적는다.
   - `DISCORD_ALLOWED_USERS`: 내 사용자 ID와 기획자 사용자 ID
   - `DISCORD_ALLOWED_CHANNELS`: 내 채널 ID
   - `DISCORD_HOME_CHANNEL`: 내 채널 ID(Hermes가 먼저 알림을 보내는 곳)
5. **게이트웨이 시작**
   - 지금 한 번 켜기: `hermes gateway run`(창을 닫으면 꺼진다)
   - 로그인할 때마다 자동으로 켜기: `hermes gateway install`(처음에 Windows 확인 창이 한 번 뜬다)
   - 상태 확인: `hermes gateway status`
6. **동작 확인**
   - 내 채널에서 봇을 언급(@)해 인사를 보내고 답이 오는지 본다. 답이 없으면 `%LOCALAPPDATA%\hermes\logs\gateway.log`를 열어 본다.

## 6. Plane 접속 정보

Hermes는 Plane에서 태스크를 읽기만 한다. 접속 정보는 환경 변수 두 개로 넣는다.

1. **Plane API 키 만들기**
   - Plane에 로그인해 내 프로필 설정의 API 토큰 화면에서 키를 만든다(화면 이름은 Plane 버전마다 다를 수 있다).
2. **Plane 주소 받기**
   - 팀 Plane의 주소(예: `https://` 로 시작하는 주소)는 PM에게 받는다.
3. **환경 변수로 저장**
   - 아래 두 줄을 PowerShell에서 실행하되, 따옴표 안을 내 값으로 바꾼다.
   - `[Environment]::SetEnvironmentVariable("PLANE_API_KEY", "여기에 키", "User")`
   - `[Environment]::SetEnvironmentVariable("PLANE_BASE_URL", "여기에 주소", "User")`
   - 새 PowerShell을 열어야 적용된다. 키는 채팅, 문서, 커밋에 붙여 넣지 않는다.
4. **Hermes가 Plane을 읽는 방법**
   - 공식 문서 확인 필요: Hermes 공식 문서에서 Plane 연결 방식을 확인하지 못했다. 팀의 PC Hermes 설정이 정해지면 이 절에 적는다.

## 7. push 전 비밀값 점검 설치

1. **점검 설치**
   - 저장소 루트에서 `python harness/pre_push_check.py --install`을 실행한다.
   - 이후 git push 직전에 비밀값, 민감한 파일, 파일 수, 저장소 주소를 점검하고 걸리면 push를 막는다.
2. **설치 확인**
   - `python harness/pre_push_check.py --check-installed`가 종료 코드 0이면 설치된 것이다.

## 8. 세션 시작 훅 신뢰

1. **훅이 하는 일**
   - 에이전트 세션을 시작하면 내 PC의 규칙이 dev 최신판과 같은지 자동으로 확인한다.
   - 훅 파일은 저장소에 들어 있다: `.claude/settings.json`(Claude Code), `.codex/hooks.json`(Codex).
2. **처음 한 번 승인**
   - 저장소 루트에서 `claude` 또는 `codex`를 처음 실행하면 이 훅을 믿을지 묻는다.
   - 파일 내용을 확인했으면 승인한다. 승인하지 않으면 훅이 돌지 않는다.

## 9. 설치 점검 명령 실행

1. **점검 실행**
   - 저장소 루트에서 `python harness/setup_check.py`를 실행한다.
2. **결과 읽기**
   - 항목마다 [통과], [실패], [확인 못 함] 중 하나와 고치는 방법이 나온다.
   - 실패가 하나라도 있으면 종료 코드 1이다. 고친 뒤 다시 실행해 실패가 0이 될 때까지 반복한다.
   - 점검 명령은 비밀값이 있는지만 보고 값은 출력하지 않는다.
3. **[확인 못 함]은 직접 확인**
   - 세션 훅 신뢰 승인(8장), Hermes의 ChatGPT 로그인(`hermes auth status openai-codex`), Discord 봇 연결(`hermes gateway status`)은 공식 문서에 자동 판정 기준이 없어 직접 본다.

## 10. 코딩 에이전트에게 설치를 맡길 때

Claude Code나 Codex에게 설치를 시킬 수 있다. 아래 안내문을 에이전트에게 붙여 넣는다. 로그인, 토큰, 키 입력은 사람이 직접 한다.

````text
이 저장소(팀 저장소를 clone한 폴더)의 harness/INSTALL.md를 처음부터 끝까지 읽고, 내 Windows PC에 2장부터 9장까지 순서대로 설치해 줘.

규칙
1. 각 장의 명령은 INSTALL.md에 적힌 그대로 실행한다. 명령을 바꾸거나 지어내지 않는다.
2. 아래는 내가 직접 해야 하는 일이다. 해당 단계에 오면 멈추고, 무엇을 해야 하는지 알려 준 뒤 내가 끝났다고 답할 때까지 기다린다.
   - claude 로그인, codex 로그인, hermes model의 ChatGPT 로그인(브라우저 인증)
   - Discord 앱 만들기, 봇 토큰 복사, 봇 초대, 사용자·채널 ID 복사
   - Plane API 키 만들기와 Plane 주소 받기
   - 에이전트 첫 실행 때 나오는 세션 훅 신뢰 승인
3. 토큰, API 키, 웹훅 주소는 대화, 파일, 커밋, 로그에 쓰지 않는다. 내가 값을 알려 주겠다고 해도 받지 말고, 내가 직접 입력할 명령만 알려 준다.
4. 관리자 권한이 필요하거나 이미 설치된 프로그램을 지워야 하면 멈추고 먼저 묻는다.
5. 각 장이 끝나면 확인 명령(--version, hermes doctor 등)을 실제로 실행해 결과를 보여 준다. 실행하지 않은 것을 됐다고 말하지 않는다.
6. 마지막에 python harness/setup_check.py를 실행하고 출력을 그대로 보여 준다. [실패]가 남았으면 고치는 방법대로 고치고 다시 실행한다. [확인 못 함]은 내가 직접 확인할 일로 목록을 만들어 알려 준다.
7. git push, 원격 저장소 변경, 브랜치 변경은 하지 않는다.
````
