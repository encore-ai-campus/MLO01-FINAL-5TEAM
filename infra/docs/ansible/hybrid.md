# #432 하이브리드 학습 EC2와 VM의 SSH 역방향 터널

온프레미스 워커 VM 한 대가 배스천을 거쳐 프라이빗 학습 EC2로 SSH 연결을 연다. Ansible은 최초 설치와 변경을 맡는다. 웹 서비스, 기존 Airflow, MLflow, PostgreSQL, RustFS는 VM에 유지한다.

- 터널만 수동으로 사용하면 2~4절을 따른다.
- Airflow에서 학습·비교만 보내면 2절과 3절의 변수 준비 후 5.2절부터 진행한다.
- **Airflow가 전원과 터널까지 제어하려면 5.5절을 먼저 읽고 5.2절과 5.3절의 옵션을 함께 적용한다.** 매 회차 Ansible을 실행할 필요는 없다.

~~~text
연결 시작    온프레미스 워커 VM ── TCP 22 ──▶ 배스천 ── TCP 22 ──▶ 학습 EC2
내부 서비스  학습 EC2의 127.0.0.1 ── 기존 SSH 세션 ──▶ VM ──▶ 내부 서비스
원격 실행    Airflow 태스크 ──▶ VM의 루프백 ── 기존 SSH 세션 ──▶ EC2 Docker
~~~

## 1. #430 인프라와 사전 조건

- 배스천이 포함된 hybrid 환경을 사용한다. 배스천의 TCP 22 허용 주소인 `admin_cidr`가 VM의 실제 송신 공인 IPv4 /32와 일치해야 한다. 관리 PC의 송신 주소도 허용되어야 한다. 배스천에서 프라이빗 EC2까지는 기존 TCP 22 규칙을 사용한다. 서비스 포트의 외부 공개, UDP 규칙, 강의장 공유기 포트포워딩은 필요 없다. 학습 EC2의 패키지·이미지 다운로드 경로는 별도로 필요하다.
- 관리 PC에서 최신 `hosts.generated.json`의 EC2 주소와 SSH ProxyJump를 확인한다. 삭제·재생성 뒤에는 두 서버의 SSH 호스트 키를 신뢰할 수 있는 경로로 확인한다. 관리 접속은 기존 키와 호스트 키 검사를 사용한다. 선택한 VM과 AWS 두 호스트에 SSH 및 sudo 권한이 필요하다.
- 운영 중인 배스천을 공유한다면 전원 일정과 터널 계정을 함께 조율한다. 구성은 학습 서버 한 대와 VM 한 대를 대상으로 한다. 같은 배스천에 두 번째 구성을 적용하면 전용 계정의 키와 허용 목적지가 바뀐다.

## 2. 학습 서버와 이미지 준비

관리 WSL에서 #432의 `infra/srcs/ansible` 디렉터리를 기준으로 실행한다. #430과 GitOps 체크아웃이 같은 `.worktrees` 아래에 있는 경우다.

~~~bash
export ANSIBLE_CONFIG="$PWD/ansible.cfg"
ROOT="$(realpath ../../../..)"
INV="$ROOT/infra-430/infra/srcs/ansible/inventories/hybrid/hosts.generated.json"
RELEASE="$ROOT/MLO01-FINAL-5TEAM-GitOps/apps/airflow/worker-release.yaml"
ansible-playbook -i "$INV" playbooks/hybrid.yml --tags contract -e "hybrid_worker_release=$RELEASE"
ansible-playbook -i "$INV" playbooks/hybrid.yml -e "hybrid_worker_release=$RELEASE"
~~~

첫 명령은 입력만 검사한다. [hybrid.yml](../../srcs/ansible/playbooks/hybrid.yml)은 [사전 검사](../../srcs/ansible/playbooks/preflight.yml) 후 [학습 서버 역할](../../srcs/ansible/roles/hybrid_training/tasks/main.yml)로 Docker를 설치한다. [GitOps 릴리스](https://github.com/seonghyeonjo2/MLO01-FINAL-5TEAM-GitOps/blob/7a86eb9/apps/airflow/worker-release.yaml)에 고정된 커밋과 다이제스트의 이미지가 없을 때만 받는다. 비공개 이미지는 root Docker 인증 또는 Ansible Vault의 `hybrid_docker_user`와 `hybrid_docker_token`을 함께 사용한다. 인증 파일은 Git 밖에서 관리한다.

검사 컨테이너는 네트워크를 차단한 상태로 추천 및 구매 전환 워커 모듈만 불러온다. 학습을 실행하거나 결과를 등록하지 않는다.

## 3. 터널 최초 설치와 변경

[온프레미스 인벤토리](../../srcs/ansible/inventories/onprem/hosts.yml)의 워커 한 대를 선택한다. 아래 값은 예시다. 해당 VM에서 RustFS API와 HAProxy 쓰기 포트, MLflow ClusterIP에 접근 가능한지 확인한다. MLflow 주소는 온프레미스 클러스터에서 `kubectl -n default get service mlflow -o jsonpath='{.spec.clusterIP}'`로 확인한다.

~~~yaml
# $HOME/.config/team5/hybrid-site.yml
hybrid_vm: k8s-01
hybrid_rustfs_ip: "192.168.0.83"
hybrid_mlflow_ip: "10.96.0.20"
hybrid_haproxy_ip: "192.168.0.234"
~~~

~~~bash
SITE="$HOME/.config/team5/hybrid-site.yml"
ansible-playbook -i "$INV" playbooks/hybrid-link.yml -e "@$SITE" --tags contract
ansible-playbook -i "$INV" playbooks/hybrid-link.yml -e "@$SITE" -K
~~~

[hybrid-link.yml](../../srcs/ansible/playbooks/hybrid-link.yml)은 #430 인벤토리만 받고 배스천과 선택한 VM을 추가한다. `--limit`는 사용하지 않는다. VM에서 서비스가 동작 중이면 재설치를 중단한다. VM에서 전용 키를 생성하고 공개키만 AWS에 전달한다. 관리 연결에서 확인한 두 호스트의 공개키를 VM에 고정한다. 배스천과 EC2의 sshd 설정에는 `hybrid-tunnel` 계정 전용 Match 블록을 추가하고 검증 후 SSH를 다시 읽어 들인다. 이 계정으로 셸을 열 수 없다. 배스천은 학습 EC2의 TCP 22만 허용하고 학습 EC2는 다음 루프백 주소만 허용한다.

| EC2 내부 주소 | VM이 접속할 목적지 | 용도 |
|---|---|---|
| `127.0.0.1:9000` | `hybrid_rustfs_ip:9000` | RustFS API |
| `127.0.0.1:5000` | `hybrid_mlflow_ip:5000` | [MLflow 허용 Host](../../srcs/kubernetes/mlflow/components.yaml) 유지 |
| `127.0.0.1:5500` | `hybrid_haproxy_ip:5000` | PostgreSQL HAProxy 쓰기 경로 |

## 4. 터널 수동 제어

1. #430에서 배스천과 학습 EC2를 켠다. 주소나 호스트 키가 바뀌었으면 인벤토리를 갱신하고 3절을 재적용한다. 서버가 새로 만들어졌다면 2절도 다시 실행한다.
2. **선택한 VM**에서 시작한다. 설치나 VM 부팅만으로 연결되지 않는다.

~~~bash
sudo systemctl start hybrid-training-tunnel
sudo systemctl status hybrid-training-tunnel --no-pager
~~~

3. 관리 WSL에서 VM 서비스 상태와 EC2에서의 RustFS `/health/ready`, MLflow `/health`, PostgreSQL `pg_isready` 응답을 확인한다. 세 포트가 열려 있어도 실제 대상이 응답하지 않을 수 있다. 이 점검은 계정 권한이나 쓰기 성공을 보장하지 않는다.

~~~bash
ansible-playbook -i "$INV" playbooks/hybrid-link.yml -e "@$SITE" --tags verify
~~~

4. 학습 입력과 결과 업로드, MLflow 등록 및 DB 쓰기가 끝났는지 확인한 뒤 **같은 VM**에서 연결을 끊는다. 실행 중에 끊으면 진행 중인 서비스 요청도 중단된다.

~~~bash
sudo systemctl stop hybrid-training-tunnel
sudo systemctl is-active hybrid-training-tunnel   # inactive
~~~

연결은 자동으로 재시작하지 않는다. 장애 시 VM에서 `sudo journalctl -u hybrid-training-tunnel -n 50`으로 원인을 확인한 뒤 다시 시작하고 점검한다. TCP가 일시적인 손실을 재전송해도 긴 단절이나 프로세스 종료는 작업 실패로 이어질 수 있다. 쓰기 성공 여부가 불명확하면 실행 ID로 먼저 확인한다.

5. 수동 운영에서는 터널을 끊어도 서버는 켜져 있다. 운영자가 기존 인스턴스를 중지한다. 시험용 `down`은 인스턴스를 삭제하므로 중지 용도로 사용하지 않는다.

## 5. Airflow에서 학습과 비교만 보내기

**기본값은 `local`이다.** Ansible 설치, VM 터널 시작, Airflow의 실행 위치 선택은 독립적이다. 한 회차의 `training_location`을 `hybrid`로 정하면 아래 네 태스크만 선택될 때마다 학습 EC2에서 Docker로 실행된다. 조건 검사에서 건너뛴 단계는 컨테이너를 만들지 않는다.

| 태스크 | local | hybrid |
|---|---|---|
| `rec_model.train`, `rec_model.compare` | VM 워커 | AWS에서 추천 재학습·비교 |
| `conversion_model.train`, `conversion_model.compare` | VM 워커 | AWS에서 구매 전환 재학습·비교 |
| 나머지 단계 | VM | VM에서 입력 준비, 조건 확인, 관계 적재, 등록·검증·적용 |

VM의 Airflow 태스크 파드는 원격 실행 중에도 입력과 결과를 주고받으며 기다린다. [Airflow 정책](../../srcs/ansible/roles/hybrid_link/files/airflow/airflow_local_settings.py)은 `common_model_retraining`의 전달 파드와 선택적으로 추가한 전원 제어 파드를 구분한다.

| 대상 | CPU 요청 | 메모리 요청 | 메모리 상한 |
|---|---|---|---|
| `hybrid`의 두 모델 학습·비교 전달 파드 | 1500m | **1Gi** | 10Gi |
| `hybrid`에서 `--power`로 추가한 시작·종료 파드 | 1500m | **1Gi** | 10Gi |
| `local` 또는 미지정, `hybrid`의 나머지 13개 태스크 | 1500m | 7Gi | 10Gi |

메모리 요청량은 Kubernetes가 스케줄링에 사용하는 값이다. 로컬 데이터 준비와 관계 적재는 과거 VM 실행에서 각각 최대 5,926Mi와 5,661Mi를 기록했다. 해당 파드와 기존 등록·적용 자원 설정은 그대로 유지한다. 전송 모듈은 네 전달 태스크에만 마운트한다. 시작 태스크도 준비 확인용으로 전달 SSH 키를 사용한다. 정책이나 코드가 없으면 원격 실행은 실패한다. 같은 태스크가 원격 오류로 실패해도 로컬 학습을 자동으로 호출하지 않는다. 재시도는 같은 실행 위치를 사용한다. 별도 수동 실행이나 별도 관리하는 #283 DAG의 중복은 이 분기의 제어 범위 밖이다.

### 5.1. 학습 주기와 전원

`replay_automation`이 활성화되면 매분 Redis 재생 시각을 확인한다. 외부 ConfigMap `airflow-training`의 `REPLAY_FIRST_CUTOFF_UTC`와 `REPLAY_INTERVAL_HOURS`가 기준이다. 자동화 DAG는 최초 생성 시 일시정지 상태다. 기존 실행과 예약, 입력 및 품질 확인 결과에 따라 시작이 늦어지거나 건너뛸 수 있다.

| 설정한 재생 간격 | 10배속을 계속 유지할 때의 실제 간격 |
|---|---|
| 시연 예시 6시간 | 36분 |
| 하루 24시간 | 2시간 24분 |

실제 값은 해당 클러스터에서 다음 명령으로 확인한다.

~~~bash
kubectl -n default get configmap airflow-training -o jsonpath='{.data.REPLAY_INTERVAL_HOURS}{"\n"}{.data.REPLAY_TRAINING_LOCATION}{"\n"}'
~~~

전원 자동 제어를 사용하면 학습 입력이 준비된 회차에만 Airflow가 기동을 요청하고, 결과를 회수한 뒤 정리한다. #430의 최대 가동 시간은 장애 시 안전장치다. 별도의 고정 시각 중지 작업을 겹쳐 두면 재시도나 결과 회수가 중단될 수 있다. 수동 운영에서는 먼저 배스천과 학습 EC2를 켜고 VM에서 터널을 연다.

### 5.2. Ansible 설치

2절을 마친 뒤 3절의 VM·서비스 설정 파일을 준비한다. **Airflow 실행까지 사용할 때는 3절의 기본 설치 명령을 다음 명령으로 대체한다.** 관리 WSL의 같은 셸에서 실행한다. 터널이 열려 있다면 진행 중인 작업을 확인한 뒤 먼저 닫는다.

~~~bash
SITE="$HOME/.config/team5/hybrid-site.yml"
DIR="$HOME/.config/team5/airflow-hybrid"
install -d -m 700 "$DIR"
test -e "$DIR/id_ed25519" || ssh-keygen -q -t ed25519 -N '' -f "$DIR/id_ed25519"
LINK=(-i "$INV" playbooks/hybrid-link.yml -e "@$SITE" -e hybrid_dispatch=true
      -e "hybrid_worker_release=$RELEASE" -e "hybrid_dispatch_public_key=$DIR/id_ed25519.pub"
      -e "hybrid_dispatch_client_dir=$DIR")
ansible-playbook "${LINK[@]}" --tags contract
ansible-playbook "${LINK[@]}" -K
~~~

VM에서 4절의 서비스를 시작하고 관리 WSL에서 `ansible-playbook "${LINK[@]}" --tags verify`로 기존 세 서비스와 VM 루프백의 SSH 응답을 점검한다. 워커 파드에서 선택한 VM의 TCP 22에 접근할 수 있어야 한다. VM이 기존 배스천 연결을 통해 **VM의 127.0.0.1:15422**를 학습 EC2의 127.0.0.1:22에 연결한다. VM과 EC2에서 별도 `hybrid-dispatch` 계정에 점프 또는 고정 명령 실행만 허용한다. EC2 계정은 Docker 그룹에 속하므로 전용 개인키와 Secret 접근 권한을 엄격하게 관리한다. 터널용 개인키는 VM 밖으로 복사하지 않는다.

### 5.3. 독립된 GitOps 후보 생성과 검사

[render.py](../../srcs/ansible/roles/hybrid_link/files/airflow/render.py)는 GitOps `apps/airflow`를 출력 폴더의 `base/`로 복사한다. [Kustomize 오버레이](../../srcs/ansible/roles/hybrid_link/files/airflow/kustomization.yaml)는 공통 재학습과 재생 트리거 두 파일을 병합한다. 승인된 세 DAG의 파일명, 백업 DAG, 7Gi 워커 템플릿, 릴리스, RBAC, PVC는 유지한다. API와 스케줄러에만 `airflow_local_settings.py`를 연결한다. 해당 파일이 이미 있다면 덮어쓰지 않고 기존 정책과 통합해야 한다.

현재 VM에서는 **`--preserve-trial-279`를 생성과 검증 양쪽에 사용한다.** [시험 환경 보존 패치](../../srcs/ansible/roles/hybrid_link/files/airflow/trial-279.yaml)는 외부 `trial-279-dag-source`와 `trial-279-templates`를 연결하고 기존 스케줄러의 `default,ml-trial-279` 범위를 유지한다. 외부 ConfigMap이나 권한을 생성하지 않는다. 전환 전에 두 ConfigMap과 `ml-trial-279`의 `trial-279-scheduler` RoleBinding을 확인한다. #279가 없는 환경에서만 아래 두 명령의 옵션을 생략한다.

관리 WSL의 `infra/srcs/ansible`에서 2절의 `RELEASE`로 실행한다. `kubectl kustomize`는 로컬에서 파일만 렌더링한다.

~~~bash
HYBRID="$PWD/roles/hybrid_link/files/airflow"
out="$(mktemp -d)"
python3 -B "$HYBRID/render.py" "$(dirname "$RELEASE")" "$out/airflow" --preserve-trial-279
kubectl kustomize "$out/airflow/base" > "$out/base.yaml"
kubectl kustomize "$out/airflow" > "$out/candidate.yaml"
cp "$HYBRID/verify_pods.py" "$out/"
control="$(python3 -c 'import sys,yaml; print(next(d for d in yaml.safe_load_all(open(sys.argv[1])) if d["kind"]=="Deployment" and d["metadata"]["name"]=="airflow")["spec"]["template"]["spec"]["containers"][0]["image"])' "$out/base.yaml")"
docker run --rm --network=none --pull=never -v "$out:/check:ro" --entrypoint python3 "$control" \
  -B /check/verify_pods.py /check/base.yaml /check/candidate.yaml --preserve-trial-279
~~~

[파드 검사](../../srcs/ansible/roles/hybrid_link/files/airflow/verify_pods.py)는 고정한 제어 이미지에서 실제 Airflow 정책과 Kubernetes PodGenerator를 불러온다. 기본·로컬·하이브리드 세 모드에서 17개 태스크의 요청량, 상한, 워커 이미지와 마운트를 검사한다. `--power`로 생성하면 19개 태스크의 구성과 전원 함수 호출도 확인한다.

**운영 반영 전 확인할 사항**

- Jenkins는 승인된 일반 DAG 3개만 승격한다. 생성물을 원본에 복사하거나 기존 Argo CD 앱과 동시에 같은 리소스를 동기화하지 않는다. 승인된 기본 앱이 바뀔 때 오버레이를 다시 만들고 검증하는 절차가 필요하다. #432의 Ansible 파일 변경만으로는 Jenkins가 이 오버레이를 배포하지 않는다.
- 2026-12-28 조회 시 실제 Argo CD의 `airflow` 앱은 `dev`의 `infra/srcs/kubernetes/airflow`를 추적했다. 기존 `airflow-dag`와 Deployment가 `OutOfSync`였다. 출력 후보는 새 GitOps 앱 구조를 전제로 하므로 기존 패치와 외부 설정의 소유권을 대조한 후 전환한다. 기존 Deployment의 교체 전략은 `Recreate`다.
- #279와 #283의 외부 시험 파일, 실행 ID, Redis 시계와 만료 시간, 두 마감 자료에는 변경이 없다. 검수 중인 시험 회차를 자동화 테스트에 사용하지 않는다. 별도 실험과 공통 재학습의 실행·대기·재시도를 확인한 뒤 배포 시점을 정한다.
- 워커 버전 교체 시 같은 커밋과 이미지 다이제스트로 2절과 5.2절도 다시 적용한다. EC2와 워커 버전이 다르면 실행이 거부된다.

실제 사용 시 관리 WSL에서 대상 컨텍스트를 확인하고 전용 Secret을 준비한다. 개인키나 Secret YAML은 Git에 남기지 않는다. 서버 교체 후에는 호스트 키를 검증하고 Secret도 갱신한다.

~~~bash
kubectl -n default create secret generic airflow-hybrid-ssh \
  --from-file="$DIR/id_ed25519" --from-file="$DIR/known_hosts" --from-file="$DIR/config" \
  --dry-run=client -o yaml | kubectl -n default apply -f -
~~~

- 수동 실행은 기존 `common_model_retraining` 요청 전체에 `"training_location": "hybrid"`를 추가한다. 생략하면 로컬이다.
- 재생 자동화는 기존 `airflow-training`에 `REPLAY_TRAINING_LOCATION=hybrid`를 설정한다. 값이 없으면 로컬이며 오타는 회차 예약 전에 거부한다. 시각·주기 설정은 그대로 유지한다.
- 로컬 전용으로 되돌릴 때는 다음 회차부터 `local`을 선택하고 진행 중인 원격 작업이 끝난 후 연결을 끊는다. 3절의 기본 설치를 다시 실행하면 작업 키와 학습 EC2의 실행 계정 Docker 권한도 회수된다.

### 5.4. 검증 범위

[실행 분기](../../srcs/ansible/roles/hybrid_link/files/airflow/dispatch.py)가 준비한 파일을 SSH로 전송한다. [학습 서버](../../srcs/ansible/roles/hybrid_link/files/airflow/execute.py)는 고정한 GitOps 이미지로 기존 학습·비교 함수를 네트워크 없이 호출한다. 실행 ID, 커밋, 후보 버전과 파일 크기·SHA-256을 점검하고 결과를 VM 공유 경로에 복원한다. 별도 모델 이미지나 상시 실행 API가 필요 없다. 이전 실행 복구와 독립 피처 실험은 로컬에서 진행한다.

관리 PC에서는 Python 3.11 이상으로 `python3 -B "$HYBRID/test_hybrid.py" -v`를 실행해 분기, 전송 손상, 파일 범위, 결과 불일치 처리를 확인할 수 있다.

#432 로컬 검증에서는 GitOps의 `36bd858` 워커 이미지와 소량의 합성 입력을 사용했다. 두 모델 모두 로컬과 모의 SSH 경로에서 후보 파일과 비교 결과를 만들었다. 교체 판정은 모두 보류(`defer`)였다. 모의 원격에서 비교 재시도와 터널 차단 시 오류도 확인했다. 전달용 컨테이너의 메모리 상한을 시험에서만 1Gi로 제한했으며 최대 약 119.4Mi를 기록했다. 운영 입력 전체에 대한 측정값은 아니다. 실제 AWS, 운영 PVC의 재생 입력, 전체 스케줄러와 MLflow 등록·배포는 검증하지 않았다.

### 5.5. 재학습 DAG에서 전원과 SSH 터널 제어

#### 최초 구성

1. #430에서 같은 환경의 최신 hybrid 인벤토리와 **전체 JSON 출력 두 개**를 받는다. 아래 예시는 관리 WSL의 저장소 밖에 저장한다. 권한을 제한하고 Terraform 상태 파일은 전달하지 않는다.

~~~bash
umask 077
POWER="$HOME/.config/team5/hybrid-power"
CONTROL="$POWER/control"
install -d -m 700 "$POWER" "$CONTROL"
test -e "$CONTROL/id_ed25519" || ssh-keygen -q -t ed25519 -N '' -f "$CONTROL/id_ed25519"
(cd "$ROOT/infra-430/infra/srcs/terraform" && bash infra.sh output --mode hybrid) > "$POWER/hybrid.json"
(cd "$ROOT/infra-430/infra/srcs/terraform" && bash infra.sh output --mode bastion) > "$POWER/bastion.json"
~~~

2. 5.2절의 `LINK` 배열을 만든 직후, 두 `ansible-playbook` 명령을 실행하기 **전**에 아래 인자를 추가한다. 재설치나 점검 때도 같은 설정을 사용한다.

~~~bash
LINK+=(-e hybrid_power=true -e "hybrid_power_file=$POWER/hybrid.json"
       -e "hybrid_bastion_file=$POWER/bastion.json" -e "hybrid_control_client_dir=$CONTROL")
~~~

   - hybrid의 `power_control.value`가 필수다. [계약 검사](../../srcs/ansible/roles/hybrid_link/files/airflow/power.py)는 학습 ID와 사설 IP, 배스천의 고정 EIP와 ProxyJump를 대조한다. 두 역할은 서울 리전의 같은 계정과 동일한 Airflow 인증 주체를 사용한다.
   - bastion의 `power_control.value`가 있으면 전용 배스천이다. 출력이 없거나 null이면 공유 배스천으로 처리하며 운영자가 켜 둔다. 배스천 파일 자체를 생략해도 공유로 동작하지만 이때는 EIP 대조가 생략된다. 배스천의 자동 공인 IP 할당이나 재할당은 사용하지 않는다.
   - 설치 중에는 양쪽 EC2가 켜져 있어야 한다. [VM 제어 계정](../../srcs/ansible/roles/hybrid_link/tasks/control.yml)은 지정한 터널의 시작·중지 권한만 갖는다. 터널 키와 작업 전달 키, 제어 키는 분리한다. 5.2절 점검 후 수동 터널을 닫고 최초 1회 학습 EC2와 전용 배스천을 중지한다. 공유 배스천은 유지한다.

3. `default` 네임스페이스에 5.3절의 `airflow-hybrid-ssh`와 아래 두 Secret을 준비한다. `$POWER/aws`는 별도로 준비한 0700 디렉터리다. #430의 `principal_arn`에 해당하는 인증 정보 파일만 넣는다. 임시 자격 증명에는 `AWS_SESSION_TOKEN`도 필요하다. 정리 시점까지 유효한 자격 증명을 공급하고 만료 전에 갱신한다. 기존 RustFS 키를 복사하지 않는다.

~~~bash
kubectl -n default create secret generic airflow-hybrid-control \
  --from-file="$CONTROL/id_ed25519" --from-file="$CONTROL/known_hosts" \
  --from-file="$CONTROL/config" --from-file="$CONTROL/power.json" \
  --dry-run=client -o yaml | kubectl -n default apply -f -
AUTH=(--from-file="$POWER/aws/AWS_ACCESS_KEY_ID" --from-file="$POWER/aws/AWS_SECRET_ACCESS_KEY")
if test -f "$POWER/aws/AWS_SESSION_TOKEN"; then
  AUTH+=(--from-file="$POWER/aws/AWS_SESSION_TOKEN")
fi
kubectl -n default create secret generic airflow-hybrid-aws "${AUTH[@]}" \
  --dry-run=client -o yaml | kubectl -n default apply -f -
~~~

4. 5.3절의 `render.py` 명령에만 `--power`를 추가한다. 검증한 후보를 GitOps의 단일 배포 경로로 반영하고, 다음 회차부터 `training_location=hybrid`를 선택한다. 기존 설치에 Ansible만 실행하면 DAG는 바뀌지 않는다. 시작·종료 파드에만 제어용 Secret 두 개가 연결된다. 온프레미스 워커에서 AWS STS·EC2 서울 리전 API로 HTTPS 연결이 가능해야 한다.

#### 회차별 동작과 장애 확인

1. [기존 DAG에 추가한 시작 태스크](../../srcs/ansible/roles/hybrid_link/files/airflow/power_dag.py)가 두 모델의 준비와 추천 관계 적재 성공을 기다린다. 기본·로컬 회차에서는 시작과 종료 태스크가 AWS·SSH 호출 없이 반환한다. 자동화 오버레이에서는 로컬도 두 비교와 종료 태스크가 모두 성공해야 등록한다.
2. [전원 제어 코드](../../srcs/ansible/roles/hybrid_link/files/airflow/lifecycle.py)가 대상별 IAM 역할을 맡고 ID·태그·주소와 중지 상태를 확인한다. [VM의 실행 예약](../../srcs/ansible/roles/hybrid_link/files/control.py)을 확보한 뒤 전용 배스천, 학습 EC2 순으로 기동한다. 이미 켜져 있는 제어 대상이나 수동 터널은 인수하지 않는다. EC2 상태 검사, SSH, 승인한 Docker 이미지, RustFS·MLflow·HAProxy 응답을 확인한다.
3. 두 모델의 학습·비교 결과를 VM으로 회수한다. 성공·실패 모두 `hybrid_stop`이 원격 태스크의 종료를 기다린 뒤 터널, 학습 EC2, 전용 배스천 순으로 정리한다. 중지 상태를 확인하고 앞 단계가 실패해도 다음 대상의 정리를 시도한다. 시작 도중 실패해도 즉시 같은 순서로 정리한다. 종료 태스크는 최대 두 번 재시도한다.
4. 실패하면 Airflow 실행 ID와 `hybrid_start`·`hybrid_stop` 로그, VM의 터널 상태와 저널, 각 EC2의 시작 시각·상태, #430의 `log_group`을 대조한다. 전원 인증이나 Airflow 자체에 장애가 있으면 #430의 독립적인 시간 초과 중지 결과까지 확인한다. 배스천의 상한은 먼저 도달할 수 있다. 준비·재시도·회수를 포함해 상한을 정한다.
5. 연결이 끊기면 시작 단계에서 재연결을 시도한다. 학습 도중 끊긴 경우에는 결과 무결성과 운영 모델 버전을 확인하고, 남은 작업과 수동 터널이 없는지 점검한 후 새 회차로 재실행한다. 로컬에서 자동으로 같은 학습을 반복하지 않는다. 다른 실행이 이미 새로 기동한 서버나 교체한 터널은 임의로 중지하지 않는다.
6. 해제 시 다음 회차를 로컬로 전환하고 실행 중인 작업을 모두 마친다. 전원 제어 없는 오버레이로 바꾼 다음 동일한 설치 설정에서 `hybrid_power=false`를 명시해 VM 제어 키와 권한을 회수한다. 제어 전용 Secret 두 개는 사용처를 확인한 후 정리한다.

## 6. 하이브리드 학습 EC2 모니터링

기존 [Prometheus](../../srcs/kubernetes/prometheus/components.yaml)와 [Grafana AWS 대시보드](../../srcs/kubernetes/grafana/dashboards/aws.json)를 사용한다. 최초 설정에서 `hybrid_monitoring`을 생략하면 모니터링을 설치하지 않는다. `onprem.yml`, `cloud.yml`, Airflow의 실행 위치와 EC2 전원 일정은 그대로 유지된다. 수집 기준은 VM 터널 상태다. 학습 컨테이너 실행 여부와 별개다.

### 6.1. 준비와 설치

1. 컨트롤 플레인에서 `kubectl -n kube-system get pods -l app=prometheus -o wide`로 Prometheus 파드와 노드 주소를 확인한다. 워커에서 실제로 보이는 출발지만 허용한다. 출발지 변환을 쓰면 노드 IP가 보일 수 있다. 파드가 다른 곳으로 옮겨지면 허용 주소도 점검한다.
2. 3절의 `$SITE`에 아래 두 값을 추가한다. 주소는 예시다. 비어 있는 목록, 공인 주소와 전체 대역은 거부한다. 워커 사설 IP의 TCP 19101로 Prometheus가 접근할 수 있어야 한다. 컨트롤 플레인의 sudo 권한과 `/etc/kubernetes/admin.conf`도 필요하다.

~~~yaml
hybrid_monitoring: true
hybrid_prometheus_sources:
  - "10.244.7.97/32"
  - "192.168.0.232/32"
~~~

3. 학습 작업이 끝난 뒤 터널을 중지하고 [기존 설정을 백업](../kubernetes/monitoring.md#설정만-바꿀-때의-검증과-원복)한다. 3절의 계약 검사와 설치 명령을 다시 실행한다. **Airflow 원격 실행을 쓰는 곳은 5.2절의 `LINK` 인자를 유지한다.** 기본 명령으로 변경하면 원격 실행 권한이 회수된다.

~~~text
Prometheus → 워커의 사설 IP:19101/targets, /metrics
           → 워커 127.0.0.1:19100 → 기존 SSH 연결 → EC2 127.0.0.1:9100
~~~

[Node Exporter](../../srcs/ansible/roles/aws_node_exporter/tasks/main.yml)는 학습 EC2의 루프백에만 바인딩한다. 배스천은 기존 TCP 22만 사용한다. [워커 중계 서비스](../../srcs/ansible/roles/hybrid_link/tasks/monitoring.yml)는 부팅 시 시작되지만 터널을 열거나 EC2를 켜지 않는다. [Prometheus 역할](../../srcs/ansible/roles/aws_prometheus/tasks/main.yml)은 기존 ConfigMap에서 소유한 `aws-vm` 구간만 변경한다. 변경 전 구문, 버전과 실제 마운트를 확인한 뒤 HUP로 반영한다. 반영 실패 시 다른 변경이 없을 때만 원래 값을 복구한다. 운영 설정에 다른 관리자의 `aws-vm`이 있으면 중단한다. 공통 ConfigMap을 다시 배포했다면 이 구간도 확인한다.

### 6.2. 확인과 해제

- 4절에서 터널을 시작하고 `--tags verify`를 실행한다. sudo 암호가 필요하면 `-K`를 추가한다. [검증 쿼리](../../srcs/ansible/roles/aws_prometheus/tasks/verify.yml)는 `up`과 CPU·메모리·루트 디스크 지표를 함께 확인한다.
- Grafana AWS의 `training`에서 연결 상태, CPU와 메모리를 확인한다. CPU는 5분 평균이므로 시작 직후에는 표본이 부족하다. 루트 디스크 사용률은 Grafana Explore에서 아래 쿼리를 사용한다. 애플리케이션 로그는 수집하지 않는다.

~~~promql
100 * (1 - node_filesystem_avail_bytes{job="aws-vm",host="training",mountpoint="/"}
         / node_filesystem_size_bytes{job="aws-vm",host="training",mountpoint="/"})
~~~

- 정상 중지 시 다음 대상 갱신부터 수집 목록에서 빠진다. SSH 서비스가 `failed`이거나 지표 응답에 실패하면 `up=0`으로 남는다. 대상 자체가 보이지 않으면 워커의 `hybrid-training-metrics` 상태, 출발지 허용 목록과 Prometheus 대상 검색 오류를 점검한다.
- 매번 학습을 끝낼 때는 터널만 중지한다. 모니터링을 완전히 해제하려면 같은 워커에서 터널을 중지하고 `hybrid_monitoring: false`로 다시 적용한다. 이 역할이 설치한 Exporter를 중지·비활성화하고 워커 중계 서비스와 Prometheus 구간을 제거한다. 설치했던 워커에서 값을 생략하면 실수로 설정이 바뀌지 않도록 중단한다. 워커 변경 전에는 기존 워커에서 먼저 해제한다.

### 6.3. 네이티브 클라우드 확장 범위

공통 [수집 설정](../../srcs/ansible/roles/aws_prometheus/templates/aws-vm.yml.j2)은 하이브리드의 대상 검색 URL 또는 여러 서버의 `aws_monitoring_targets` 목록 중 하나를 받는다. 하이브리드는 기존 VM과 루프백 터널을 유지한다. [네이티브 클라우드 전용 설치](cloud.md#4-네이티브-클라우드-서버-모니터링)는 별도의 클러스터에 Prometheus와 Grafana를 배포하고 11대의 사설 주소를 한 번씩 등록한다.
