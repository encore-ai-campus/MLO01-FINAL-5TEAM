# 피드백 적재 서비스 배포와 운영

`default` 네임스페이스의 `feedback-bronze-1216`은 Kafka `rec_feedback`의 노출·클릭·예측 이벤트를 RustFS의 Delta 테이블 `bronze_feedback`에 적재한다. [배포 설정](deployment.yaml)과 [Kustomize 구성](kustomization.yaml)은 이 Deployment 하나만 관리한다. 기존 `feedback-6ac79500-service`는 별도 관리 대상이다.

> **배포 전 필수 확인** — 기존 체크포인트가 없거나 Kafka 보존 범위를 벗어났다면 교체를 중단한다. 새 쿼리는 기본적으로 `earliest`에서 시작할 수 있다. 빈 경로로 우회하거나 체크포인트를 삭제하지 않는다.

## 유지할 설정

| 항목 | 값 |
|---|---|
| 실행 ID / 컨테이너 | `feedback-bronze-1216` / `feedback` |
| 실행 방식 | Spark Structured Streaming, 30초 주기, 트리거당 최대 50,000 오프셋 |
| 교체 방식 | `Recreate`, 복제본 1개. 동일 체크포인트에 두 작업이 동시에 쓰지 않도록 한다. |
| Delta 테이블 | `s3a://team5-shop-test/silver/shop_events/feedback-bronze-1216/bronze_feedback` |
| Spark 체크포인트 | `s3a://team5-shop-test/checkpoints/data08-crossvm/feedback-6ac79500/feedback/feedback-bronze-1216/checkpoint` |
| PVC의 경로 기록 | `/state/feedback/feedback-bronze-1216/` 아래의 `checkpoint.location.json`, `feedback-storage-contract.json` |

체크포인트 경로 중간의 `feedback-6ac79500`은 기존 저장 경로의 일부다. 이전 서비스를 중지해도 이 경로를 보존한다. 실행 ID, 테이블명, 토픽과 저장 경로를 함께 유지한다.

## 1. 배포 전 점검

아래 명령은 저장소 루트에서 대상 클러스터에 연결된 관리 계정으로 실행한다. 먼저 현재 컨텍스트와 기존 리비전을 기록한다. 이미지 태그와 digest는 [deployment.yaml](deployment.yaml)에서 확인한다. Spark 이미지 안의 코드를 사용하므로 이전 Python 코드용 ConfigMap 마운트를 다시 추가하지 않는다.

```sh
kubectl config current-context
kubectl kustomize infra/srcs/kubernetes/feedback
kubectl -n default get deploy feedback-bronze-1216 feedback-6ac79500-service
kubectl -n default rollout history deployment/feedback-bronze-1216
kubectl -n default get configmap/delta-storage secret/delta-rustfs-credentials secret/team5-dockerhub pvc/delta-state
kubectl -n default exec deploy/feedback-bronze-1216 -c feedback -- cat /state/feedback/feedback-bronze-1216/checkpoint.location.json /state/feedback/feedback-bronze-1216/feedback-storage-contract.json
kubectl -n default diff -k infra/srcs/kubernetes/feedback
```

- `delta-state`가 Bound이고 Hadoop 설정 `core-site.xml`, RustFS 인증 파일 `rustfs-spark.jceks` 및 이미지 가져오기 권한이 준비되어야 한다. Secret 값은 로그에 남기지 않는다.
- `kubectl diff` 종료 코드 0은 동일, 1은 차이 있음, 그 외는 오류다. 대상·경로·권한에 예상 밖의 변경이 있으면 진행하지 않는다.
- RustFS 체크포인트의 `metadata`에서 쿼리 ID를 기록한다. 가장 큰 숫자의 `commits/N`과 **같은 번호**의 `offsets/N`에서 파티션별 다음 읽기 위치를 기록한다. 더 높은 번호의 offsets 파일만 있으면 처리 중인 배치일 수 있다.
- Kafka에서 같은 파티션의 시작 위치와 `read_committed` 기준 끝 위치를 조회한다. 모든 파티션에서 시작 ≤ 저장 위치 ≤ 끝이어야 한다. 파티션이 다르거나 파일이 누락되면 원인을 먼저 확인한다. 위치 차이는 이벤트 누락 건수와 구분한다.

## 2. 승인 후 교체

교체 중 적재가 잠시 멈춘다. 동일한 배포를 수동 명령과 자동 동기화로 동시에 변경하지 않는다. 다음은 수동 배포가 승인된 경우에만 사용한다.

```sh
kubectl -n default apply -k infra/srcs/kubernetes/feedback
kubectl -n default rollout status deployment/feedback-bronze-1216 --timeout=10m
kubectl -n default get pods -l app=feedback-bronze-1216 -o wide
kubectl -n default logs deployment/feedback-bronze-1216 -c feedback --since=10m --tail=200
```

## 3. 재개 및 적재 검증

1. 교체한 파드가 1/1 Ready이고 지정한 이미지로 실행 중인지 확인한다. 로그에서 인증, 스키마, 체크포인트 오류를 확인한다.
2. 기존 쿼리 ID와 저장 경로가 유지되는지 확인한다. 교체 전후 파티션별 위치가 후퇴하지 않아야 한다. 입력이 없으면 새 배치가 생성되지 않을 수 있으므로 신규 이벤트로 검증한다.
3. 데이터 담당자와 함께 노출·클릭·예측 이벤트의 식별자와 Kafka 파티션·오프셋을 기록한다. 해당 구간의 커밋이 완료된 뒤 같은 재생 ID의 Delta 기록과 대조해 누락·중복이 각각 0건인지 확인한다.
4. 기존 입력이 모두 반영됐는지 각 파티션의 커밋 위치를 검증 구간 종료 시점의 Kafka 끝 위치와 비교한다. 일 배치와 재학습의 입력이 `bronze_feedback`인지 확인한다.

## 4. 기존 서비스 중지 및 복구

신규 적재 검증과 전환 승인이 모두 끝난 뒤에만 기존 서비스의 복제본 수를 기록하고 아래 명령으로 중지한다. 이 단계는 신규 Deployment 배포에 포함되지 않는다.

```sh
kubectl -n default scale deployment/feedback-6ac79500-service --replicas=0
kubectl -n default get deploy feedback-6ac79500-service feedback-bronze-1216
```

기존 서비스가 0/0, 신규 서비스가 1/1인지 확인한다. 중지 시각, PR 번호, 쿼리 ID, 처리 위치와 검증 결과를 [데이터 담당 작업 항목](https://explore-york-mask-involve.trycloudflare.com/team3/browse/MLO01T5R-272)에 공유한다.

교체 실패 시 기존 서비스 중지를 보류한다. 현재 로그와 리비전을 확보하고 이전 이미지·ConfigMap 및 데이터 스키마 호환성을 확인한다. 복구 승인 후 아래 명령의 `REVISION`을 기록한 번호로 바꿔 실행한다.

```sh
kubectl -n default rollout undo deployment/feedback-bronze-1216 --to-revision=REVISION
kubectl -n default rollout status deployment/feedback-bronze-1216 --timeout=10m
```

롤백은 파드 설정만 되돌린다. Delta 데이터, 스키마, 체크포인트는 되돌리지 않는다. 복구 후 3절을 반복한다. 기존 서비스까지 중지했다면 필요 시 별도 승인 후 해당 서비스의 복제본을 중지 전 수로 복원한다.
