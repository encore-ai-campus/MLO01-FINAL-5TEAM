# #432 AWS 서버 구축과 프론트 진입 경로

[VM 배포](onprem.md)는 기존 명령을 유지한다. 아래는 #430의 cloud 환경 전용이다. Terraform, NLB, NodePort 생성기를 변경하지 않는다. 이 단계는 DB·Kafka·단일 Redis·Kubernetes 기반과 프론트 진입 경로를 다룬다. 앱 DB·Secret 발급, 백엔드와 데이터 파이프라인 배포는 포함하지 않는다.

## 1. 서버 준비

관리 Linux/WSL에서 Ansible, kubectl(Kustomize 포함), 배스천과 대상 VM 모두에 사용할 SSH 키 및 확인한 호스트 지문을 준비한다. #430에서 생성한 인벤토리와 검토한 frontend.yaml의 절대 경로를 각각 INV와 FRONT에 넣는다. 생성 폴더 전체를 적용하지 않는다.

`frontend-nodeport`의 selector가 `app: frontend`인 이전 캐시는 계약 검사에서 거부된다. #430의 현재 cloud 렌더에서 `app: frontend-envoy`를 확인한다. `frontend-headless`는 `app: frontend`를 유지한다.

~~~bash
cd infra/srcs/ansible
export ANSIBLE_CONFIG="$PWD/ansible.cfg"
: "${INV:?cloud hosts.generated.json 필요}" "${FRONT:?검토한 frontend.yaml 필요}"
ansible-playbook -i "$INV" playbooks/cloud-inventory.yml
ansible-playbook -i "$INV" playbooks/cloud-frontend.yml --tags contract -e "cloud_frontend_file=$FRONT"
~~~

위 두 명령은 원격 설치를 수행하지 않는다. [인벤토리 검사](../../srcs/ansible/playbooks/cloud-inventory.yml)는 cloud 11대 전체, 서비스 그룹과 PostgreSQL 01의 단일 Redis 배치를 요구한다. [프론트 플레이북](../../srcs/ansible/playbooks/cloud-frontend.yml)은 배포 전 두 Service와 네임스페이스를 검사한다.

신규 환경은 아래 [기반 구축](../../srcs/ansible/playbooks/cloud.yml)을 실행한다. 그룹 기반 [기존 설치 순서](../../srcs/ansible/playbooks/onprem.yml)를 호출한다. 관리자·복제·Redis 비밀번호는 대화식 입력 또는 보호된 변수 파일로 전달하고 재실행 시 유지한다. SSH 접속, sudo, 호스트명과 메모리 검사 결과를 확인한다. 기존 정상 클러스터에서 프론트만 배포할 때는 이 단계를 건너뛴다.

~~~bash
ansible-playbook -i "$INV" playbooks/cloud.yml
~~~

## 2. AWS 프론트와 독립 Envoy

선행 조건은 앱 네임스페이스, team5-dockerhub, frontend-env, recommendation-token, DB 마이그레이션, 백엔드 서비스 및 승인된 이미지다. #430 기본 네임스페이스는 default다. 다른 네임스페이스는 프론트 내부 백엔드 DNS 등 종속 설정도 일치하는 경우에만 cloud_namespace로 지정한다.

~~~bash
ansible-playbook -i "$INV" playbooks/cloud-frontend.yml -e "cloud_frontend_file=$FRONT"
ansible-playbook -i "$INV" playbooks/cloud-frontend.yml --tags verify -e "cloud_frontend_file=$FRONT"
~~~

첫 명령은 #430 프론트와 [독립 Envoy](../../srcs/ansible/roles/cloud_frontend/files/frontend-envoy/kustomization.yaml)를 같은 네임스페이스에 적용하고 검증한다. 두 번째는 재적용 없이 상태를 확인한다. 프론트 내부 Django → 백엔드용 Envoy는 유지한다. 별도 Cloudflared 및 AWS LoadBalancer Service는 생성하지 않는다.

- NLB → frontend-nodeport(TCP 30080, Local) → app=frontend-envoy(8080) → frontend-headless:8080 → 프론트로 연결한다. Envoy 관리 포트 9901은 Pod 로컬에서만 수신한다.
- [설정](../../srcs/ansible/roles/cloud_frontend/files/frontend-envoy/envoy.yaml)은 Host와 CloudFront-Forwarded-Proto를 재작성하지 않는다. 추천 GET의 1회 재시도와 지정 POST의 연결 실패 시에만 1회 재시도, LEAST_REQUEST를 유지한다. 업스트림 상태는 /static/storefront.css의 HTTP 200으로 판정한다.
- [Deployment](../../srcs/ansible/roles/cloud_frontend/files/frontend-envoy/deployment.yaml)는 서로 다른 워커에 2개를 배치한다. 무중단 롤링 업데이트 시 새 Pod용 세 번째 워커 여유가 필요하다. 준비 검사는 Envoy /ready와 프론트 CSS를 모두 확인한다. 설정 변경은 ConfigMap 해시로 반영된다.
- Ansible은 rollout과 서로 다른 워커 2대 이상의 Ready EndpointSlice를 확인하고 해당 워커에서 자신의 사설 IP:30080으로 CSS 200을 확인한다. 모든 워커가 NLB Healthy일 필요는 없다. 이 검사는 AWS 보안 그룹과 외부 접속을 증명하지 않는다.

## 3. 장애 전환 시험

이 독립 Envoy는 Ansible의 `cloud_frontend` 역할 폴더에서 관리한다. Jenkins 변경 감지기는 이 경로를 Ansible 검사 대상으로 분류한다. 아래 Docker 시험은 별도로 실행한다.

로컬 Docker, Python 3, PyYAML, kubectl, 로컬 python:3.12-slim과 envoyproxy/envoy:v1.40.2 이미지가 필요하다. 배포 이미지와 동일한 다이제스트를 시험하려면 로컬 이미지를 ENVOY_TEST_IMAGE에 지정한다.

~~~bash
python3 -B roles/cloud_frontend/files/frontend-envoy/test_proxy.py
~~~

[격리 시험](../../srcs/ansible/roles/cloud_frontend/files/frontend-envoy/test_proxy.py)은 외부 포트 공개 없이 모의 프론트 2개와 실제 프록시 2개를 실행한다. 프론트 한 대 중단 후 남은 대상으로 수렴하는지, 다른 프록시가 응답하는지, 모든 프론트 중단 시 준비 검사가 실패하는지, 재기동 후 복구되는지 확인한다. 두 프록시 사이의 전환은 클라이언트가 직접 수행한다.

AWS 시험에서는 NLB 대상 상태를 Ready Envoy 워커 목록과 대조한다. 승인된 시험 시간에 한 Pod 교체 전후로 캐시되지 않는 CloudFront 요청을 반복해 실패 수, 신규 연결 회복 시각과 대상 복귀를 기록한다. 정적 CSS는 CloudFront 캐시로 응답할 수 있으므로 외부 장애 전환의 단독 증거로 사용하지 않는다. 배포 명령은 장애를 강제로 유발하지 않는다.
