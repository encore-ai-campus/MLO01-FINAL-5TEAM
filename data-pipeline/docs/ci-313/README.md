# 7주 데이터 01 · #313 커밋별 파이프라인 검사

## 확인 범위

기준 dev 81bbdba3b0d7c73153f69d80590fd093185db9c8. Linux 격리 저장소의 post-commit 훅에서 팀 ci.py plan과 data_checks.py offline을 실행했다. 빌드 대상은 day-close, redis-consumer, spark였다. 실제 이미지 생성·등록·배포는 호출하지 않고 단계 진입 여부만 모의 기록했다. 운영 Jenkins 증빙은 별도로 필요하다.

|시험 커밋(로컬)|시험 결과|검사 소요|모의 빌드·등록·배포|
|---|---|---|---|
|a32159a 정상|307/307|11.107초|진입 허용|
|35daa3b 오류 주입|306/307|10.501초|전부 차단|
|d62da5f 복구|307/307|10.709초|진입 허용|

임시 저장소에서 silver_behavior 대신 wrong-table 경로를 반환하게 변경해 test_local_path_remains_a_path 실패를 확인했다. 정상 커밋 이후 두 커밋을 한 번에 검사한 경우에도 실패와 성공을 각각 기록하고 전체 종료 코드 1을 반환했다. 재현 결과 폴더의 revisions는 로컬 시험용 SHA다. 각 SHA 폴더에 plan.log, stages, check/result.json과 시험 로그가 있고 batch/result.json에는 묶음 결과가 있다.

## CI 연결 요청

현재 dev 폴링 주기는 2분이다. 기존 checks.py의 오프라인 검사와 후속 Spark·Redis 이미지 시험은 유지한다. 공유 Jenkins 변경은 인프라 담당 범위다.

1. 저장소 루트에서 Git과 Python 3.12, dispatcher/checks.py의 데이터 시험 의존성이 준비된 격리 에이전트를 사용한다. 배포 자격 증명은 시험에 제공하지 않는다.
2. 각 커밋 SHA별로 체크아웃하고 이미지 빌드 전에 아래 명령을 실행한다. Jenkins sh에서 실패를 무시하지 않고 결과 파일은 실패 시에도 보관한다. 통과한 동일 SHA만 등록과 배포 후보로 허용한다.

~~~sh
/tmp/plan-venv/bin/python -B data-pipeline/tests/ci_commit_gate.py --head "$CI_REVISION" --out ".ci-results/data-$BUILD_NUMBER-$CI_REVISION"
~~~

3. 폴링을 유지하면 전체 이력을 확보하고 --base "$LAST_TESTED_SHA"를 추가한다. 최초 연결 시 기준점을 명시한다. 생략하면 HEAD만 검사한다. 마지막 성공 SHA를 계속 기준으로 쓰면 과거 실패가 복구 커밋까지 막는다. 검사 기록을 모두 저장한 뒤 실패 여부와 별개로 마지막 검사 완료 SHA를 갱신한다. 중간 실패가 섞인 묶음은 차단하고 복구 SHA는 별도 검사한다. 이력 누락·명령 오류는 차단하고 기준점을 이동하지 않는다.
4. Jenkins 복구 후 격리된 검증용 잡으로 정상·실패 커밋의 빌드 번호, 시험 수, 등록·배포 단계 상태를 확인한다. 실제 공용 배포는 실행하지 않는다.

## 로컬 재현

Linux에서 위 의존성 및 PyYAML을 준비하고 기준 dev 체크아웃에 검사 파일을 둔다. 동봉한 trial313.sh를 저장소 루트에서 실행한다. 임시 저장소에만 훅이 설치되며 로컬 커밋 SHA는 매번 달라진다.

~~~sh
git -c core.autocrlf=false archive --format=tar --output=../ci313-lf.tar HEAD
bash data-pipeline/docs/ci-313/trial313.sh "$PWD/../ci313-lf.tar"
~~~