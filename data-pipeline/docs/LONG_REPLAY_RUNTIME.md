# 긴 재생의 판정 설정과 복구

## 적용 범위
기존 실행 nov-full-20261212의 판정 전용 설정을 기록한다. 이 실행에 한해 파티션 6개의 원본 위치와 key-order-v1/activation.json으로 새 판정의 시작점을 고정한다. 새 실행이나 화면용 작업에 복사하지 않는다. Redis 사용자별 병렬 처리와 roundrobin도 이 실행에 한정한다.

## Spark 판정
spark-submit의 프로그램 경로 앞에 아래 옵션을 둔다.

```text
--conf spark.kubernetes.executor.request.cores=1500m
--conf spark.hadoop.fs.s3a.input.stream.type=classic
--conf spark.hadoop.fs.s3a.experimental.input.fadvise=sequential
```

판정 프로그램 인수는 기존 --batch-size 값을 16000으로 바꾸고 --decision-changelog를 추가한다. --benchmark-progress는 유지하고 --profile-decision-state는 생략한다. 배치 상한은 Kafka 오프셋 기준이다. 상태 파티션 2개, 실행기 2대, 실행기당 2코어, 힙 4GiB와 추가 메모리 3GiB를 사용했다. CPU 요청량은 실행 슬롯 수와 별개다.

## 재개 전후
- NFS /state의 여유 공간과 쓰기 가능 여부, RustFS 접근, 기존 실행 ID와 토픽, 체크포인트 및 판정 경계 기록을 대조한다.
- 동일 체크포인트에 드라이버 하나만 접근하도록 한다. 복구 중 상태 파일이나 진행 위치를 지우지 않는다.
- 원본 전송, 판정 커밋, Redis 소비 위치와 Delta 완료 위치를 구분해 확인한다. 상태 복원 배치를 따로 기록한다.
- 일 마감은 원본 및 정제 위치 대조, 품질 검사, 인기·관심 집계 및 게시 결과 검증을 모두 거친다. data09 실행 모듈은 data06과 data09를 PYTHONPATH에 둔 기존 일 배치 환경에서 사용한다.
- 설정 복구 시 이전 드라이버가 종료된 뒤 동일 체크포인트에서 재개한다. 프로파일 파일 기록은 디스크 여유를 확인한 후에만 켠다.

## 관측 범위
복원 배치를 제외한 9268~9272, 9277~9281의 관측 처리량은 각각 약 172건/초, 432건/초였다. 입력 시간대와 저장소 부하가 달라 특정 옵션 하나의 효과나 최대 처리량으로 해석할 수 없다. 장애 및 복원 중 증가한 적체는 별도다. 이 문서는 배포 리소스를 변경하지 않는다.
