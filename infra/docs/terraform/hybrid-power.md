# 하이브리드 학습 EC2 전원 관리

[실행 가이드](README.md) · [입력 예시](../../srcs/terraform/.env.example) · [권한](../../srcs/terraform/modules/power/main.tf) · [예약 검사](../../srcs/terraform/modules/power/guard.tf) · [Lambda](../../srcs/terraform/modules/power/watchdog.py)

## 배포 전 결정

- 온프레미스 Airflow가 이미 인증할 수 있는 같은 AWS 계정의 전용 IAM 역할 또는 사용자 ARN과 최대 가동 시간(정수 분)을 정한다. 예시의 180분은 합의된 상한이 아니다. 준비·학습·비교·회수·재시도와 초기 Ansible 설치 시간을 포함한다.
- 배스천을 관리자가 쓰거나 Cloud와 공유하면 `dedicated_bastion`을 false로 둔다. 이때 전원 제어와 시간 제한은 학습 EC2만 대상으로 한다. 운영자가 배스천을 먼저 켜 둔다. 배스천도 자동으로 켜고 끄려면 하이브리드 전용으로 확보하고 true를 지정한다. 다른 작업에서 사용 중인지 AWS가 판별하지는 않는다.
- `TF_VAR_hybrid_power`를 생략하면 두 역할과 자동 중지 기능 모두 생성하지 않는다. 공용 S3·OIDC나 Cloud 모델 접근 권한은 필요 없다. 전용 계정의 최초 AWS 인증과 역할을 맡을 권한은 Airflow 운영자가 준비한다. 키나 토큰을 Terraform에 넣지 않는다.

```sh
# .env 예시. 실제 계정과 Airflow 주체로 교체한다.
TF_VAR_hybrid_power='{"principal_arn":"arn:aws:iam::123456789012:role/REPLACE_AIRFLOW","max_minutes":180,"dedicated_bastion":false}'
```

`infra/srcs/terraform`에서 `bash infra.sh doctor --mode hybrid`와 `bash infra.sh up --mode hybrid --preview`로 먼저 확인한다. doctor의 IAM 시뮬레이션은 배포자 권한 일부를 검사한다. 실제 STS 세션 및 EC2 제어 권한은 별도 검증한다. 전용 배스천 선택 시 Cloud 동시 사용과 `--no-bastion`을 허용하지 않는다. 기존 스택을 재사용하는 up은 설정이 다르면 중단한다.

승인된 첫 배포에서만 `bash infra.sh up --mode hybrid`로 생성한다. [실행기](../../srcs/terraform/infra.sh)가 plan/apply 직전 [파이썬 도구](../../srcs/terraform/scripts/power.py)로 ZIP을 로컬에 만든다. 이 단계를 건너뛰는 직접 Terraform 적용은 피한다. 생성 직후 서버는 **실행 중**이다. 최초 설치를 마치면 제어 대상 모두를 중지하고 확인한다. 매 학습마다 up/down을 실행하지 않는다. down은 삭제 절차다.

## 배스천 고정 IP

기본은 network에서 새 배스천 EIP를 예약한다. 네트워크를 삭제하고 다시 만들어도 같은 주소가 필요하면 최초 생성 전에 `.env`에 `TF_VAR_bastion_eip_allocation_id=eipalloc-…`를 지정한다. 서울 리전에서 미리 확보한 미연결 EIP의 할당 ID를 사용한다. 숫자 IP나 NAT 주소를 입력하지 않는다. 이 주소는 조회와 연결만 관리하며 network 삭제 후에도 계정에 남아 과금된다. 사용 중인 network의 주소 설정은 임의로 바꾸지 않는다.

## #432 Ansible 인계

- network가 NAT용과 별도로 배스천 Elastic IP 하나를 예약한다. 배스천 EC2는 자동 공인 IP를 받지 않는다. `bastion.value.public_ip`와 기존 ProxyJump 인벤토리를 사용한다. 배스천을 재생성해도 같은 network 안에서는 주소가 유지된다. EC2 ID와 SSH 호스트 키는 달라지므로 다시 확인하고 등록한다. 다른 장비로 주소를 강제 재연결하지 않는다.
- 기존 network에 `network.value.bastion_eip`가 없으면 배스천 생성 전에 network 변경 계획을 검토한다. 통합 시험 소유 스택을 독립 apply로 바꾸면 소유 기록이 불일치한다. 기존 시험은 원래 절차로 정리한 뒤 새로 준비한다. 기존 자동 공인 IP는 최초 전환 때 바뀐다.
- VM 쪽에서 고정된 명령으로 `hybrid-training-tunnel` 시작·상태 점검·중지를 호출할 수 있게 한다. 배스천과 학습 EC2가 준비되면 터널을 열고 RustFS·MLflow·PostgreSQL과 학습 명령 전달 경로를 확인한다. 재시도 시 이미 열린 연결 및 다른 실행의 소유권을 확인한다. SSH 개인키와 범용 sudo 권한을 DAG에 전달하지 않는다.
- `--no-bastion`으로 새 network를 만들어도 고정 주소는 예약된다. 배스천만 삭제하거나 중지하면 EIP는 유지되고 network 삭제 시 Terraform이 직접 예약한 주소만 반환된다. 중지 중에도 EBS·NAT·공인 IPv4와 예약 검사 관련 요금이 발생할 수 있다. [AWS EIP 안내](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/elastic-ip-addresses-eip.html)

## Airflow 인계

등록된 프로필과 계정 환경 변수를 사용해 관리 PC에서 출력한다. 아래 명령은 생성 후 실행한다. 출력 전체나 state를 파드에 복사하지 않는다.

```sh
bash infra.sh output --mode hybrid | jq -e '.power_control.value'
bash infra.sh output --mode bastion | jq '{fixed_ip:.bastion.value.public_ip,control:.power_control.value}'
```

각 `power_control.value`에는 `role_arn`, `instance_id`, `region`, `max_minutes`, `log_group`, `principal_arn`이 있다. 배스천에 출력이 없으면 공유로 취급하고 전원 API를 호출하지 않는다. 학습 서버의 출력이 없으면 자동화 모드를 시작하지 않는다. EC2 이름만으로 대상을 조회하지 않는다. 인스턴스 교체 시 최신 ID와 역할을 다시 전달한다.

1. `training_location=hybrid`이고 실제 학습 대상이 있을 때만 시작한다. 두 모델과 재시도를 포함한 전체 실행 구간에 공통 잠금을 걸고 병렬 DAG가 같은 EC2를 중지하지 못하게 한다.
2. 각 대상의 `role_arn`을 STS AssumeRole로 맡는다. 만료 전에 세션을 갱신하거나 정리 단계에서 다시 맡는다. Airflow 역할은 대상 한 대에 StartInstances·StopInstances, 해당 리전에 DescribeInstances·DescribeInstanceStatus만 허용한다. 조회 권한은 리전 내 다른 인스턴스에도 적용된다.
3. 전용 배스천 → 학습 EC2 순서로 시작하고 running, 상태 검사 통과 및 SSH 준비를 기다린다. 이미 실행 중이면 소유권과 남은 가동 시간을 확인한다. 기존 실행의 시작 시각은 초기화되지 않는다.
4. #432의 터널을 점검하고 기존 학습·비교를 실행한다. 결과 회수와 입력·출력 검증이 끝난 뒤 온프레미스에서 등록·검증·게시한다. 실패 시 게시 경로를 차단하고 운영 모델 버전을 대조한다.
5. 성공·실패·부분 기동 실패 모두 정리 경로를 실행한다. 모든 원격 작업이 끝난 뒤 터널 → 학습 EC2 → 전용 배스천 순서로 정리한다. 앞 단계 실패가 뒷 단계 중지를 막지 않도록 한다. 이번 실행이 소유한 대상에만 StopInstances를 요청하고 stopped를 확인한다. 실패 시 재시도·알림과 실행 실패 상태를 유지한다. 정리 태스크 성공으로 학습 실패를 덮지 않는다.

## 가동 시간 상한과 검증

EventBridge 규칙이 대상별로 매분 Lambda를 호출한다. Airflow, VM, 터널과 독립적으로 [가장 최근 EC2 시작 시각](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/Stop_Start.html)을 읽는다. 대상이 running이고 상한에 도달하면 시작 시각과 상태를 다시 읽고 같은 실행에만 정상 중지를 요청한다. 각 서버의 기동 시점이 달라 배스천이 먼저 중지될 수 있다. 정상 정리는 더 이른 상한 전에 마친다.

- 중지 요청은 삭제가 아니다. 검사 간격, 이벤트 전달과 OS 종료 시간만큼 지연될 수 있다. 시간 초과 시 진행 중인 학습도 중단된다. 재부팅만으로 새 Stop/Start 주기가 시작되지는 않는다.
- Lambda는 대상 ID를 환경 변수에서만 읽고 기동·삭제 권한이 없다. API 실패는 함수 오류로 남고 다음 주기에 다시 검사한다. 권한 거부가 지속되거나 인스턴스가 stopping에 머물면 운영자가 확인한다. 자동 강제 종료나 별도 알림 수신처는 설정하지 않는다.
- 실제 시험에서는 짧은 승인된 상한으로 첫 기동, 정상 중지, 재기동 후 시간 재계산, Airflow 정지 상태에서 초과 중지, 공유 배스천 유지, 타 인스턴스 제어 거부를 확인한다. 최근 시작 시각, `stop_requested` 로그, EC2 최종 상태와 시각, 모델 버전, 터널 복구 시간을 기록한다. CloudWatch 로그는 14일 보관하며 해당 스택 삭제 전에 증빙을 내보낸다.
