# 구매 전환 예측 워커 이미지 전환

[PR #278](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/pull/278)의 소비 지연 조회 격리 변경을 포함한 `27e1cbd` 이미지를 사용합니다. [deployment.yaml](deployment.yaml)에 Docker Hub 다이제스트를 고정했습니다.

`seonghyeonjo2/final-project:api-sha-27e1cbd@sha256:86ca1366a96e02e7aab1208155e6cd1ca619ab2ee7a848e8c84380b5f7571a77`

워커는 이미지의 `/app/conversion_request_worker.py`를 실행합니다. 기존 코드 ConfigMap은 마운트하지 않고 `/run/secrets`의 `recommendation-token`은 유지합니다. Kafka 토픽과 소비자 그룹, 백엔드 주소, 지표 포트 9108은 그대로 사용합니다.

## 배포 전 확인

워커의 Kafka 주소·토픽·그룹과 API 주소는 [pipeline-config](../onprem/pipeline-config.yaml)에서 읽습니다. 워커를 교체하기 전에 같은 네임스페이스에 이 ConfigMap과 기존 추천 토큰이 준비됐는지 확인합니다. [오프라인 설정 검사](../ci-cd/config/README.md)에서 backend 그룹을 사용합니다.

단일 워커를 Recreate 방식으로 교체하므로 새 파드가 준비될 때까지 소비가 잠시 멈춥니다. 리허설 중에는 4주-PM-03에 변경 내용과 적용 예정 시각을 먼저 공유합니다. 기존 Deployment와 코드 ConfigMap은 복구에 필요하므로 기존 리비전과 ConfigMap을 보존합니다.

저장소 루트에서 Bash로 실행합니다. 기존에 추가된 코드 마운트까지 제거하기 위해 Deployment 전체를 교체합니다. 아래 단계에서는 서버 검증만 수행합니다.

```bash
set -eo pipefail
cd infra/srcs/kubernetes/conversion-request-worker
worker_version=$(kubectl -n default get deploy conversion-request-worker -o jsonpath='{.metadata.resourceVersion}')
test -n "$worker_version"
worker_manifest=$(kubectl create --dry-run=client -f deployment.yaml -o json |
  python3 -c 'import json,sys; d=json.load(sys.stdin); d["metadata"]["resourceVersion"]=sys.argv[1]; json.dump(d,sys.stdout)' "$worker_version")
echo "$worker_manifest" | kubectl replace --dry-run=server -f -
```

## 운영 반영

변경 범위를 검토한 후 같은 셸에서 실행합니다. 리소스 버전 충돌이 발생하면 최신 설정과 다시 비교합니다.

```bash
echo "$worker_manifest" | kubectl replace -f -
kubectl -n default rollout status deploy/conversion-request-worker --timeout=180s
kubectl -n default get pods -l app=conversion-request-worker -o jsonpath='{range .items[*]}{.spec.containers[0].image}{"\n"}{.spec.containers[0].volumeMounts}{"\n"}{end}'
```

새 파드에서 이미지 다이제스트와 Secret 마운트를 확인합니다. Kafka의 `rec_conversion_request` 그룹에서 입력이 있을 때 소비 오프셋이 전진하는지 확인합니다. Prometheus에서 `rec_conversion_request_lag_available{job="rec-conversion-worker"}`가 6개 파티션 모두 1인지 확인합니다. 전환 실패 시 직전 리비전을 확인하고 `kubectl -n default rollout undo deploy/conversion-request-worker`로 복구합니다.
