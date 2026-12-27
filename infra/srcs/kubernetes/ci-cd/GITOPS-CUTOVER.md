# GitOps 전환과 기존 설정 정리 기준

엔코아 `infra;#338-gitops`의 `e8e16c6`과 GitOps `main`의 로컬 기준 `8110777`을 비교했다.
표의 경로는 엔코아 `infra/srcs/kubernetes/`와 GitOps `apps/`를 기준으로 한다.
줄바꿈을 통일해 파일 내용을 비교했다. 같은 파일도 Kustomize 상위 설정과 외부 참조에 따라 렌더링 결과가 달라질 수 있다.
기존 YAML은 모두 보존한다.

## 전환 순서

1. 엔코아의 검사 코드를 먼저 준비한다. 신뢰된 `dev` 빌드에서 GitOps 모드를 켜면 Jenkins가 배포 저장소 `main`을 별도로 가져온다. 변경된 개발 코드는 `dev`를 기준으로 선택한다.
2. CI는 렌더링 전후에 GitOps 커밋이 같은지 확인한다. 검증한 Nginx 설정과 일 배치 태스크 템플릿을 해시와 함께 후속 에이전트에 넘긴다. 입력이 달라지면 검사를 중단한다.
3. 두 저장소의 기준 커밋을 기록하고 [사전 검사](README.md#전환-전-로컬-검사)로 별도로 확보한 잡 설정을 대조한다. 앱 14개의 등록 범위와 제어 파일 4개의 검토 해시를 확인한다. 검토 해시가 바뀌면 승인 전에 다시 검토한다.
4. [원본 보호 정책](argocd/gitops-source-guard.yaml)은 별도 적용 대상이다. 적용 전에 클러스터의 admission API 지원과 정책 표현식을 확인한다. 이미 전환된 `argocd` 앱의 UPDATE에서 저장소와 경로 변경, `dev` 복귀를 막는다. 기존 고정 SHA 유지와 `main` 전환을 허용한다. 최초 전환과 삭제 후 재생성에는 별도 권한 관리가 필요하다.
5. 이미지 후보와 설정 제안을 구분한다. 설정만 반영할 수 있는 대상은 frontend, backend, cart-worker, conversion-request-worker, cloudflared, mlflow다. Cloudflare와 MLflow는 제안과 복구 기준 커밋의 호환성을 확인한다.
6. CD는 승인, 잠금, 작업 상태, 외부 참조를 다시 확인한다. MLflow는 배포 전후와 복구 후에 렌더링한 이미지와 실행 이미지를 대조한다. GitOps 후보는 기존 배포 브랜치로 우회하지 않는다.

## 경로별 검토표

| 엔코아 파일 | 비교 | 다음 조건 |
|---|---|---|
| `airflow/components.yaml` | 차이 | 보존 후 분리. airflow-training 외부 설정 포함 |
| `airflow/kustomization.yaml` | 차이 | 보존 후 분리. DAG 생성과 ML 교체 설정, config/tests/test_config.py의 바인딩 검사에서 직접 사용 |
| `airflow/worker-release.yaml` | 차이 | 차이 해소 후 삭제 재검토 |
| `backend/deployment.yaml` | 차이 | 차이 해소 후 삭제 재검토 |
| `backend/hpa.yaml` | 동일 | 전환 후 삭제 후보 |
| `backend/kustomization.yaml` | 차이 | 차이 해소 후 삭제 재검토 |
| `backend/pdb.yaml` | 동일 | 전환 후 삭제 후보 |
| `backend/ranking-selection.yaml` | 동일 | 전환 후 삭제 후보 |
| `backend/service-headless.yaml` | 동일 | 전환 후 삭제 후보 |
| `backend/service.yaml` | 동일 | 전환 후 삭제 후보 |
| `cart-worker/deployment.yaml` | 동일 | 전환 후 삭제 후보 |
| `cart-worker/kustomization.yaml` | 동일 | 전환 후 삭제 후보 |
| `cloudflared/config/envoy.yaml` | 동일 | 전환 후 삭제 후보 |
| `cloudflared/deployment.yaml` | 동일 | 전환 후 삭제 후보 |
| `cloudflared/kustomization.yaml` | 차이 | 차이 해소 후 삭제 재검토 |
| `conversion-request-worker/deployment.yaml` | 차이 | 차이 해소 후 삭제 재검토 |
| `conversion-request-worker/kustomization.yaml` | 동일 | 전환 후 삭제 후보 |
| `day-close/kustomization.yaml` | 차이 | 차이 해소 후 삭제 재검토 |
| `frontend/config/envoy.yaml` | 동일 | 전환 후 삭제 후보 |
| `frontend/deployment.yaml` | 차이 | 차이 해소 후 삭제 재검토 |
| `frontend/hpa.yaml` | 동일 | 전환 후 삭제 후보 |
| `frontend/kustomization.yaml` | 차이 | 차이 해소 후 삭제 재검토 |
| `frontend/nginx-config.yaml` | 동일 | 전환 후 삭제 후보 |
| `frontend/pdb.yaml` | 동일 | 전환 후 삭제 후보 |
| `frontend/service-headless.yaml` | 동일 | 전환 후 삭제 후보 |
| `frontend/service.yaml` | 동일 | 전환 후 삭제 후보 |
| `mlflow/components.yaml` | 차이 | 차이 해소 후 삭제 재검토 |
| `mlflow/kustomization.yaml` | 동일 | 전환 후 삭제 후보 |
| `redis-consumer/deployment.yaml` | 차이 | 차이 해소 후 삭제 재검토 |
| `redis-consumer/kustomization.yaml` | 차이 | 보존 후 분리. 복구 CronJob과 설정 생성기 |
| `redis-consumer/recovery-watcher.yaml` | 차이 | 차이 해소 후 삭제 재검토 |
| `replay/kustomization.yaml` | 차이 | 차이 해소 후 삭제 재검토 |

## 경로가 달라진 설정과 보존 대상

- `airflow/executor.yaml`은 GitOps의 `airflow/scheduler-rbac.yaml`, `airflow/worker-config.yaml`, `airflow/components/airflow-ml/kustomization.yaml`과 역할별로 비교한다. 단일 파일로 대체하지 않는다. #279·#283의 DAG Python 원본과 실행별 설정은 유지한다.
- `airflow/task/{kustomization.yaml,pod-template.yaml}`은 `airflow-task-release/{kustomization.yaml,pod-template.yaml.txt}`로 대응한다. 기존 검사와 실행기에서 참조를 제거한 뒤 정리한다. 템플릿 변경 시 검토한 본문의 DAILY_SHA와 투영 결과를 함께 확인한다.
- `replay/job.yaml`, `day-close/job.yaml`은 각 앱의 `job.yaml.txt`와 비교한다. 다음 Job에서 실제로 읽는 경로와 실행 ID를 먼저 확인한다. 기존 실행기와 이미지 빌드 파일은 유지한다.
- 기존 Application 정의는 앱별 전환과 복구 확인 후 정리한다. `ci-cd/argocd/gitops-main.yaml`과 외부 설정, Secret 참조, 복구 도구, Jenkins 에이전트는 유지한다.

## 삭제 전 확인

- 기존 모드와 테스트가 엔코아 YAML을 참조하는 동안 삭제를 보류한다. 특히 `config/tests/test_config.py`는 `airflow/kustomization.yaml`을 직접 읽는다.
- 최신 두 저장소 커밋으로 다시 렌더링하고 실제 서비스의 이미지 digest, 실행 ID, 데이터 경로, HPA·PDB와 외부 키 참조를 대조한다.
- Jenkins 실행 번호, 승인·거절 기록, 배포 전후 커밋과 복구 결과를 남긴다. 빌드와 배포 후보가 0개인 실행으로 실제 배포 성공을 판단하지 않는다.
- 위 표는 로컬 파일 비교 결과다. 실제 전환과 복구 결과는 별도 검증이 필요하다.
