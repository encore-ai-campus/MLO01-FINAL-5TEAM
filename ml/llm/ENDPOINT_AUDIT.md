# 319 서버리스 실측 기록

PM이 승인한 전용 엔드포인트와 비용 한도·알림, Kubernetes Secret, 작업 종료 제한을 먼저 확인한다. 이 작업은 생성·수정·삭제를 하지 않는다. 준비 상태 조회와 생성 요청은 유료 작업자를 기동할 수 있다.

클러스터에서 별도 읽기 키 RUNPOD_READ_KEY와 호출 키 RUNPOD_API_KEY를 Secret으로 주입하고 RUNPOD_ENDPOINT_ID를 지정한다. 인수는 PM 전달 폴더, 별도로 확인한 model-version.json SHA-256, 아직 없는 결과 파일 경로다. 새 버전으로 변경할 때는 고정 점검 질문의 해시도 재검토한다.

```text
python -B -m ml.llm.endpoint_audit HANDOFF VERSION_SHA256 RESULT.json --live
```

1. 모델 버전과 runpod-endpoint.json, home-check.json을 검증한다. [엔드포인트 조회](https://docs.runpod.io/api-reference-v2/serverless/get-a-serverless-endpoint) 결과가 설정과 다르거나 기존 작업자가 있으면 요청하지 않는다.
2. 준비 상태를 확인하고 홈 이유 문장 한 건만 요청한다. 응답에서 모델, 종료 상태와 공용 근거를 검사한다. 생성 요청은 재시도하지 않는다.
3. [작업자 목록](https://docs.runpod.io/api-reference-v2/serverless/list-serverless-endpoint-workers)에서 같은 버전과 GPU를 확인하고 마지막 요청 후 60초부터 10초 간격으로 최대 13번 0대 복귀를 확인한다. 목록 일부 누락, 버전 변경, 응답 실패, 축소 미확인은 성공 처리하지 않는다.
4. started_at_utc, ended_at_utc, 준비 시간, 한 건의 호출 시간, 응답과 해시, 관측 시각별 대수를 확인한다. 실패 시 자동 재실행하지 않고 관리 화면의 작업자 상태부터 점검한다. 빈 파일도 실패로 취급한다.

클러스터 작업 ID와 로그, 계정별 지출 한도·알림, 비밀 정보 이름만 보이는 배포 설정, 저장소 검사 결과를 별도 연결한다. 이 기록만으로 청구액, 실행 위치, 서비스 p95나 계정 설정을 증명할 수 없다.

## 실행 수가 0인데 목록에 IDLE 1대가 남은 경우

전체 목록이 비면 기존대로 `idle_observed=true`를 기록한다. 관측 기한이 끝나고 마지막 두 번 같은 작업자만 유휴 상태라면 `idle_pending_evidence`와 `idle_observed=false`를 기록하고 0이 아닌 종료 코드를 반환한다. 작업자 교체, 부분 조회, 응답 실패는 이 경로로 통과할 수 없다. 자동 재시도를 끄고 아래 검수만 수행한다. 상태를 보려고 추론 주소나 준비 경로를 호출하면 작업자가 다시 기동될 수 있다.

### 읽기 전용 자료로 종료 확인

원래 Job의 결과와 별도로 관리 API와 해당 작업자의 시스템 로그를 수집한다. 아래 명령은 두 로컬 JSON 파일만 읽는다. 접속 키와 네트워크를 사용하지 않는다.

```text
python -B -m ml.llm.endpoint_shutdown RESULT.json LIFECYCLE.json
```

`LIFECYCLE.json`은 점검 전부터 종료 후까지 같은 엔드포인트에서 수집한 다음 자료를 담는다. 시각에는 시간대를 포함한다. 원본과 조회 범위는 수집자가 보관한다. 이 명령은 기록 간 일치 여부를 검사하며 수집 출처를 인증하지 않는다.

| 항목 | 필요한 자료 |
|---|---|
| `verified` | 응답 검수 기록. `status=response_verified`, `endpoint_id`, `model`, `attempts`, `http_status`, `stop`, `sent_at_utc`, `response_at_utc`와 버전·요청·응답의 `version_sha256`, `request_sha256`, `response_sha256` |
| `worker_id`, `system` | 작업자 ID 및 해당 작업자의 [시각, 원문] 배열. 같은 이미지의 시작, 응답 후 60초 이상 지난 정지, 제거 기록이 각각 한 번 필요하다. |
| `changes` | 설정 변경 목록. 변경이 없으면 빈 배열이다. 기동 전 최대 수를 0에서 1로 전환한 한 건만 허용한다. 이 경우 `id`, `version`, `time`, `before`, `after`에 대상과 변경 전후 작업자 설정을 기록한다. |
| `samples` | 작업자 목록 응답에 `current_time`, 계정의 `spendRate.current`를 결합한 시각순 배열. `pagination.hasNextPage=false`인 전체 조회만 사용한다. 초기 0대, 응답 직후 실행 1대, 컨테이너 제거 뒤 서로 다른 시각에 지출률 0인 마지막 두 번의 유휴 관측이 필요하다. |
| `after` | 최종 조회의 `id`, `version`, `image`, `settings`(작업자 설정), `workers`(대수 요약), `time`, `rate.current`, `more=false`(누락 페이지 없음) |

실행·유휴 상태의 작업자 ID와 시작 시각(`startedAt`)이 모두 같아야 한다. 초기화 중에는 시작 시각이 바뀔 수 있어 비교에서 제외한다. 실행 후 다시 초기화되거나 시작 시각이 누락되면 종료를 확정하지 않는다.

모두 일치하면 별도 결과에 `shutdown_verified`, 실행 0대와 유휴 목록 1대, 정지·제거까지 걸린 초를 출력한다. 기존 클러스터 점검 기록 중 응답 검사 후 `Scale to zero not observed`로 끝난 경우에도 같은 대조를 적용한다. 응답 직후 작업자 ID가 있고 후속 관측에만 ID가 빠진 기존 기록은 독립 목록의 동일 작업자로 대조한다. 원래 Job 상태는 바꾸지 않는다. 자료 누락이나 충돌 시 미확인으로 남기고 해당 작업자의 기록부터 확인한다. 시간당 지출률 0과 사용분 청구 확정 여부는 따로 확인한다.
