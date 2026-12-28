# #338 GitOps 이관 전 운영 대조 (11-3)

조회 시각 2026-12-20T04:53:55 UTC. 병합본 968c0e7과 클러스터를 읽기 전용으로 대조했다. Git의 파일 바이트를 사용해 Windows 줄바꿈 영향을 제거했다. 로컬 Kustomize 17개 경로와 별도 매니페스트에서 비교 대상 95개를 골랐다. 그중 74개는 종류·네임스페이스·이름이 같았다. pending 앱과 대체 실행 방식도 포함하므로 이름이 없는 항목 전부가 설치 대상은 아니다.

## 최초 이관 전 결정 사항

- 등록된 Argo CD 앱 5개는 모두 개발 저장소 dev 94cecde를 추적한다. backend만 자동 동기화가 켜져 있다. 기존 Jenkins release.py의 자동 동기화 거절 조건과 맞지 않는다. Airflow의 Argo CD 차이 대상은 airflow-dag ConfigMap과 airflow Deployment다.
- Jenkins team5-ci와 team5-cd는 모두 dev를 읽는다. CI에 Poll SCM이 있다. 조회한 전역 입력, 잡 XML, 컨트롤러 환경에서 CI_PUBLISH_ENABLED, CD_TRIGGER_ENABLED, CD_APPLY_ENABLED, CD_DISCORD_APPROVAL_ENABLED, CD_RECHECK_ENABLED의 명시적 활성화를 확인하지 못했다. CI #12는 Replay 성공, CD #2는 수동 실행 성공이며 후자는 candidate.json과 plan.json을 남겼다. 일반 실행부터 배포까지의 증빙은 부족하다.
- Django와 정적 복사, FastAPI, 피드백 적재의 운영 이미지가 Git과 다르다. Nginx는 파드 둘의 spec이 동일하나 imageID가 다르다. 멀티 플랫폼 manifest와 런타임 ID의 관계는 미확인이다. 장바구니·MLflow는 운영에 태그만 지정됐고 조회한 imageID는 Git digest와 일치했다.
- frontend, conversion-request-worker, redis-consumer, delta-loader에는 각각 replay_clock.py, conversion_request_worker.py, redis_kafka.py, Delta 관련 Python 파일을 제공하는 추가 ConfigMap이 연결되어 있다. live-spark-decision에도 refined.py가 연결돼 있다. 이미지 내장 파일과의 동등성은 미확인이다.
- spark-decision은 기본 설정과 다르지만 overlays/spark-nov-full의 드라이버 이미지와 일치한다. 운영에는 별도 live-spark-decision, live-redis-consumer도 있다. 두 실행 경로를 합치지 않는다. 실행 ID와 소비 위치, 체크포인트는 이번 조회로 검증하지 않았다.
- airflow-worker-release의 이미지와 소스 커밋은 일치한다. 두 공통 DAG 변경과 283 관련 키 3개, 학습 설정과 실행기 차이는 보존 여부를 결정해야 한다. replay-template, day-close-template, airflow-task-release는 동일 이름이 없다.
- team5-release-lock의 운영 데이터 키는 owner 하나다. 병합본의 서비스별 잠금 스키마를 사용하기 전에 기존 잠금 상태와 전환 순서를 확인한다. Redis 복구 CronJob은 실행 가능 상태이고 정지형 재구축 템플릿은 같은 이름이 없다.
- 프론트·백엔드 HPA는 모두 최소 2, 최대 3, CPU 60%다. 두 PDB는 최소 1개, 조회 시 허용 중단 1개다. 조사 대상 PVC 7개는 Bound였다.

## 비교 범위

ConfigMap은 data의 키별 해시 차이만 표시한다. 워크로드는 컨테이너·초기 컨테이너 이미지, env와 envFrom 선언, ConfigMap·PVC 볼륨 이름 및 matchLabels를 비교했다. API 기본값 및 항목 순서도 차이로 잡힐 수 있다. Service는 Headless 여부·선택자·포트, HPA는 대상·범위·지표, PDB는 가용 기준·선택자, PVC는 클래스·접근 모드·요청량, CronJob은 일정·정지 여부를 대조했다. PDB 숫자는 허용 중단 수다. Secret 원문, 볼륨 내용, 실제 요청 처리와 장애 복구는 비교 범위에서 제외했다.

| 리소스 | 차이 항목 또는 관측 결과 |
|---|---|
| Application argocd/airflow | OutOfSync / Healthy, 수동, 패치 6 · 이미지 재정의 0 |
| Application argocd/airflow-task-release | 동일 이름 없음 |
| Application argocd/backend | Synced / Healthy, 자동, 패치 3 · 이미지 재정의 1 |
| Application argocd/cart-worker | 동일 이름 없음 |
| Application argocd/cloudflared | Synced / Healthy, 수동, 패치 0 · 이미지 재정의 0 |
| Application argocd/conversion-request-worker | 동일 이름 없음 |
| Application argocd/day-close | 동일 이름 없음 |
| Application argocd/delta | 동일 이름 없음 |
| Application argocd/feedback-bronze-1216 | Synced / Healthy, 수동, 패치 1 · 이미지 재정의 0 |
| Application argocd/frontend | Synced / Healthy, 수동, 패치 0 · 이미지 재정의 1 |
| Application argocd/mlflow | 동일 이름 없음 |
| Application argocd/redis-consumer | 동일 이름 없음 |
| Application argocd/replay | 동일 이름 없음 |
| Application argocd/spark | 동일 이름 없음 |
| Application argocd/spark-decision | 동일 이름 없음 |
| Application argocd/spark-delta | 동일 이름 없음 |
| Application argocd/spark-nov-full | 동일 이름 없음 |
| Application argocd/spark-operator | 동일 이름 없음 |
| ConfigMap ci-cd/jenkins-config | 비교 필드 일치 |
| ConfigMap default/airflow-config | ML_RETRAINING_OUTPUT_ROOT |
| ConfigMap default/airflow-control-config | 비교 필드 일치 |
| ConfigMap default/airflow-dag | common_model_retraining.py, replay_automation.py, common_model_retraining_283_1218.py, replay_automation_283_1218.py, training-worker-283.yaml |
| ConfigMap default/airflow-executor | pod_template_file.yaml |
| ConfigMap default/airflow-task-release | 동일 이름 없음 |
| ConfigMap default/airflow-training | ML_RECOMMENDATION_INPUT_MANIFEST, ML_RECOMMENDATION_INPUT_SHA256, ML_SHARED_QUALITY_CHECKER_ROOT, MLFLOW_EXPERIMENT_ID, REPLAY_FIRST_CUTOFF_UTC, REPLAY_INTERVAL_HOURS, REPLAY_RUN_ID, ML_CONVERSION_RUN_SPEC, ML_CONVERSION_SAMPLES, ML_CONVERSION_SNAPSHOT, ML_CONVERSION_SPEC_SHA256 |
| ConfigMap default/airflow-worker-release | 비교 필드 일치 |
| ConfigMap default/backend-runtime-gm8km4ck52 | 비교 필드 일치 |
| ConfigMap default/cloudflared-envoy-9hkgdcmtmh | 비교 필드 일치 |
| ConfigMap default/day-close-template | 동일 이름 없음 |
| ConfigMap default/delta-storage | 비교 필드 일치 |
| ConfigMap default/frontend-envoy-97gt274cg9 | 비교 필드 일치 |
| ConfigMap default/frontend-nginx | 비교 필드 일치 |
| ConfigMap default/frontend-runtime-49t96gmdft | 비교 필드 일치 |
| ConfigMap default/pipeline-config | 동일 이름 없음 |
| ConfigMap default/rec-ranking-selection-4afea8b648fa | 비교 필드 일치 |
| ConfigMap default/redis-consumer-run | RUN_ID, ACTION_TOPIC, REFINED_TOPIC, DATA06_DECISION_ID_RETENTION_SECONDS |
| ConfigMap default/redis-db0-recovery-tool-cm8td7gbd7 | 동일 이름 없음 |
| ConfigMap default/redis-saved-restart-h9g68dkct2 | 비교 필드 일치 |
| ConfigMap default/replay-template | 동일 이름 없음 |
| ConfigMap default/spark-streaming-resources | decision-executor.yaml |
| ConfigMap default/team5-release-lock | owner, frontend, backend, tunnel, cart, conversion, pipeline, redis, airflow, mlflow |
| ConfigMap kube-system/grafana-dashboards-kmdgb4mt4k | overview.json, postgres-connections.json |
| ConfigMap kube-system/grafana-datasources | 비교 필드 일치 |
| ConfigMap kube-system/obs273-alertmanager | alertmanager.yml |
| ConfigMap kube-system/process-exporter-config | 비교 필드 일치 |
| ConfigMap kube-system/prometheus-config | prometheus.yml, conversion-request-alerts.yml |
| ConfigMap kube-system/team5-discord-notifier-code-bt88d2h654 | 비교 필드 일치 |
| ConfigMap kube-system/team5-discord-notifier-state | state.json |
| CronJob default/redis-db0-rebuild-template | 동일 이름 없음 |
| CronJob default/redis-db0-recovery | 비교 필드 일치 |
| DaemonSet kube-system/process-exporter | Ready 4/4 |
| Deployment ci-cd/jenkins | Ready 1/1 |
| Deployment default/airflow | 환경변수, ConfigMap 볼륨, Ready 1/1 |
| Deployment default/backend | 이미지, 환경변수, Ready 2/2 |
| Deployment default/cart-worker | 이미지, Ready 1/1 |
| Deployment default/cloudflared | Ready 1/1 |
| Deployment default/conversion-request-worker | 환경변수, ConfigMap 볼륨, Ready 1/1 |
| Deployment default/delta-loader | 환경변수, ConfigMap 볼륨, Ready 1/1 |
| Deployment default/feedback-bronze-1216 | 이미지, Ready 1/1 |
| Deployment default/frontend | 이미지, ConfigMap 볼륨, Ready 2/2 |
| Deployment default/mlflow | 이미지, 환경변수, Ready 1/1 |
| Deployment default/redis-consumer | 이미지, 환경변수, envFrom, ConfigMap 볼륨, Ready 3/3 |
| Deployment default/redis-recovery-watcher | ConfigMap 볼륨, Ready 1/1 |
| Deployment default/spark-decision | 이미지, 환경변수, Ready 1/1 |
| Deployment kube-system/grafana | Ready 1/1 |
| Deployment kube-system/kube-state-metrics | Ready 1/1 |
| Deployment kube-system/metrics-server | Ready 1/1 |
| Deployment kube-system/prometheus | Ready 1/1 |
| Deployment kube-system/team5-discord-notifier | Ready 1/1 |
| HorizontalPodAutoscaler default/backend | 비교 필드 일치 |
| HorizontalPodAutoscaler default/frontend | 비교 필드 일치 |
| PersistentVolumeClaim ci-cd/jenkins-home | 일치, Bound |
| PersistentVolumeClaim ci-cd/team5-cd-success | 일치, Bound |
| PersistentVolumeClaim ci-cd/team5-ci-success | 일치, Bound |
| PersistentVolumeClaim default/conversion-models | 일치, Bound |
| PersistentVolumeClaim default/delta-state | 일치, Bound |
| PersistentVolumeClaim kube-system/grafana-data | 일치, Bound |
| PersistentVolumeClaim kube-system/prometheus-data | 일치, Bound |
| PodDisruptionBudget default/backend | 일치, 1 |
| PodDisruptionBudget default/frontend | 일치, 1 |
| Service ci-cd/jenkins | 비교 필드 일치 |
| Service default/airflow | 비교 필드 일치 |
| Service default/backend | 비교 필드 일치 |
| Service default/backend-headless | 비교 필드 일치 |
| Service default/decision-driver | 비교 필드 일치 |
| Service default/delta-driver | 비교 필드 일치 |
| Service default/frontend | 비교 필드 일치 |
| Service default/frontend-headless | 비교 필드 일치 |
| Service default/mlflow | 비교 필드 일치 |
| Service kube-system/grafana | 비교 필드 일치 |
| Service kube-system/kube-state-metrics | 비교 필드 일치 |
| Service kube-system/metrics-server | 비교 필드 일치 |
| Service kube-system/prometheus | 비교 필드 일치 |
| SparkApplication default/delta-loader-operator | 동일 이름 없음 |
| SparkApplication default/spark-decision-operator | 동일 이름 없음 |

## 이미지 근거

기본 Spark 경로 기준이다. spark-nov-full 오버레이의 드라이버는 seonghyeonjo2/final-project:spark-decision-313-483bbb95-d49cc49a@sha256:9ae893cd19eaeb1b141baace730980579af997690c4fb54f31fd5e7a3bd3cae8이다. 팀 이미지의 공통 저장소 접두어는 생략했다. 실행 ID 열은 Running 파드의 컨테이너 imageID에서 수집했다.

| 워크로드 / 컨테이너 | Git | 운영 선언 | 실행 ID (imageID) |
|---|---|---|---|
| kube-system/process-exporter / process-exporter | ncabatoff/process-exporter:0.8.7 | ncabatoff/process-exporter:0.8.7 | sha256:bc2363ff7e05ada1b2a694f06c43dc824dc26cd6e487b5d36b66b1a40df4e842 |
| ci-cd/jenkins / install-plugins | jenkins/jenkins:2.580.3-jdk21 | jenkins/jenkins:2.580.3-jdk21 | sha256:161ec15b027ea80911256552191034bf2aaede1aa39dd06ca1fef60d9b585be5 |
| ci-cd/jenkins / jenkins | jenkins/jenkins:2.580.3-jdk21 | jenkins/jenkins:2.580.3-jdk21 | sha256:161ec15b027ea80911256552191034bf2aaede1aa39dd06ca1fef60d9b585be5 |
| default/airflow / migrate | airflow-control-sha-27e1cbd@sha256:91612146323df3ccba01ede060e5c2fd73423c05d94c9c3bc0055f9a083efa3d | airflow-control-sha-27e1cbd@sha256:91612146323df3ccba01ede060e5c2fd73423c05d94c9c3bc0055f9a083efa3d | sha256:91612146323df3ccba01ede060e5c2fd73423c05d94c9c3bc0055f9a083efa3d |
| default/airflow / api | airflow-control-sha-27e1cbd@sha256:91612146323df3ccba01ede060e5c2fd73423c05d94c9c3bc0055f9a083efa3d | airflow-control-sha-27e1cbd@sha256:91612146323df3ccba01ede060e5c2fd73423c05d94c9c3bc0055f9a083efa3d | sha256:91612146323df3ccba01ede060e5c2fd73423c05d94c9c3bc0055f9a083efa3d |
| default/airflow / scheduler | airflow-control-sha-27e1cbd@sha256:91612146323df3ccba01ede060e5c2fd73423c05d94c9c3bc0055f9a083efa3d | airflow-control-sha-27e1cbd@sha256:91612146323df3ccba01ede060e5c2fd73423c05d94c9c3bc0055f9a083efa3d | sha256:91612146323df3ccba01ede060e5c2fd73423c05d94c9c3bc0055f9a083efa3d |
| default/airflow / dag-processor | airflow-control-sha-27e1cbd@sha256:91612146323df3ccba01ede060e5c2fd73423c05d94c9c3bc0055f9a083efa3d | airflow-control-sha-27e1cbd@sha256:91612146323df3ccba01ede060e5c2fd73423c05d94c9c3bc0055f9a083efa3d | sha256:91612146323df3ccba01ede060e5c2fd73423c05d94c9c3bc0055f9a083efa3d |
| default/backend / fastapi | api-sha-05fb1b2@sha256:239899866b598eabd9ced16fcaec02cf14f6140ea1b5b6569abdd4c663dd0b3b | api-sha-94cecde@sha256:ca6dcc04e924040a141b40b8a110fd475024f1fbf5f081a4b44d725cac768f9b | sha256:ca6dcc04e924040a141b40b8a110fd475024f1fbf5f081a4b44d725cac768f9b |
| default/cart-worker / cart-worker | web-v1@sha256:a44bf18a651621ec6d8d39ff209a885f4bfd6456a0451dc93feadc8f847c6ba0 | web-v1 | sha256:a44bf18a651621ec6d8d39ff209a885f4bfd6456a0451dc93feadc8f847c6ba0 |
| default/cloudflared / cloudflared | cloudflare/cloudflared:2026.11.2@sha256:55c7e3e8d89d5e8d20b75a82f3602cbf98e06db406e73e282073cfdc5a9a3af6 | cloudflare/cloudflared:2026.11.2@sha256:55c7e3e8d89d5e8d20b75a82f3602cbf98e06db406e73e282073cfdc5a9a3af6 | sha256:55c7e3e8d89d5e8d20b75a82f3602cbf98e06db406e73e282073cfdc5a9a3af6 |
| default/cloudflared / envoy | envoyproxy/envoy:v1.40.2@sha256:49d3e8b6246d1a804acffaebe42f2799edc77b77a37a97709ef742af90b6d223 | envoyproxy/envoy:v1.40.2@sha256:49d3e8b6246d1a804acffaebe42f2799edc77b77a37a97709ef742af90b6d223 | sha256:49d3e8b6246d1a804acffaebe42f2799edc77b77a37a97709ef742af90b6d223 |
| default/conversion-request-worker / worker | api-sha-ab54bdf@sha256:5e50dd185b23aec4bb25bc025109684e84be87d1ddde88b5e9fdd904534260c2 | api-sha-ab54bdf@sha256:5e50dd185b23aec4bb25bc025109684e84be87d1ddde88b5e9fdd904534260c2 | sha256:5e50dd185b23aec4bb25bc025109684e84be87d1ddde88b5e9fdd904534260c2 |
| default/delta-loader / driver | spark-stream-sha-38d0e69@sha256:d1ac1ad1593233ff98f5f6bcf374966c84374a7a6201fa3aaff854e369098000 | spark-stream-sha-38d0e69@sha256:d1ac1ad1593233ff98f5f6bcf374966c84374a7a6201fa3aaff854e369098000 | sha256:d1ac1ad1593233ff98f5f6bcf374966c84374a7a6201fa3aaff854e369098000 |
| default/feedback-bronze-1216 / feedback | spark-stream-sha-86d27e4@sha256:d5bcee0e1af7fed4af3879c3decc8d688b850060532f56a59f76858c6a619771 | spark-stream-sha-058ed6f@sha256:89c7f48bde4b33ceacb62966b7cd150711bcb5fc914923067799ef14b06d0f17 | sha256:89c7f48bde4b33ceacb62966b7cd150711bcb5fc914923067799ef14b06d0f17 |
| default/frontend / copy-static | web-sha-05fb1b2@sha256:9d3c071060372cbea82f3bf98220fdeb05a2f79d2d1f52343911ff22bbc17440 | web-sha-9106907@sha256:3d0b0a160eac5145deed376e777a7bebf2a67856d6268f5e416b112c2ca59356 | sha256:3d0b0a160eac5145deed376e777a7bebf2a67856d6268f5e416b112c2ca59356 |
| default/frontend / nginx | nginx:stable-alpine@sha256:e34b30a4e3653605a212b827a52133b54fb40b187547e5899ecd5f0cbe5f9e90 | nginx:stable-alpine@sha256:e34b30a4e3653605a212b827a52133b54fb40b187547e5899ecd5f0cbe5f9e90 | sha256:83cc137be6094da4a311e2882a048eb15d463ff06250f4c05dd611d27468bdce, sha256:e34b30a4e3653605a212b827a52133b54fb40b187547e5899ecd5f0cbe5f9e90 |
| default/frontend / django | web-sha-05fb1b2@sha256:9d3c071060372cbea82f3bf98220fdeb05a2f79d2d1f52343911ff22bbc17440 | web-sha-9106907@sha256:3d0b0a160eac5145deed376e777a7bebf2a67856d6268f5e416b112c2ca59356 | sha256:3d0b0a160eac5145deed376e777a7bebf2a67856d6268f5e416b112c2ca59356 |
| default/frontend / envoy | envoyproxy/envoy:v1.40.2@sha256:49d3e8b6246d1a804acffaebe42f2799edc77b77a37a97709ef742af90b6d223 | envoyproxy/envoy:v1.40.2@sha256:49d3e8b6246d1a804acffaebe42f2799edc77b77a37a97709ef742af90b6d223 | sha256:49d3e8b6246d1a804acffaebe42f2799edc77b77a37a97709ef742af90b6d223 |
| default/mlflow / mlflow | mlflow-v1@sha256:7d91d40b1a392887ff9ca36f7391d8a7a15d996f5975fc46262147729c258efc | mlflow-v1 | sha256:7d91d40b1a392887ff9ca36f7391d8a7a15d996f5975fc46262147729c258efc |
| default/redis-consumer / redis-consumer | data06-sha-38d0e69@sha256:1712f3a3f3062e29b50b933b917472fdd09eba0e35bb06ed6571ffa97aef432c | data06-sha-38d0e69@sha256:1712f3a3f3062e29b50b933b917472fdd09eba0e35bb06ed6571ffa97aef432c | sha256:1712f3a3f3062e29b50b933b917472fdd09eba0e35bb06ed6571ffa97aef432c |
| default/redis-consumer / provide-prometheus-client | 없음 | api-sha-ab54bdf@sha256:5e50dd185b23aec4bb25bc025109684e84be87d1ddde88b5e9fdd904534260c2 | sha256:5e50dd185b23aec4bb25bc025109684e84be87d1ddde88b5e9fdd904534260c2 |
| default/redis-recovery-watcher / watcher | data06-sha-38d0e69@sha256:1712f3a3f3062e29b50b933b917472fdd09eba0e35bb06ed6571ffa97aef432c | data06-sha-38d0e69@sha256:1712f3a3f3062e29b50b933b917472fdd09eba0e35bb06ed6571ffa97aef432c | sha256:1712f3a3f3062e29b50b933b917472fdd09eba0e35bb06ed6571ffa97aef432c |
| default/spark-decision / driver | spark-stream-sha-38d0e69@sha256:d1ac1ad1593233ff98f5f6bcf374966c84374a7a6201fa3aaff854e369098000 | spark-decision-313-483bbb95-d49cc49a@sha256:9ae893cd19eaeb1b141baace730980579af997690c4fb54f31fd5e7a3bd3cae8 | sha256:9ae893cd19eaeb1b141baace730980579af997690c4fb54f31fd5e7a3bd3cae8 |
| kube-system/grafana / grafana | grafana/grafana:13.3.1 | grafana/grafana:13.3.1 | sha256:0615ec4fbd4072004b7d86b46ded63013a74b7d6eb1119273dd89e8fa25c13cf |
| kube-system/kube-state-metrics / kube-state-metrics | registry.k8s.io/kube-state-metrics/kube-state-metrics:v2.20.0 | registry.k8s.io/kube-state-metrics/kube-state-metrics:v2.20.0 | sha256:42cfe3723a5f058171c627537fb57a3ea0f26e4380fa18555a95cb1a1b4cfc5b |
| kube-system/metrics-server / metrics-server | registry.k8s.io/metrics-server/metrics-server:v0.9.1 | registry.k8s.io/metrics-server/metrics-server:v0.9.1 | sha256:9b0ba1926e1d3089673f45461c3c1416109dea33b3ba3434048defd380df329b |
| kube-system/prometheus / prometheus | prom/prometheus:v3.16.0 | prom/prometheus:v3.16.0 | sha256:e04987641b57704f408e31f6373ba4138ecf27cb4a165d24aabb6c38fddd0f06 |
| kube-system/team5-discord-notifier / notifier | python:3.12-slim | python:3.12-slim | sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 |
