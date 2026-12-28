# 구매 전환 API와 공유 저장소 운영 기록

Plane [4주-인프라-04](https://explore-york-mask-involve.trycloudflare.com/team3/projects/81e08c8d-b01a-47e4-a7ab-8d97691bfccd/issues/9c054318-8162-49fe-b349-efbe5738c13e) · GitHub #313 · 2026-12-16 KST · On-Premises · `default`

## 1. 구매 전환 모델 배포 이력과 동기화 점검

12월 16일 16:47:27~16:47:42에 공용 `backend` Deployment를 리비전 21에서 22로 순차 교체했다. 당시 이미지 `api-sha-699a3c2`와 추천 설정을 유지하고 FastAPI의 환경변수·볼륨 마운트·볼륨 목록만 변경했다. 교체 중 3초 간격 조회에서 사용 가능한 파드는 2개였다. 각 파드에서 실제 HTTP 응답과 별도 프로세스의 모델 계산을 구분해 확인했다.

**후속 배포 기록** — 이후 `api-sha-27e1cbd` 배포에서 RustFS 환경변수가 남아 있는 상태로 `conversion-models` PVC 마운트가 다시 추가된 것을 확인했다. 아래 표와 파드별 검증 결과는 리비전 22 기준이다. 다음 배포 후에는 모델 버전과 함께 실제 파드의 볼륨도 확인한다.

**다음 Argo CD 동기화 전에 확인할 사항** — 이번 전환은 클러스터에 직접 적용했다. 작업 당시 Argo CD의 `backend`는 `dev`의 `infra/srcs/kubernetes/backend`를 사용하고 자동 동기화가 꺼져 있었다. `dev`의 `0839401`은 PVC를 참조한다. [배포 원본](../../srcs/kubernetes/backend/deployment.yaml)의 RustFS 변경이 `dev`에 반영되기 전에 기존 배포 원본을 동기화하면 PVC 마운트가 다시 생길 수 있다. 동기화 전 Argo CD Diff에서 아래 네 값과 이미지, PVC 참조 여부를 확인한다.

| 항목 | 값 |
|---|---|
| CONVERSION_BUNDLE_BUCKET | `team5-shop-test` |
| CONVERSION_CURRENT_KEY | `models/retraining/conversion_model/current.json` |
| CONVERSION_S3_ENDPOINT_URL | `http://192.168.0.83:9000` |
| CONVERSION_BUNDLE_REFRESH_SECONDS | `5` |
| 접속 계정 | `backend-env` Secret의 읽기 계정. [구매 모델 정책](../../srcs/support/rustfs/team5-conversion-model-read.json)에 지정된 경로에만 구매 모델 읽기 허용 |
| 기존 저장소 | `CONVERSION_MODEL_DIR`, `/models/conversion` 마운트 및 `conversion-models` 볼륨 참조를 제거했다. PVC 자체는 복구용으로 Bound 상태를 유지했다. |

- 교체 후 `backend-7fbc95dc58-d8d9p`(k8s-01), `backend-7fbc95dc58-g68v5`(k8s-03) 모두 Ready. Service 주소 2개 확인.
- 두 파드의 `/internal/model-version/conversion_model`과 `/internal/model-version/rec_model`은 각각 HTTP 200이었다. 전환 전후 구매 모델 `conversion-2026.12.03-1`, 추천 모델 `rec-2026.12.10-2`와 각 묶음 해시가 일치했다.
- 구매 모델 묶음 SHA-256은 `e6d348dc36da8ee6cadac998034378025c4f2efc5ee816fc6dd36220bc9aacc3`이다. 모델 파일의 SHA-256과 묶음의 SHA-256은 별도 값이다.
- 각 파드 안에서 별도 Python 프로세스로 같은 묶음을 다시 열고 102 조회 → 104 장바구니 추가를 계산했다. 두 결과 모두 구매 확률 `0.13299370166339736`, 쿠폰 대상 `true`였다. 이 검증 프로세스에서만 DB·Kafka 연결을 끄고 예측 기록과 이벤트를 생성하지 않았다.

관리 PC 또는 컨트롤 플레인의 kubectl에서 아래와 같이 각 파드를 직접 검사한다. 출력되는 파드별 PVC 이름에 `conversion-models`가 없어야 한다. 인증 토큰은 파드 안에서만 읽는다.

```bash
set -eu
kubectl -n default rollout status deployment/backend --timeout=180s
kubectl -n default get endpointslice -l kubernetes.io/service-name=backend
kubectl -n default get pvc conversion-models
for p in $(kubectl -n default get pods -l app=backend -o name); do
  echo "$p"
  kubectl -n default get "$p" -o jsonpath='{.spec.volumes[*].persistentVolumeClaim.claimName}{"\n"}'
  kubectl -n default exec -i "$p" -c fastapi -- python -B - <<'PY'
import json, os, pathlib, urllib.request
assert not os.getenv("CONVERSION_MODEL_DIR")
assert os.environ["CONVERSION_CURRENT_KEY"] == "models/retraining/conversion_model/current.json"
token = pathlib.Path("/run/secrets/recommendation_token").read_text().strip()
for name in ("conversion_model", "rec_model"):
    req = urllib.request.Request("http://127.0.0.1:8000/internal/model-version/" + name,
                                 headers={"Authorization": "Bearer " + token})
    with urllib.request.urlopen(req, timeout=5) as resp:
        data = json.load(resp)
        print(resp.status, data[name + "_version"], data["bundle_sha256"])
PY
done
```

문제가 생기면 위 버전 응답, 파드 이벤트, 읽기 계정의 `current.json`과 해당 `bundle_key` 접근을 확인한다. 복구가 필요하면 `kubectl -n default rollout history deployment/backend`에서 이전 리비전이 PVC 버전인지, 그 뒤에 다른 배포가 없는지, PVC와 NFS가 정상인지 먼저 확인한다. 이번 리비전 22만 되돌리는 경우의 명령은 `kubectl -n default rollout undo deployment/backend --to-revision=21`이다. 복구 후에도 위의 HTTP 버전과 서비스 주소를 다시 확인한다. PVC 방식에서는 스크립트의 RustFS 환경변수 검사 두 줄을 제외한다.

## 2. NFS 서버와 PVC

서버는 `192.168.0.229`(Kubernetes 노드 `k8s-01`, VM 호스트명 `k8s-server`)이다. 두 디스크 모두 ext4이며 루트 디스크 `/dev/sda2`와 분리돼 있다. 장치명은 부팅 시 달라질 수 있어 `/etc/fstab`은 UUID를 사용한다.

| 구분 | Spark | Airflow |
|---|---|---|
| 실제 디스크 | `/dev/sdb` 25 GiB | `/dev/sdc` 12 GiB |
| 서버 마운트와 NFS 내보내기 | `/srv/nfs/delta-state` | `/srv/nfs/airflow-shared` |
| 소유 UID:GID, 모드 | `185:0`, `0755` | `1000:1000`, `2775` |
| fstab 옵션 | `defaults,nofail 0 2` | `defaults 0 2` |
| exports.d 파일 | `team5-delta-state.exports` | `team5-airflow-shared.exports` |
| PV → PVC | `onprem-delta-state` → `delta-state` | `onprem-airflow-shared` → `airflow-shared` |
| PV·PVC 선언 용량 | 9 GiB | 10 GiB |
| 파드 내부 | `/state` | `/opt/airflow/shared` |
| 사용처 | Spark 판정·Delta 적재·일 마감 등 | Airflow API·스케줄러·DAG 처리기·태스크 템플릿 |

두 PVC는 모두 `ReadWriteMany`, `Bound`다. PV는 `Retain`, 마운트는 `nfsvers=4.1,hard`다. 이 NFS 구성에서 PVC 선언 용량은 파일시스템 사용 한도가 아니다. 12월 16일 Spark 디스크는 약 11.57 GiB가 사용 중이었다. 여유 공간은 서버의 `df`로 확인한다.

### 동일 구성을 복구하는 순서

1. .229에서 `lsblk -f`와 `sudo blkid`로 기존 데이터 디스크를 식별한다. 기존 디스크를 포맷하지 않는다. 새 서버라면 NFS 서버 패키지 `nfs-kernel-server`, 각 워커에는 `nfs-common`이 필요하다.
2. 위 두 마운트 디렉터리를 만들고 각 디스크의 실제 UUID로 `/etc/fstab`에 `UUID=<UUID> <마운트경로> ext4 <표의 옵션>`을 한 줄씩 등록한다. `sudo systemctl daemon-reload` 후 미연결 디스크만 `sudo mount <마운트경로>`로 연결한다. `findmnt --mountpoint <마운트경로>`로 디스크를 확인한 뒤 신규 디렉터리에만 위 소유자와 모드를 설정한다. 기존 데이터에 재귀 권한 변경을 하지 않는다.
3. `/etc/exports.d/`의 각 파일에는 다음 형식으로 한 줄씩 작성한다. `<경로>`에 표의 서버 마운트를 넣는다.

```text
<경로> 192.168.0.229(rw,sync,no_subtree_check,root_squash) 192.168.0.230(rw,sync,no_subtree_check,root_squash) 192.168.0.231(rw,sync,no_subtree_check,root_squash) 192.168.0.232(rw,sync,no_subtree_check,root_squash)
```

4. 두 디스크가 실제로 마운트된 것을 확인한 뒤 `sudo systemctl enable --now nfs-server`, `sudo exportfs -ra`, `sudo exportfs -v` 순서로 확인한다. `systemctl show nfs-server -p RequiresMountsFor`에는 두 경로가 모두 있어야 한다.
5. 관리 노드에서 `kubectl get pv onprem-delta-state onprem-airflow-shared`와 `kubectl -n default get pvc delta-state airflow-shared`로 기존 리소스를 확인한다. 아래 예시는 PV와 PVC가 **모두 없는 신규 클러스터**에서 사용한다. 어느 한쪽이라도 남아 있으면 기존 바인딩부터 확인한다.

```bash
set -eu
for name in delta-state airflow-shared; do
  case "$name" in
    delta-state) size=9Gi ;;
    airflow-shared) size=10Gi ;;
  esac
  kubectl create -f - <<YAML
apiVersion: v1
kind: PersistentVolume
metadata:
  name: onprem-$name
spec:
  capacity: {storage: $size}
  volumeMode: Filesystem
  accessModes: [ReadWriteMany]
  persistentVolumeReclaimPolicy: Retain
  storageClassName: ""
  claimRef: {namespace: default, name: $name}
  mountOptions: [nfsvers=4.1, hard]
  nfs:
    server: 192.168.0.229
    path: /srv/nfs/$name
---
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: $name
  namespace: default
spec:
  storageClassName: ""
  volumeName: onprem-$name
  accessModes: [ReadWriteMany]
  resources:
    requests:
      storage: $size
YAML
done
```

## 3. Spark의 RustFS 접속 파일

- 객체 저장소는 `192.168.0.83:9000`이다. Spark용 접속 파일의 배포 원본은 Kubernetes `default/delta-rustfs-credentials` Secret의 `rustfs-spark.jceks` 키다. 12월 7일 생성됐고 현재 파일 크기는 1,024바이트다.
- Kubernetes는 드라이버가 실행되는 워커의 tmpfs에 이 파일을 투영한다. 파드 경로는 `/etc/delta-credentials/rustfs-spark.jceks`이며 읽기 전용이다. .229의 두 NFS 디스크에 원본을 두지 않는다. Secret 값은 Git에 저장하지 않는다.
- `default/delta-storage` ConfigMap의 `core-site.xml`을 `/opt/hadoop/conf/core-site.xml`에 마운트한다. `hadoop.security.credential.provider.path` 값은 `jceks://file/etc/delta-credentials/rustfs-spark.jceks`다.
- 12월 16일 `spark-decision`, `live-spark-decision`, `delta-loader` 드라이버의 마운트 파일과 Secret의 바이트 해시가 모두 일치했다. Delta 드라이버의 Hadoop CredentialShell에서 두 별칭도 확인했다.
- FastAPI는 `backend-env`, Airflow 학습 태스크는 `airflow-model-access` Secret을 사용한다. Spark JCEKS를 이들 계정에 복사하지 않는다.

### 접속 파일 신규 생성

Hadoop CLI와 kubectl이 있는 관리용 Linux 환경에서 Spark 전용 계정의 두 값을 각각 입력한다. 입력값을 명령 인자나 터미널 기록에 남기지 않는다. 아래는 **Secret이 없는 경우**의 생성 절차다. 이미 있으면 교체하지 않고 먼저 아래 읽기 확인을 실행한다. 기존 Secret이 있으면 `kubectl create`가 실패하도록 했다.

```bash
(
  set -eu
  umask 077
  work=$(mktemp -d /dev/shm/team5-jceks.XXXXXXXX)
  trap 'rm -f -- "$work/rustfs-spark.jceks" "$work/.rustfs-spark.jceks.crc"; rmdir -- "$work"' EXIT
  file="$work/rustfs-spark.jceks"
  provider="jceks://file$file"
  hadoop credential create fs.s3a.access.key -provider "$provider"
  hadoop credential create fs.s3a.secret.key -provider "$provider"
  hadoop credential list -provider "$provider"
  kubectl -n default create secret generic delta-rustfs-credentials \
    --from-file="rustfs-spark.jceks=$file"
)
```

사용 중인 Spark 이미지에서 별칭만 확인하는 명령이다. 키 값과 Secret YAML은 로그에 출력하지 않는다.

```bash
kubectl -n default exec deploy/delta-loader -c driver -- \
  java -Xmx96m -cp '/opt/spark/jars/*' org.apache.hadoop.security.alias.CredentialShell \
  list -provider jceks://file/etc/delta-credentials/rustfs-spark.jceks
```

## 4. 실제 재부팅 이후 복구 증거

12월 16일에 .229의 직전 실제 부팅 이력과 재부팅 전 체크섬을 대조했다. Spark·일 마감이 공유 저장소를 사용 중이어서 이번 점검에서 새 재부팅은 실행하지 않았다. 이 결과는 재기동 후 재연결과 표본 보존에 대한 것이다. 재부팅 중 무중단 처리나 모든 데이터의 무손실을 뜻하지 않는다.

| 2026-12-15 KST | .229 시스템 기록 |
|---|---|
| 14:38:58 | `uptime -s` 부팅 시각. 부팅 ID `dc7ba9e1-0640-4d4c-8229-486eb589d04a` |
| 14:39:02 | 두 ext4 마운트 활성화 |
| 14:39:04 | `nfs-server` 활성화. 두 마운트 모두 `RequiresMountsFor`에 포함 |
| 14:39:15 | `kubelet` 활성화 |

`nfs-server`, `containerd`, `kubelet`이 모두 enabled·active였다. 12월 16일 별도 워커의 파드 두 개에서 실제 NFS 주소, 디렉터리 쓰기 권한, 재부팅 전 파일의 SHA-256을 확인했다. 각 해시는 .229에서 직접 읽은 결과와도 일치했다.

| 표본 | 재부팅 전 체크섬 출처 | 파드에서 확인한 SHA-256 |
|---|---|---|
| Delta 적재 드라이버, k8s-04, 1,273,885바이트 | 12월 11일 `popular.json.sha256` | `466ca806f8d65f84fea34d8ff9fd6a6598c8546ce64c5793591ba0bf6ad0e7b2` |
| Airflow 스케줄러, k8s-02, 9,366바이트 | 12월 9일 `SHA256SUMS.txt`의 `recommendation/manifest.json` 항목 | `b90d7dca084f09b28b0d4bdceba85f9ca8c03ea3237fad7683a3e3ea68920a75` |

### 다음 부팅 후 확인 명령

.229에서 부팅 시각과 디스크가 연결된 순서를 확인한다.

```bash
uptime -s
cat /proc/sys/kernel/random/boot_id
for p in /srv/nfs/delta-state /srv/nfs/airflow-shared; do
  findmnt --mountpoint "$p"
  df -h "$p"
  systemctl show "$(systemd-escape -p --suffix mount "$p")" -p ActiveEnterTimestamp
done
systemctl show nfs-server -p RequiresMountsFor -p ActiveEnterTimestamp
systemctl is-active nfs-server containerd kubelet
```

관리 노드에서 실제 파드의 마운트와 두 표본을 대조한다. 재시험 시 보존 기간이 지나 파일이 정리됐다면 재부팅 전에 다른 표본의 경로와 체크섬을 별도로 기록한다.

```bash
set -eu
kubectl -n default get pvc delta-state airflow-shared
kubectl -n default exec deploy/delta-loader -c driver -- sh -ec '
  grep "^192.168.0.229:/srv/nfs/delta-state /state nfs4 " /proc/mounts
  test -w /state
  cd /state/batch/data01-publisher-20261209/staged/rehearsal-20261210/2019-11-02T000000Z
  printf "%s  popular.json\n" "$(cat popular.json.sha256)" | sha256sum -c -
'
kubectl -n default exec deploy/airflow -c scheduler -- sh -ec '
  grep "^192.168.0.229:/srv/nfs/airflow-shared /opt/airflow/shared nfs4 " /proc/mounts
  test -w /opt/airflow/shared
  cd /opt/airflow/shared/inputs/ml277-official-20261209-v1
  grep "  recommendation/manifest.json$" SHA256SUMS.txt | sha256sum -c -
'
```

두 표본 모두 `OK`여야 한다. PVC가 Bound여도 파일이 읽히지 않으면 서버의 실제 디스크, NFS 내보내기와 워커의 마운트 이벤트 순으로 확인한다. 마운트가 빠진 빈 디렉터리에 데이터를 새로 쓰거나 PVC를 삭제하지 않는다.
