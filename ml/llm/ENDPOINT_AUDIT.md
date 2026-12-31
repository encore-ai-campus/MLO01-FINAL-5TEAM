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
