# 재학습 재생용 RustFS 권한

| 항목 | 내용 |
|---|---|
| 경로 | [airflow_replay.py](../../../../srcs/support/rustfs/airflow_replay.py) |
| 시그니처 | `class AccessDenied(RuntimeError)` · `def schedule(run)` · `def policy(run, end)` · `def _probe(auth, prefix, action)` · `def credentials(secret)` · `def missing(run, end, training, secret, *, registration=...)` · `def verify(run, end, training, secret, *, registration=...)` |
| 파라미터 | 실행 ID, UTC 종료 시각, 워커 설정, 계정 정보, 등록 단계 여부 |
| 호출 | [재생 준비 코드](../../kubernetes/replay/start.py.md)에서 사용한다. |
| 기능 | 추가 정책을 생성하고 재생 직전 계정별 접근을 검사한다. |

- `def schedule(run)`은 신규 재생 설정과 시작 전 검사에 같은 첫 마감과 6시간 간격을 제공한다.
- `def policy(run, end)`는 UTC 종료 전까지 각 마감의 추천·구매 전환 후보만 읽고 쓸 수 있는 추가 정책을 만든다. 일 마감 경로는 읽기만 허용한다. 목록 조회·삭제는 추가하지 않는다.
- `credentials`는 Secret을 메모리에서만 해석한다. `missing`은 서명한 요청에서 HTTP 403과 S3 오류 코드 `AccessDenied`를 함께 확인한 경로와 동작만 모은다. 서명 오류, 잘못된 설정, 응답 이상, 통신 실패는 [신규 재생 권한 추가](replay_grants.py.md) 전에 중단한다.
- `def verify(run, end, training, secret, *, registration=...)`는 공용 환경의 실행 ID, 일정, 버킷, 리전과 고정된 83번 RustFS 주소를 대조한다. 일반 작업은 두 경로를, 등록·교체는 후보만 검사한다.
- `def _probe(auth, prefix, action)`는 curl의 AWS SigV4 서명으로 임의의 없는 키를 GET하고, 쓰기는 개시하지 않은 멀티파트 업로드 ID로 UploadPart를 요청한다. 각각 HTTP 404와 NoSuchKey, NoSuchUpload 조합만 통과한다. 실제 객체를 게시하거나 삭제하지 않는다. 인증값은 curl 표준입력으로만 전달한다.

이 검사는 경로별 접근 거부를 사전에 찾는다. 특정 객체에 대한 예외 정책, 실제 업로드 완료, 저장 공간, 파드 내부 네트워크까지 보장하지 않는다. 관리 PC에서 지정한 내부망 주소에 직접 연결할 수 있어야 한다.
