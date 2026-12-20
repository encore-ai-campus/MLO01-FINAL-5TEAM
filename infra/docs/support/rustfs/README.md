# 팀 공용 RustFS 사용법

RustFS는 팀 개발 환경에서 Delta 이력·체크포인트와 학습 산출물을 S3 API로 읽고 쓰는 객체 저장소입니다. On-Premises의 Delta·일 마감·Airflow·MLflow 설정은 내부 API `192.168.0.83:9000`을 사용합니다. 83번 공용 서버를 이용하는 팀원은 1번, 서버를 관리하는 사람은 2번, 자기 PC에 별도 저장소를 띄우려는 사람은 3번을 참고하세요.

## 1. 83번 서버 접속

| 용도 | 주소 | 접속 위치 |
|---|---|---|
| S3 API | `http://192.168.0.83:9000` | 같은 내부망의 팀원 PC에서 Spark 또는 S3 클라이언트의 엔드포인트로 지정 |
| 관리 화면 | [RustFS 관리자 로그인](http://192.168.0.83:9001/rustfs/console/auth/login/) | 같은 내부망의 PC에서 브라우저로 접속 |

팀원 PC의 PowerShell에서 아래 명령으로 연결을 확인합니다.

```powershell
curl.exe -i --connect-timeout 5 http://192.168.0.83:9000/health/ready
```

`200 OK`가 나오면 해당 PC에서 저장소에 연결된 것입니다. 파일을 읽고 쓰려면 해당 버킷에 권한이 있는 접근 키가 필요합니다. 2026년 12월 7일에는 83번 PC를 재부팅한 뒤 관리 PC에서 준비 상태 HTTP 200과 같은 모델 객체의 SHA-256 일치를 확인했습니다.

## 2. 기존 서버 켜기·끄기

83번의 WSL 배포판은 `Ubuntu-24.04`이고 기존 컨테이너 이름은 `rustfs`입니다. 아래 명령은 83번 **Ubuntu 터미널**에서 실행합니다.

- 켜기 — `sudo docker start rustfs`
- 끄기 — `sudo docker stop rustfs`

중지하면 팀원 접속도 끊기므로 사용 중인 작업이 끝난 뒤 끕니다. 중지한 컨테이너를 다시 시작하면 기존 데이터를 그대로 사용합니다. 시작 후에는 아래 명령으로 저장소가 요청을 받을 준비가 됐는지 확인합니다.

```bash
curl -i http://localhost:9000/health/ready
```

계속 응답하지 않으면 `sudo docker logs --tail 50 rustfs`로 시작 로그를 확인합니다. 여기서는 `200 OK`인데 팀원 PC에서 연결 시간이 초과되면 Windows 방화벽과 WSL 포트 전달 설정을 확인합니다.

### 83번 PC 재부팅 후 자동 기동 검증 · 2026-12-07 KST

83번 Windows PC를 실제로 재부팅하고 관리 PC에서 준비 상태만 조회했습니다. 최초 HTTP 200 확인까지 원격 로그인이나 WSL·Docker·컨테이너 수동 시작을 수행하지 않았습니다. 자동 복구 뒤 Windows 콘솔 로그인 사용자는 없었습니다.

| 항목 | 확인 결과 |
| --- | --- |
| Windows 컴퓨터 | `DESKTOP-VOE0TP7`, `192.168.0.83` |
| 이전 Windows 부팅 시각 | 13:02:55.500 KST |
| 재부팅 후 Windows 부팅 시각 | 17:19:09.500 KST |
| 준비 상태 관측 | 17:19:19~17:19:37 연결 불가, 17:19:40 HTTP 503 |
| 최초 HTTP 200 | 17:19:43.307 KST. 이후 17:19:58까지 연속 200 |
| 부팅 시각부터 최초 정상 관측까지 | 약 33.807초. 재부팅 명령부터의 전체 복구 시간과는 구분 |
| 로그인 여부 | 자동 복구 뒤 17:20:08 조회에서 Windows 콘솔 로그인 사용자 없음 |
| 모델 객체 | `team5-shop-test/trials/official-202-177-evaluation-20261203/conversion_model/bundles/conversion-2026.12.03-1/purchase.json` |
| 모델 읽기 시각 | 재부팅 전 17:18:36, 재부팅 후 17:20:23 KST |
| 모델 객체 크기 | 전후 8,947바이트 일치 |
| 모델 객체 SHA-256 | `e6d348dc36da8ee6cadac998034378025c4f2efc5ee816fc6dd36220bc9aacc3` 전후 일치 |

기존 설정은 Windows의 Playdata 계정 부팅 작업으로 WSL `Ubuntu-24.04`를 시작하고 `/bin/sleep infinity`로 유지하는 방식입니다. WSL은 systemd와 Docker 자동 시작이 활성화되어 있고 RustFS는 `unless-stopped` 재시작 정책과 `rustfs-data` 영속 볼륨을 사용합니다. SYSTEM 계정의 `RustFS LAN startup` 작업은 내부망 포트 `192.168.0.83:9000` 연결을 준비하며 이번 실행 결과는 0입니다. 이번 시험을 위해 자동 기동 설정을 변경하지 않았습니다.

WSL 작업은 실행 중이지만 최근 결과 필드에는 `2147946720 (0x800710E0)`가 남아 있습니다. 작업 이력 로그가 비활성화되어 있어 이 코드의 발생 원인은 확정하지 않았습니다. 이번 판정은 실제 Windows 부팅 시각 변경, 로그인 전 HTTP 200 자동 복구, 모델 해시 일치를 근거로 합니다.

원본 증빙은 관리 PC의 `outputs/rst146/rustfs-host-reboot-20261207.json`에 저장했습니다.

### API·관리자 콘솔 자동 복구 재검증 · 2026-12-07 KST

앞선 시험은 S3 API(`9000`)의 복구와 모델 파일 보존을 확인했습니다. 후속 시험에서는 Windows 부팅 작업 `RustFS LAN startup`에 관리자 콘솔(`9001`)을 추가하고 83번 PC를 다시 재부팅했습니다.

| 항목 | 확인 결과 |
| --- | --- |
| 83번 PC의 Windows 부팅 시각 | 18:38:01.500 KST |
| 사내망 접속 중단 관측 | 18:38:02 KST에 `9000`과 `9001` 모두 응답 없음 |
| 사내망 접속 복구 관측 | 18:38:33 KST에 S3 API 준비 상태와 관리자 콘솔 로그인 페이지 모두 HTTP 200. 접속 중단 관측 후 약 31초 |
| 자동 시작 및 로그인 여부 | `RustFS LAN startup` 실행 결과 `0`. 해당 부팅 이후 Windows 사용자 로그인 0건 |

관리자 콘솔 접속은 사내망(`192.168.0.0/24`)으로 제한합니다. 이 시험은 Windows 재부팅 후 두 포트의 응답을 확인한 기록입니다. 모델 파일 비교 결과는 앞선 시험에 기록했습니다. [관리자 로그인](http://192.168.0.83:9001/rustfs/console/auth/login/)

## 3. 새 PC에 설치

Docker와 Compose가 설치된 Ubuntu에서 팀 저장소를 열고, 저장소 최상위 폴더에서 아래 명령을 실행합니다. `.env`는 [compose.yaml](../../../srcs/support/rustfs/compose.yaml)과 같은 폴더에 둡니다.

```bash
cd infra/srcs/support/rustfs
nano .env
```

아래 두 줄을 입력하고 예시 값은 직접 정한 ID와 긴 비밀번호로 바꿉니다. `Ctrl+O`, `Enter`, `Ctrl+X` 순서로 저장하고 나옵니다. 실제 자격 증명이 담긴 `.env`는 Git에 올리지 않습니다.

```dotenv
RUSTFS_ACCESS_KEY=your-admin-id
RUSTFS_SECRET_KEY=your-long-random-password
```

같은 폴더에서 기동한 뒤 준비 상태를 확인합니다.

```bash
sudo docker compose up -d
curl -i http://localhost:9000/health/ready
```

응답이 `200 OK`이면 새 PC의 브라우저에서 `http://localhost:9001`을 열고 `.env`에 적은 값으로 로그인합니다. 새 설치의 데이터는 그 PC의 `rustfs-data` 볼륨에 저장됩니다. 83번의 버킷과 파일은 공용 서버 주소로 접속해야 볼 수 있습니다.


## 서비스별 저장소 권한

- 추천 API의 [서빙 정책](../../../srcs/support/rustfs/rec-model-serving-policy.json)은 모델과 기본 목록, 기존 리허설 접근을 유지합니다. 새 실행은 아래 절차로 승인된 객체만 추가합니다.
- Spark의 Delta 적재에서는 기존 Silver·체크포인트 권한과 Bronze·Gold 추가 권한을 함께 씁니다. [Delta 추가 정책](../../../srcs/support/rustfs/delta-layer-access.json) · [적재 절차](../../kubernetes/data-pipeline.md)
- MLflow는 추적 메타데이터를 PostgreSQL에 기록하고 모델 파일은 RustFS 버킷에 저장합니다. [MLflow 배포](../../mlflow/README.md)
- PostgreSQL의 선택형 pgBackRest 백업은 별도 버킷과 HTTPS 엔드포인트를 사용합니다. 기본 Compose에 백업용 설정을 함께 적용하면 Nginx가 9443에서 TLS를 종료하고 RustFS에 전달합니다. `BACKUP_TLS_CERT`와 `BACKUP_TLS_KEY`에는 인증서 체인과 개인키의 서버 로컬 경로를 지정합니다. 사설 CA를 쓰면 DB VM에도 해당 CA가 필요합니다. [Compose 추가 설정](../../../srcs/support/rustfs/compose.backup-tls.yaml) · [프록시 설정](../../../srcs/support/rustfs/backup-s3.conf) · [DB 백업 변수 예시](../../../srcs/ansible/inventories/onprem/backup-vars.example.yml)

## 추천 API의 실행별 대체 인기 목록

### 자동 일 마감의 날짜 범위

[일 마감 작업](../../../srcs/kubernetes/day-close/run.py)은 UTC 대상일의 **다음 날 00시**를 목록의 기준 시각으로 사용합니다. [온라인 게시 코드](../../../../data-pipeline/data09/online_commit.py)는 Redis DB0의 `rec:day-close:<RUN_ID>:manifest`를 갱신합니다. [추천 API](../../../../web/recommendation_api/serving_tasks.py)는 이 manifest에서 적용 가능한 판본을 찾아 RustFS에서 목록과 체크섬을 읽습니다.

저장소 루트에서 [생성기](../../../srcs/support/rustfs/fallback_read_policy.py)에 승인된 실행 ID와 UTC 대상일을 전달합니다. 양 끝 날짜를 모두 포함하며 최초 대상일은 2019-11-01입니다. 아래 명령은 저장소의 서빙 정책을 기준으로 후보 JSON을 표준 출력에 표시합니다. RustFS에 연결하거나 정책을 적용하지 않습니다.

```sh
python3 infra/srcs/support/rustfs/fallback_read_policy.py \
  --run replay-nov --start-date 2019-11-01 --end-date 2019-11-30
```

11월 1일 마감의 `pop-20191102T000000Z-r1`부터 11월 30일 마감의 `pop-20191201T000000Z-r1`까지 총 30개 판본입니다. `ReadApprovedRunPopularity`는 `team5-shop-test` 버킷의 아래 두 키에만 판본별 `s3:GetObject`를 추가합니다. 예시의 새 실행에는 60개 키가 추가됩니다.

- `fallback/<RUN_ID>/<LIST_VERSION>/popular.json`
- `fallback/<RUN_ID>/<LIST_VERSION>/popular.json.sha256`

기존 `base/*`와 `rehearsal-20261210/*` 등 다른 정책문은 그대로 유지합니다. 새 권한에 목록 조회, 쓰기, 삭제, 와일드카드는 없습니다. 일 마감 게시 계정과 Spark의 JCEKS 권한은 별도로 관리합니다.

### 기간 연장과 재처리

- 같은 날짜와 판본의 재시도는 기존 권한을 재사용합니다. 기간이 겹쳐도 키가 중복되지 않습니다. 기간을 줄여 다시 생성해도 이미 허용한 키는 회수되지 않습니다.
- 자동 일 마감은 기본 `r1`이며 시도 번호와 판본 번호는 별개입니다. 승인된 수정 판본이 필요한 경우 해당 날짜만 지정합니다. 예를 들어 `--start-date 2019-11-02 --end-date 2019-11-02 --revision 2`는 11월 3일 자정의 `r2` 두 키만 추가합니다. `--revision`은 지정 범위 전체에 적용됩니다. 권한 추가 자체가 Redis의 기존 일 마감 결과를 교체하지는 않습니다.
- 독립 게시에서는 [게시 규약](../../../../data-pipeline/data09/FALLBACK_POPULARITY.md)에 따라 날짜 옵션 대신 `--version "$LIST_VERSION"`을 사용합니다. 이 모드는 실행별 `manifest.json`도 RustFS에서 읽으므로 추가 허용합니다. 여러 판본은 `--version`을 반복합니다. Plane #216에서 확인한 `rehearsal-20261211b`의 `pop-20191102T000000Z-r1`과 manifest 권한은 유지합니다.

### 운영 검토 절차

1. 현재 서빙 정책과 저장소 정책을 대조하고 운영에만 있는 권한을 보존한 검토본을 저장소 밖에 준비합니다. 다른 연결 정책에서 넓은 허용이나 명시적 거부가 있는지도 확인합니다.
2. `--policy`로 검토본을 지정합니다. 입력과 출력은 서로 다른 경로를 사용합니다.

   ```sh
   python3 infra/srcs/support/rustfs/fallback_read_policy.py \
     --policy "$REVIEWED_POLICY" --run "$RUN_ID" \
     --start-date "$START_DATE" --end-date "$END_DATE" > "$CANDIDATE"
   diff -u "$REVIEWED_POLICY" "$CANDIDATE"
   ```

3. 변경분의 실행 ID, 첫날·마지막 날의 기준 시각, 판본, 키 개수와 정책 크기를 확인합니다. 승인 범위를 벗어난 키가 추가되면 중단합니다. 배치와 추천 API에 정책 관리 권한을 주지 않습니다.
4. 별도 승인 후 적용 시 서빙 계정의 목록·체크섬 GET, 해시 일치, 기존 허용 범위 밖의 다른 실행·날짜·판본 접근 거부를 확인합니다. 날짜 경계 전후에 API가 선택한 실행 ID와 판본을 기록합니다. 실패 시 이번에 추가한 키만 회수합니다. 로컬 회귀 검사는 실제 RustFS 계정의 유효 권한을 확인하지 않습니다.
