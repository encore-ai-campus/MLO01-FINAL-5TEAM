# Discord CI 결과 알림

[통합 Jenkinsfile](../../srcs/kubernetes/ci-cd/dispatcher/Jenkinsfile)은 기본적으로 알림을 보내지 않는다. 활성화하려면 팀의 신뢰된 dev 잡에서 아래 두 항목을 설정한다.

1. Jenkins에 ID가 `team5-ci-discord-webhook`인 Secret text를 등록한다. CI 알림 채널의 전용 HTTPS 웹훅을 사용하고 Git, 빌드 파라미터, 로그에는 주소를 남기지 않는다.
2. 통합 CI 잡 환경에 `CI_DISCORD_ENABLED=true`를 지정한다. 이미지 게시와 CD 실행은 기존 스위치로 각각 제어한다. 알림만 끌 때는 이 값을 제거한다.

체크아웃으로 팀 dev를 확인하고 소스와 에이전트를 준비한 경우 잡 종료 단계에서 한 번 전송한다. 초기 체크아웃·에이전트 준비 실패, 강제 종료와 네트워크 장애 시 알림이 누락될 수 있다. 전송 오류는 Jenkins 콘솔에 경고로 남기며 재전송하지 않는다.

카드는 빌드 번호와 커밋 링크, 변경 파일 최대 5개와 전체 개수, 검사 대상과 통과한 단계, 마지막 단계, 게시 확인된 태그와 배포 후보 상태를 표시한다. 전체 경로는 plan.json에서 확인한다. 최초 기준 커밋이 없으면 비교할 파일 목록이 비어 있을 수 있다. 게시 중 실패하면 먼저 게시가 확인된 이미지도 표시한다. 태그가 체크아웃한 커밋과 다르면 전송을 중단한다. 후보 생성 이후 CI 성공 기록 저장에 실패하면 마지막 단계에 해당 항목이 표시되고 CD 요청은 보내지 않는다.

CD 요청 전달은 후속 잡을 요청했다는 의미다. 승인 요청은 아래 CD 잡 설정을 사용한다.

### CI 검사 실패 멘션

통합 CI 잡 환경에 `CI_DISCORD_TEST_FAILURE_CONTACT_ID`로 여찬님의 Discord 사용자 ID를 지정한다. PR 작성자도 멘션하려면 `CI_DISCORD_GITHUB_USER_MAP`에 GitHub 로그인 이름을 소문자로, 대응하는 Discord 사용자 ID를 문자열로 넣는다. 예시는 `{"github-login":"123456789012345678"}`이다. CI는 검사 실패 시 GitHub API로 이번 dev 커밋과 정확히 일치하는 병합 PR 한 건을 확인한다. 직접 푸시, 작성자 매핑 누락, PR 조회 실패 시에는 여찬님만 멘션하고 기존 알림을 보낸다. 게시나 CD 요청 단계의 실패는 기존 알림만 보낸다.

## Discord 배포 승인·거절

CD 잡의 승인 기능은 기본값이 꺼져 있다. 승인 단계를 사용하려면 기존 `team5-cd` 잡 환경에 아래 값을 설정한다.

| 설정 | 값 |
|---|---|
| `CD_DISCORD_APPROVAL_ENABLED` | `true` |
| `CD_DISCORD_GUILD_ID` | 승인 채널이 있는 Discord 서버 ID |
| `CD_DISCORD_CHANNEL_ID` | 승인 요청을 받을 텍스트 채널 ID |
| `CD_DISCORD_PRIMARY_APPROVER_ID` | 기본 승인자 Discord 사용자 ID 한 개. 필수이며 모든 요청에 포함 |
| `CD_DISCORD_APPROVER_IDS` | 추가 승인자 Discord 사용자 ID를 쉼표로 연결. 선택 |
| Jenkins Secret text `team5-cd-discord-bot` | 승인 전용 Discord 봇 토큰 |

승인 전용 봇을 해당 서버에 설치하고 채널 보기, 메시지 보내기, 링크 임베드 권한을 부여한다. Discord 앱의 Interactions Endpoint URL은 비워 두어 Gateway로 버튼 이벤트를 받는다. Jenkins 에이전트에서 Discord HTTPS와 WSS로 나가는 연결이 필요하다. CI 결과 알림의 웹훅 설정은 그대로 사용한다.

`CD_APPLY_ENABLED=true`인 CD 잡은 배포 계획을 만든 뒤 커밋, 적용할 앱과 이미지 digest, 계획 SHA-256을 표시하고 10분 동안 기다린다. 승인 요청 메시지는 기본 승인자와 추가 승인자를 한 번씩 멘션한다. 먼저 접수된 허용 사용자의 결정 하나만 적용한다. 거절, 만료, Discord 연결 실패 시 동기화 단계가 중단된다. 승인되면 후보와 계획을 다시 대조한 뒤 Argo CD 자격 증명을 읽는다. 같은 승인 절차는 마지막 성공 이미지의 수동 재배포에도 적용된다.

Jenkins의 `discord-approval.json` 아티팩트에서 처리 결과, 요청 메시지 ID, 응답자 ID, 후보와 계획 해시를 확인한다. Discord 요청에 표시되는 승인은 배포 진행 허가를 뜻하며, 배포 결과는 CD 잡에서 확인한다.

## Discord 배포 결과 알림

`team5-cd` 잡 환경에 `CD_DISCORD_ENABLED=true`를 설정하고 Jenkins에 `team5-cd-discord-webhook` Secret text를 등록한다. 배포 결과를 받을 Discord 채널의 웹훅을 사용한다. 알림의 기본값은 꺼짐이다. 배포 승인 기능은 기존 봇 설정으로 별도 제어한다.

실제 배포가 허용된 신뢰된 CD 잡은 종료 시 결과를 한 번 보낸다. 메시지에는 커밋과 마지막 단계, 검증을 통과한 서비스, 이전 버전 복구를 확인한 서비스, 수동 확인 대상이 표시된다. Spark Operator의 중지 상태 변경, 승인 거절·만료, 배포 대상 없음도 구분한다. 알림은 배포 로그에서 확인한 상태만 표시하며 상세 사유는 Jenkins의 `deployment.jsonl`에서 확인한다. 알림 전송 오류는 Jenkins 콘솔에 남고 배포 결과를 변경하지 않는다.
