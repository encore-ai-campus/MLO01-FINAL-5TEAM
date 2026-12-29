# 실시간 판정 RocksDB 변경 로그

공용 Spark 이미지에 마운트하는 기존 JAR에 관리자 두 클래스를 추가한다.
기존 DirectCheckpoint와 취소 가능한 스트림 구현은 그대로 유지한다.
변경 로그를 만들 때 S3A의 파일·디렉터리 사전 확인을 건너뛰되 실제 쓰기와 close 완료는 기다린다.
기존 상태 읽기, 업로드, 네트워크 대기까지 없애지는 않는다.

## 빌드와 독립 검증

동일한 Spark JDK 이미지에서 기존 team5-manager.jar를 읽기 전용으로 마운트한다.
기존 JAR의 SHA-256이 다르면 빌드를 중지한다. 새 출력 경로를 사용한다.

```sh
sh build.sh /tmp/live-cp-471.jar
sh verify.sh /tmp/live-cp-471.jar
```

검증 시 기존 Hadoop 설정과 시험 버킷의 전용 경로 읽기·쓰기·삭제 권한이 필요하다.
검증 프로세스에서만 경로 판별 클래스를 임의 UUID의 live-verify-471 경로로 교체한다.
기존 관리자가 쓴 4바이트 파일을 읽고 덮어쓰기를 취소해 내용을 확인한다.
다시 덮어쓴 뒤 기존 관리자로 읽고 시험 파일만 정리한다. 실제 스트리밍 복구 시험은 별도로 수행한다.
검증용 클래스를 배포 JAR에 추가하지 않는다.

## 적용과 복귀

1. 실시간 판정 단일 작성자와 체크포인트 위치 영수증을 확인한다.
   대상은 s3a://team5-shop-test/checkpoints/data08-crossvm/live-inline-v2/split/live-web-20261214/decision-spark-checkpoint 이다.
   state 아래의 숫자 연산자·파티션 경로에서 덮어쓰기가 허용된 변경 로그만 최적화한다.
   취소를 지원하지 않거나 대상 밖이면 기존 관리자로 위임한다. 오프셋·커밋·스냅샷은 기존 방식을 쓴다.
2. 인프라 배포 원본에서 새 불변 ConfigMap의 manager.jar에 빌드 결과를 넣는다.
   기존 live-cp-81e6d0ad1c는 유지한다. live-spark-decision의 드라이버와 실행기 템플릿 모두
   /opt/spark/jars/team5-manager.jar에 새 파일을 연결한다. 템플릿의 ConfigMap 참조도 함께 갱신한다.
3. spark.sql.streaming.checkpointFileManagerClass와 spark.hadoop.spark.sql.streaming.checkpointFileManagerClass를
   모두 team5.live.BoundedCheckpoint로 지정한다. 실행 ID, 토픽, 체크포인트, 트리거와 상태 파티션 수는 유지한다.
   이전 작성자가 종료된 후 한 인스턴스만 기동한다. 같은 경로로 동시 배포하지 않는다.
4. Spark 환경의 두 속성과 양쪽 JAR 해시, 기존 마지막 커밋 이후의 진행, Redis 반영과 중복을 대조한다.
   첫 배치를 포함해 재측정한다. 문제가 있으면 작성자를 중지하고 기존 두 ConfigMap과
   team5.live.DirectCheckpoint 설정으로 같은 위치에서 재개한다. 체크포인트를 삭제하거나 되감지 않는다.
