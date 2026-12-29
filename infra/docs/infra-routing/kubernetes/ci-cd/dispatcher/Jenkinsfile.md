# 선택적 CI와 배포 후보 생성

| 항목 | 내용 |
|---|---|
| 경로 | [Jenkinsfile](../../../../../srcs/kubernetes/ci-cd/dispatcher/Jenkinsfile) |
| 시그니처 | `pipeline` · `stage/dev 변경 감지 및 공통 검사` · `stage/CI 성공 기록 볼륨 확인` · `stage/서비스별 소스 테스트` · `stage/<dynamic>` · `stage/선택 이미지 빌드 및 실행 검사` · `stage/<dynamic>` · `stage/전체 검사 통과 이미지 일괄 게시` · `stage/게시 결과와 배포 후보 기록` |
| 파라미터 | `CI_DATA_INITIAL_BASE` · `DATA_GATE_FAILED` · GITOPS_READ_TOKEN · team5-gitops-main-read-https · CI_RESUME_PUBLICATION · CD_CARRY_JSON, FULL_REBUILD, CI_PUBLISH_ENABLED, CD_TRIGGER_ENABLED, CI_REVISION, BUILD_NUMBER |
| 호출 | pending_cd.py eligible · `data_gate.py check` · `data_gate.py save` · build-space.sh start/next · ci.py read-main · plan-ledger-agent.yaml · ci.py plan --resume-unpublished · success.py ci-defer · checks.py --install-kubectl, pull-model-base.sh, check-model-compatibility.sh, ci.py plan --carry·collect, operator_ci.py, success.py ci, team5-cd, notify_ci.py |
| 기능 | GitOps 모드에서 전체 CI 성공 기록을 보존한 뒤 자동 배포 대상이 있는 경우만 team5-cd를 호출한다. 대상이 없으면 성공으로 종료하고 검사 오류는 실패로 처리한다. 신뢰한 dev에서 커밋별 데이터 검사 결과와 로그를 먼저 보관한다. 기존 CI 기록 에이전트에서 마지막 검사 SHA를 저장하고, 중간 실패가 있으면 이미지 빌드 전에 중단한다. 일괄 빌드의 첫 이미지와 후속 이미지에 대해 전용 디스크 검사를 실행한다. 개발 소스를 먼저 보관하고 읽기 토큰은 Python 컨테이너에서 main을 가져올 때만 연결한다. 신뢰하는 dev의 GitOps 계획에서만 전용 저장소를 조회한다. 신뢰된 dev의 검사 전용 실행은 미게시 서비스를 저장한다. 게시 재개 시 읽기 전용 PVC에서 대기 목록을 가져온다. 공통 검사에서만 고정 버전 kubectl을 준비한다. 워커 소스 시험에 backend/api-agent를 사용한다. 모든 그룹을 한 파드에서 검사하고 전체 ID 대조 후에만 게시 자격을 연결한다. leaders를 읽어 재사용 이미지도 check-model-compatibility.sh --http로 검사한다. 검사 완료가 확인되지 않으면 후보 생성을 막는다. GitOps 모드에서는 dev 소스를 보관한 뒤 별도 읽기 자격으로 main을 조회한다. 이 체크아웃은 폴링에서 제외한다. Jenkins가 동일한 재검사 요청을 합친 경우 trustedCarryCauses가 모든 호출의 클래스, team5-cd 작업명과 양수 빌드 번호를 확인한다. 호출이 없거나 수동 실행 등 다른 출처가 하나라도 섞이면 거부한다. 기존 dev 폴링에 더해 신뢰된 team5-cd가 넘긴 보존 대상을 받아 테스트한다. 같은 커밋에서 검증된 digest는 새로 게시하지 않으며 최종 후보를 CD에 전달한다. CI 게시 전과 성공 기록 저장 시 전용 ci-success-agent 파드에서 CI PVC를 확인한다. |
| GitOps 전환 | 검사 후 계획과 일 배치 템플릿을 저장한다. 웹 빌드 에이전트에 검증된 Nginx 설정과 SHA-256을 전달한다. |
