# 구매 전환 예측 워커 이미지 전환

[개발 PR #277](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/pull/277)을 병합한 뒤, 해당 병합 커밋으로 빌드·게시한 이미지의 다이제스트를 사용합니다. 초안은 `deployment.yaml.in`이므로 일반 YAML 배포 경로에서 바로 적용되지 않습니다. 운영 Redis·Kafka·API 설정과 `obs225-worker` 수집 대상은 기존 워커와 동일하게 사용합니다.

아래 명령으로 이미지 참조를 채운 뒤 생성된 `deployment.yaml`을 배포 커밋에 넣습니다.

```bash
cd infra/srcs/kubernetes/conversion-request-worker
read -r -p '워커 이미지 (repository:tag@sha256:digest): ' WORKER_IMAGE
if [[ "$WORKER_IMAGE" =~ ^seonghyeonjo2/final-project:[a-zA-Z0-9._-]+@sha256:[a-f0-9]{64}$ ]]; then
  sed "s|__WORKER_IMAGE__|$WORKER_IMAGE|" deployment.yaml.in > deployment.yaml
  kubectl apply --dry-run=server -f deployment.yaml
else
  printf '%s\n' '저장소·태그·다이제스트를 모두 지정하세요.' >&2
fi
```

현재 운영 Deployment에는 별도로 추가한 ConfigMap 마운트가 있으므로, 이미지 변경과 마운트 제거를 한 번의 Deployment 교체로 적용합니다. 아래 명령은 읽어온 리소스 버전으로 동시 변경을 감지합니다. 리허설 중 적용한다면 4주-PM-03에 변경 내용과 적용 예정 시각을 먼저 공유합니다.

```bash
worker_version=$(kubectl -n default get deploy conversion-request-worker -o jsonpath='{.metadata.resourceVersion}')
kubectl create --dry-run=client -f deployment.yaml -o json |
  python3 -c 'import json,sys; d=json.load(sys.stdin); d["metadata"]["resourceVersion"]=sys.argv[1]; json.dump(d,sys.stdout)' "$worker_version" |
  kubectl replace -f -
kubectl -n default rollout status deploy/conversion-request-worker
kubectl -n default get deploy conversion-request-worker -o jsonpath='{.spec.template.spec.containers[0].image}{"\n"}{.spec.template.spec.containers[0].volumeMounts}{"\n"}'
```

새 워커에서 `/app/conversion_request_worker.py` ConfigMap 마운트가 빠졌는지 확인하고, Prometheus에서 `rec_conversion_request_lag_available{job="rec-conversion-worker"}`가 6개 파티션을 반환하는지 확인합니다.
