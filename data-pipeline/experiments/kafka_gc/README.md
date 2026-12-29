# Kafka 발행 지연 비교용 JVM 설정

mix74.env는 전용 브로커의 두 환경 변수만 정의한다. 기본 배포에 자동으로 적용되지 않는다.
셸에서 source로 읽지 않는다. Docker --env-file 또는 systemd EnvironmentFile 형식이다.

## 전용 30분 시험

| 항목 | 변경 전 | 변경 후 |
|---|---:|---:|
| 힙 최대 / 컨테이너 한도 MiB | 384 / 900 | 1024 / 1800 |
| Full GC | 1 | 0 |
| 최대 GC 정지 ms | 4278.986 | 629.071 |
| Kafka 발행 확인 최대 ms | 5721.5 | 1459.249 |
| Kafka 발행 확인 p95 ms | 21.084 | 36.279 |

단일 브로커 CPU 한도 1에서 API와 유입량도 달라졌다. 운영은 브로커 3대, 기본 최대 힙 512MiB다.
G1의 50ms는 목표이며 상한을 보장하지 않는다. 프로세서 수 고정과 JIT 단계 제한은 장기 처리량에 불리할 수 있다.
웹에서 발행 전에 실패한 7건은 이 프로필로 해결되지 않는다.

## 재검증과 인프라 인계

1. JVM 옵션만 확인한다. 저장소 루트에서 실행하며 토픽과 볼륨을 사용하지 않는다.

```sh
docker run --rm --network none --cpus=1 --memory=1800m \
  --env-file data-pipeline/experiments/kafka_gc/mix74.env \
  --entrypoint sh apache/kafka:4.4.0 \
  -c 'exec java $KAFKA_HEAP_OPTS $KAFKA_JVM_PERFORMANCE_OPTS -Xlog:gc -version'
```

2. 별도 브로커에서 운영과 같은 JDK와 복제 조건, 같은 API 버전 및 입력률을 고정한다.
   기본값, 힙만 변경, 전체 프로필 순으로 비교한다. 힙 외 메모리와 페이지 캐시 여유,
   발행 p95·p99·최대, 오류·재시도율, GC, 처리량, ISR과 소비 지연을 기록한다.
   자원이 부족하거나 평상시 지연이 허용 범위를 넘으면 운영 전환을 보류한다.
3. 인프라 담당 승인 후에만 새 환경 파일을 호스트에 설치하고 kafka.service 전용 drop-in에서
   아래와 같이 참조한다. 기존 환경 파일과 충돌 여부를 먼저 확인한다.

```ini
[Service]
EnvironmentFile=/etc/kafka/mix74.env
```

4. 기존 설정 체크섬은 drop-in 변경을 추적하지 않는다. 담당자가 daemon-reload 후 한 대씩 재기동하고
   실제 JVM 옵션과 정족수, ISR 복구를 확인한 뒤 다음 서버로 이동한다. 장애 시 신규 drop-in만 해제하고
   같은 순서로 기존 설정으로 복귀한다. 데이터 디렉터리와 토픽은 변경하지 않는다.
