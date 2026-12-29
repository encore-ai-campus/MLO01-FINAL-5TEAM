# 286번 긴 재생 일 배치 실행기 원본

2026-12-16에 컨트롤 플레인의 사용자 서비스 `team5-nov-full-boundary`에서 확인한 **11월 긴 재생 `nov-full-20261212` 전용 코드**다. 당시 서비스가 일 배치를 어떤 순서로 요청했는지 검토할 수 있도록 파일 5개를 원본 그대로 보존했다. [SHA256SUMS](SHA256SUMS)는 VM에서 읽은 파일과 대조한 값이다.

이 폴더는 자동 배포 대상에서 제외돼 있다. 원본에는 당시 VM의 절대 경로, 재생 ID, 노드와 ConfigMap 이름이 고정돼 있다. 기존 서비스와 [Airflow 자동 실행](../airflow/replay.md)이 같은 재생을 동시에 처리하지 않도록 한다. 새 재생에 기존 서비스나 기존 오프셋을 복사해 실행하면 안 된다.

## 실행기 변경 이후의 마감 기준

SHA256SUMS는 당시 VM 원본의 기록이다. 현재 boundary_runner.py는 GitOps Job 템플릿과
최종일 마감을 함께 지원한다. 마지막 final은 직전 날짜 경계에서 정확히 하루 뒤인 UTC 자정에
설정한 종료 시각으로 끝나고, source_exhausted와 마지막 1초의 이벤트가 확인돼야 한다.
파티션 집합은 같고 오프셋은 후퇴 없이 하나 이상 증가해야 한다.

자동 마감은 같은 실행 ID와 UTC 날짜의 다른 시도도 조회한다. 같은 경계의 실패하지 않은
Job이 있으면 중복 생성을 막고, 다른 경계 또는 불완전한 목록이면 중단한다.
SSH에서 --release-template을 사용하는 경우 기존 boundary_entry.py 래퍼나 중복 옵션은 거부한다.
실행기 파일을 갱신해도 기존 실행 계획이나 마감 기록은 자동으로 바뀌지 않는다.

릴리스 템플릿으로 Job을 새로 만들 때 실행기는 delta-state PVC 상태, 두 실행 ConfigMap의
ID·토픽·배속, airflow-training의 REPLAY_RUN_ID를 확인한다. 이미지 풀, Spark JCEKS,
온라인 Redis와 일반 게시용 Secret은 실제 옵션에 맞춰 키 이름만 대조한다.
이 조회가 허용되지 않거나 필수 키가 없으면 Job을 생성하지 않는다. 기존 Job을 재생성하지 않는다.

## 호출 순서와 원본 위치

아래 경로의 `BASE`는 `/home/control-plane/pipeline-releases/replay-resilience-20261211-286/long-replay`다.

| 파일 | VM 원본 위치 | 역할 |
|---|---|---|
| [team5-nov-full-boundary.service](team5-nov-full-boundary.service) | `~/.config/systemd/user/` | `service.py boundary`를 시작한다. 종료 표식과 재시작 조건을 설정한다. |
| [service.py](service.py) | `BASE/repair-20261212/` | `boundary` 분기가 파일 잠금, 처리 지연 해소, Redis 소비자와 복구 상태를 확인한 후 감시 명령을 호출한다. |
| [boundary_entry.py](boundary_entry.py) | `BASE/repair-20261212/` | 이전 시도에서 성공했거나 실행 중인 Job을 확인하고 Delta와 정제 이벤트 진행 상황을 점검한다. |
| [boundary_runner.py](boundary_runner.py) | `/home/control-plane/pipeline-releases/day286-load15-1211/` | Redis의 날짜 경계를 순서대로 확인하고 날짜·시도별 Kubernetes Job을 생성하거나 기존 상태를 대조한다. |
| [batch-template.json](batch-template.json) | `BASE/boundary/` | Job의 기본 템플릿이다. 실행기가 처리 완료 확인과 관심 상품 갱신 단계를 추가하고 게시 방식을 정한다. |

`service.py`가 읽는 `BASE/boundary/launch-plan.json`, `BASE/start-20261211/start-offsets.json`은 재생별 운영 입력이다. 실행 로그, 잠금, 진행 기록, 비밀값과 함께 보관 대상에서 제외했다. `capture`와 `capacity`는 다른 서비스가 사용하는 분기다.

## 실패 위치 확인

- 일 배치 Job이 생성되지 않았다면 서비스의 `catchup-completed.json` 확인, Redis 복구 확인, `boundary_entry.py`의 `waiting_for_delta_before_day_job` 순으로 살핀다. 진행 오프셋 확인만으로 처리 완료를 판정하지 않는다.
- Job이 생성된 뒤에는 `wait-for-processing` → `quality` → `rank` → `interest` → `publish` 순으로 파드의 실제 종료 상태를 확인한다. 원본 실행기는 종료된 실패 Job을 만나면 멈춘다. 서비스의 15초 후 감시 재시작과 새 시도 번호로 배치를 제출하는 동작은 구분한다.
- 최종 게시 과정을 검토할 때는 [게시 단계](../../../data-pipeline/data09/boundary_publish.py)와 [온라인 게시 코드](../../../data-pipeline/data09/online_commit.py)를 함께 확인한다. 원본 `boundary_entry.py`가 템플릿의 `batch-code`를 `day-batch-bounded-publish-e72934b0a006`으로 교체한다. 조회 당시 이 ConfigMap의 `online_commit.py`는 저장소 파일과 끝 줄바꿈에서만 차이가 났다. `run.py`에는 품질 검사 소스가 내장돼 있다. 이 폴더의 원본 범위는 VM 실행기와 템플릿까지다.
- `boundary_runner.py`가 가져오는 [boundary_coverage.py](../../../data-pipeline/data09/boundary_coverage.py)는 저장소에 같은 원본이 있어 중복 저장하지 않았다. Linux LF 기준 SHA-256은 `cdbf5029371d54a95eacb2a67be5515ab0af91adfc9484cd7b8a43a606509dba`다.

## 로컬 검사

저장소 루트에서 [Airflow 검증 환경](../airflow/replay.md#로컬-검증)을 사용한다. 아래 시험은 가상의 날짜 경계와 Job 응답을 사용한다. 원본 서비스는 시작하지 않는다.

```sh
(cd mlops/deploy/day-close-286 && sha256sum -c SHA256SUMS)
PYTHONPATH="$PWD:$PWD/data-pipeline" python -m pytest -q mlops/checks/test_replay_vm.py
```
