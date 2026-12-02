# 대체 인기 목록 형식 2

생성은 `fallback_popularity.py`, 검증·게시는 `publish_fallback_popularity.py`로 실행한다.

본문 필드는 `format_version`(정수 2), `list_version`, `replay_run_id`, `publish_request_id`, `data_cutoff_at`, `generated_at`, `window_days`(7), `overall`, `by_category`의 9개다. 일 배치 게시 요청 ID는 `daily`다.

순위 항목은 `product_id`(문자열), `rank`, `buyer_count`, `category_id`(문자열 또는 null), `category_code`(문자열 또는 null), `brand`(문자열 또는 null), `price`(수 또는 null)를 담는다. 가격 0과 원본 빈 값은 보존한다. 상품 정보는 집계 마감 시각 미만에 관측된 마지막 행동을 기준으로 읽는다. 구매자 수는 최근 7일의 통과한 재생 구매에서 고유 사용자를 세고, 동점은 숫자 상품 ID 오름차순이다.

목록·체크섬·manifest는 각각 `fallback/{replay_run_id}/{list_version}/popular.json`, 같은 경로의 `popular.json.sha256`, `fallback/{replay_run_id}/manifest.json`에 게시한다. manifest의 `versions` 항목은 `list_version`, `data_cutoff_at`, `key`, `sha256`을 담는다.

게시 재시도는 이미 만든 JSON과 체크섬의 같은 바이트를 사용한다. 목록 → 체크섬 → manifest 순서로 조건부 저장하므로 실패 시 기존 manifest가 유지된다. 같은 요청의 같은 버전을 재시도하면 중복 게시를 건너뛴다.

## 형식 1이 이미 게시된 실행의 전환

기존 manifest 항목의 data_cutoff_utc도 읽어 data_cutoff_at으로 맞춘다. 이미 게시된 형식 1 객체는 보존하고, 같은 마감 시각의 다음 수정 번호로 형식 2를 만든다. 예를 들어 r1이 형식 1이면 생성 명령에 --revision 2를 지정한다. 같은 r1으로 게시를 시도하면 건너뛰지 않고 다음 번호를 안내하는 오류를 반환한다. r2 게시가 끝나면 manifest에서 같은 마감 시각의 최신 수정 번호가 선택된다.

base도 이 규칙으로 다시 생성한다. 제공한 base r2는 로컬 10월 공용 사용자 2% 표본의 10월 25일 이상·11월 1일 미만 구매로 만들었다. 팀 S3에 게시하고 서비스 배포 이미지의 base도 이 형식 2 파일과 체크섬으로 교체한다. 재게시 시에는 생성한 파일의 바이트를 그대로 사용한다. 기존 manifest의 가장 큰 수정 번호가 2 이상이면 그 다음 번호로 생성한다.

상품 정보의 동시각 순서는 원본 source_file, source_row를 우선 사용한다. 입력을 공통 열 이름으로 맞춘 뒤 원본 파일명·행 순번의 마지막 관측을 고른다.

2026-12-01 #194 및 #184 PM 댓글의 형식 2·시각 이름 변경 지시를 반영했다. 확인 당시 19 토픽 문서는 형식 2였으며, 19-1 페이지 본문은 형식 1로 표시되어 문서 동기화 확인이 필요하다.
