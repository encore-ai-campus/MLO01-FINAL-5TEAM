# 일별 품질·드리프트 알림 (#246, #274)

`default/data-alerts`는 `data-alerts-published` ConfigMap의 `report.json`이 바뀌면 해당 게시본을 평가한다. `delta-state`의 `day-close` 하위 경로는 읽기 전용이다. 품질 검사는 `<run_id>/<day_utc>/r<revision>/quality/attempt-<audit_attempt>/verification.json`에서 읽는다. 실행 ID, 날짜, 감사 시도 및 Delta 버전이 다르면 평가하지 않는다. 분포 통계는 별도 입력이다. 기존 Airflow나 일 배치가 이 입력을 자동 생성하거나 제출하지 않는다.

## 게시가 끝난 날 확인하기

이 폴더에서 Python 3와 대상 클러스터에 연결된 kubectl을 사용한다. 게시 Job의 완료와 실행 ID·일자·리비전·시도 번호가 일치하는지 먼저 확인한다. `JOB_NAME`에는 완료된 게시 Job 이름을, `REPORT_JSON`에는 해당 일자의 로컬 분포 JSON 파일 경로를 지정한다. 미리보기는 Job 조회와 `pods/exec` 권한으로 평가기 안에서 실행한다. 실제 게시에는 `data-alerts-published` 조회·수정 권한도 필요하다. [전체 경보 운영 가이드](../../../../docs/kubernetes/monitoring.md)

```sh
kubectl config current-context
kubectl -n default get jobs -l app=day-close
kubectl -n default get deploy data-alerts
python3 -B submit.py "$JOB_NAME" "$REPORT_JSON"
```

기본 동작은 미리보기다. 2026-12-27에 검증한 예는 `day-close-3c79479bb778-2019-11-14-a1-auto`와 별도 검증 폴더의 `2019-11-14.preview.json` 조합이다. 과거 시험 파일을 실제 제출에 사용하지 않는다.

입력 JSON은 다음 키만 포함한다.

- `run_id`, `day_utc`(YYYY-MM-DD), `revision`, `audit_attempt`, `delta_table`(silver_behavior), `delta_version`
- `drift_report`에 `reference_rows`, `current_rows`, `features`를 넣는다. 두 표본은 각각 1,000건 이상이어야 한다. 미수신은 null로 표시한다.
- `features`의 price, brand, category, event_type, event_hour_utc마다 `metrics.psi`, `metrics.js_bits`, `missing_rate_increase`, `unseen_rate`가 필요하다. 연속형 price의 unseen_rate는 null을 허용한다. 비율은 0~1 단위다.

## 실제 반영과 확인

실제 제출을 승인받은 새 게시본만 미리보기와 같은 명령 끝에 `--publish`를 붙여 제출한다. 이 동작은 현재 선택을 바꾸며 Discord 운영 알림을 유발할 수 있다. 기존 선택을 새 게시본으로 바꾸면 이전 신호는 종료된다. 동일한 게시본은 건너뛰고 시험 중인 입력·다른 실행 ID·이전 시도·동일 시도의 다른 값은 덮어쓰지 않는다. ConfigMap 전달에는 지연이 있으므로 평가기 로그에 새 날짜가 기록될 때까지 다음 날짜를 제출하지 않는다.

```sh
kubectl -n default logs deploy/data-alerts --tail=20
kubectl -n kube-system logs deploy/obs273-alertmanager -c discord-bridge --tail=20
```

기준을 넘은 신호만 Alertmanager v2로 보낸다. 표본 부족과 보고서 미수신은 별도 미측정으로 분류한다. 평가기 중지나 통신 오류로도 경보가 만료될 수 있어 해제 카드만으로 정상화 여부를 판단하지 않는다. `alert_policy.py`의 발송 설정은 인계 원본대로 비활성이다. 판정 결과의 전달은 `dispatch.py`가 담당하며 기존 Discord 수신기를 재사용한다. 동작 중인 학습·배포와 품질 통과 조건은 변경하지 않는다.

## 11월 재생 검증 범위

#243의 10월 2% 표본 848,343건 대비 11월 1~20일 재생 입력 분포 100행과 게시된 일별 품질 검사를 대조했다. 모델 성능 하락으로 해석하지 않는다. 11월 18일은 집계가 정상이어도 원본과 정제 건수 차이 1건은 별도 점검 대상이다. 21일 이후는 이번 분포 자료에 포함되지 않는다.
