# 변경 파일로 CI와 배포 후보 구분하기

저장소 루트에서 Python 가상환경을 활성화하고 실행한다.

```sh
python -m pip install -r infra/srcs/kubernetes/ci-cd/dispatcher/requirements.txt
python infra/srcs/kubernetes/ci-cd/dispatcher/detect_changes.py --base 7d2b841 --head ee6accd
python -m unittest discover -s infra/srcs/kubernetes/ci-cd/dispatcher/tests -v
```

예시는 웹 이미지 한 개와 프론트·장바구니 워커 두 배포 후보를 출력한다.
스크립트는 로컬 Git 커밋 두 개의 최종 차이로 JSON 계획만 출력한다.
Jenkins 호출, 이미지 게시, 승인, Argo CD 동기화는 실행하지 않는다.

- `--base`는 직전 CI 성공 커밋, `--head`는 이번에 검사할 커밋이다. 호출자가 SHA를 보관한다. 실패 시 기준을 전진시키지 않는다. 두 커밋 모두 로컬에 있어야 한다.
- `ci.checks`는 검사 이름, `ci.builds`는 파이프라인별 이미지 이름, `ci.validate_manifests`는 배포 파일 검사 대상이다. 이름은 논리적 분류이며 실제 Jenkins 잡의 존재를 보장하지 않는다.
- `cd_candidates.images`는 이미지별 사용처, `cd_candidates.manifests`는 설정 변경 후보이다. 승인 여부와 운영 배포 시점은 별도로 결정한다. 진행 중인 재생이나 학습 작업을 자동으로 다시 시작하지 않는다.
- 첫 실행에서 기준을 생략하거나 `unmapped` 경로가 있으면 전체 이미지 검사를 계획하고 `review_required`를 켜며 배포 후보를 비운다. 잘못된 커밋은 종료 코드 2로 실패한다.
- Git 밖에서 바뀐 ConfigMap, Secret, Argo CD 패치, 실제 파드 이미지는 감지할 수 없다. 배포 직전 별도로 대조해야 한다. 비밀 값은 이 파일이나 JSON에 넣지 않는다.

[서비스별 이미지 빌드](../build/README.md)에서 같은 변경 감지 규칙을 사용한다.
공통 데이터 처리 코드 변경은 Redis 컨슈머·Spark·일 배치로, ML 공통 입력 변경은
학습 이미지·Airflow 본체로 전파된다. 탐색 집계기와 Redis 소비 지연 코드는
컨슈머 이미지에만 추가한다.

## 후속 연결 시 주의할 점

기존 Jenkinsfile에는 게시와 배포 단계가 있다. 검사 전용 실행에서는 게시를 건너뛰고
배포 조건인 `ARGOCD_DEPLOY_ENABLED`를 비활성화해야 한다. 기존 개별 Poll SCM과 중복 실행되지 않게 전환한다.
각 CI는 같은 head SHA를 체크아웃하고, 배포 후보에 성공한 이미지 digest와 설정 버전을 기록한다.
나중에 Discord 승인은 이 조합에 묶는다. CI 성공과 배포 완료 기록을 따로 보관해 미승인 후보가 사라지지 않도록 한다.
Dockerfile의 COPY 경로나 공유 라이브러리가 바뀌면 `services.yaml`과 테스트를 함께 수정한다.
