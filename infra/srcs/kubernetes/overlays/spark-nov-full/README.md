# 공용 Spark 판정 이미지 전환 준비

2026-12-16 · Plane 4주-인프라-04 · GitHub #313 · 대상은 default/spark-decision 한 개다. live-spark-decision, delta-loader, 재생기에는 적용하지 않는다. 기존 ConfigMap과 체크포인트는 삭제하지 않는다.

## 기준과 범위

이 구성은 nov-full-20261212-run을 이어가는 경우에만 사용한다. 실행이 바뀌었으면 중단하고 새 실행의 설정과 이미지를 다시 대조한다.

| 출처 | refined.py | spark_decision.py |
|---|---|---|
| 12월 7일 pipeline-pm-20261207-ffef256d | 993559dc796c | 4110bb610200 |
| 현재 nov-full-key-order-3643d7a24b51 및 드라이버 | 483bbb955d58 | d49cc49a1f3b |
| dev 27e1cbd (LF) | 42962423e03d | 9d22e04e59f5 |

표는 SHA-256 앞 12자리다. 전체 목표값은 [runtime.sha256](runtime.sha256)에 있다. dev의 spark_decision.py는 공용 파일과 빈 줄 하나가 다르다. refined.py에는 Redis 세션 목록 갱신과 Delta 병합·메모리 정리 변경이 더 들어 있다. 판정 함수 비교에서는 차이가 없었다. dev 데이터 코드를 이전 파일로 되돌리지 않는다.

[Dockerfile](Dockerfile)은 현재 배포된 spark-stream-sha-38d0e69를 다이제스트로 고정한다. [decision.patch](decision.patch)는 이 이미지의 두 파일을 LF로 정규화한 뒤 현재 파드 파일로 만드는 빌드용 차이다. 최신 dev 소스에 적용하지 않는다. 파일 해시가 바뀌면 빌드가 실패한다. 이 이미지는 현재 실행 재현용이므로 다음 버전으로 올릴 때는 새 기반 이미지에서 두 파일과 검증값을 다시 비교한다.

[실행기 템플릿](executor.yaml)은 기존 워커 선호와 실행기 간 분산 규칙을 유지한다. 코드 덮어쓰기용 volumeMount와 volume을 제거했으므로 템플릿 자체 해시는 이전과 다르다. [판정 옵션](decision-patch.yaml)은 현재의 두 checkpointFileManagerClass, 실행기 템플릿, 배치 크기, 메모리와 초기 오프셋 참조를 유지한다. 드라이버 1500m/4Gi, 실행기 두 개는 각각 CPU 1500m와 메모리 5632Mi를 요청한다. 메모리 5632Mi는 JVM 힙 4Gi와 오버헤드 1536Mi의 합이다. 공통 spark-streaming-resources는 변경하지 않는다.

## 배포 전 확인

저장소 루트에서 실행한다. 아래 단계에서는 이미지를 게시하거나 클러스터를 변경하지 않는다. 관리 환경에는 Docker, kubectl, Python 3, PyYAML이 필요하다.

```bash
set -euo pipefail
dir=infra/srcs/kubernetes/overlays/spark-nov-full
image=seonghyeonjo2/final-project:spark-decision-313-483bbb95-d49cc49a
docker build --network none -t "$image" "$dir"
docker run --rm --network none --entrypoint sha256sum "$image" -c /opt/decision-fast/runtime.sha256
docker run --rm --network none --hostname localhost -e SPARK_LOCAL_IP=127.0.0.1 \
  --entrypoint /opt/spark/bin/spark-submit "$image" --master 'local[1]' \
  /opt/data06/stream.py --stage decision --help
kubectl config current-context
kubectl -n default get deploy spark-decision
kubectl -n default get pods -l app=spark-decision-executor
kubectl kustomize "$dir" | python3 "$dir/prepare_patch.py"
```

12월 16일 로컬 빌드, 파일 해시 4개, 모듈 import, 판정 CLI 옵션, 실행기 배치 규칙 비교와 서버 dry-run을 통과했다. 실제 Kafka 이벤트 재처리나 재시작 복구까지 시험한 결과는 아니다.

## 첫 전환과 사후 확인

1. 데이터 담당자와 중단 시간을 합의한다. 드라이버는 단일 Recreate이므로 교체 중 처리가 멈춘다. 재생·일 마감 상태, 최근 완료 배치와 Kafka 오프셋, 현재 RUN_ID·토픽·체크포인트 경로, 기존 리비전과 이미지 다이제스트를 기록한다. 같은 체크포인트를 사용하는 두 번째 드라이버를 시작하지 않는다.
2. 리뷰한 이미지를 팀 저장소에 게시하고 pull 가능 여부를 확인한다. decision-patch.yaml의 decisionImage에 게시한 다이제스트를 포함해 드라이버와 SPARK_IMAGE가 같은 이미지를 보도록 한다. Git 원본과 렌더링 결과를 대조한다.
3. 첫 전환에서 일반 apply는 기존 long-start-offset-code, decision-fast-code 마운트를 남긴다. 원본 decision.yaml만 적용하면 실행별 설정도 달라진다. 아래 패치는 현재 Deployment의 리소스 버전을 검사한 뒤 드라이버와 실행기 이미지 및 코드 마운트만 바꾼다. 실행 ConfigMap의 **이름과 키 참조**를 검사하므로 실제 값도 직전에 다시 확인한다. 리소스 버전이 바뀌면 변경 내역을 다시 검토한다.

```bash
# 작업 시간이 확정된 뒤에만 실행. 여기까지는 서버 모의 검증이다.
patch=$(mktemp)
kubectl kustomize "$dir" | python3 "$dir/prepare_patch.py" > "$patch"
cat "$patch"
# 아래 두 줄은 검토 후 실배포 단계다.
# kubectl -n default patch deployment/spark-decision --type=json --patch-file="$patch"
# kubectl -n default rollout status deployment/spark-decision --timeout=300s
```

4. 드라이버와 실행기 두 개의 imageID와 코드 해시를 검사한다. Deployment와 파드에서 Python 파일 마운트가 사라졌는지 확인한다. 기존 실행 ID의 체크포인트 복구 로그, 완료 배치 진행, 정제 Kafka 메시지의 원본 파티션·오프셋 연속성을 확인한다. Ready만으로 완료 처리하지 않는다.

```bash
kubectl -n default get pods -l 'app in (spark-decision,spark-decision-executor)' -o wide
kubectl -n default get deploy spark-decision -o yaml | grep checkpointFileManagerClass
for p in $(kubectl -n default get pods -l 'app in (spark-decision,spark-decision-executor)' --field-selector=status.phase=Running -o name); do
  kubectl -n default get "$p" -o jsonpath='{.status.containerStatuses[*].imageID}{"\n"}'
  kubectl -n default exec "$p" -- sha256sum -c /opt/decision-fast/runtime.sha256
done
```

5. 실패 시 추가 발행을 중지하고 기존 리비전·ConfigMap과 새 체크포인트의 호환성을 검토한다. 이전 이미지가 현재 상태를 읽을 수 있고 다른 변경이 없을 때만 기록한 리비전으로 rollout undo한다. 체크포인트 삭제·오프셋 초기화는 하지 않는다.
