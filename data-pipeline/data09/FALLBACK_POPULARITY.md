# 대체 인기 목록 형식 2

생성은 `fallback_popularity.py`, 검증·게시는 `publish_fallback_popularity.py`로 실행한다.

본문 필드는 `format_version`(정수 2), `list_version`, `replay_run_id`, `publish_request_id`, `data_cutoff_at`, `generated_at`, `window_days`(7), `overall`, `by_category`의 9개다. 일 배치 게시 요청 ID는 `daily`다.

순위 항목은 `product_id`(문자열), `rank`, `buyer_count`, `category_id`(문자열 또는 null), `category_code`(문자열 또는 null), `brand`(문자열 또는 null), `price`(수 또는 null)를 담는다. 가격 0과 원본 빈 값은 보존한다. 상품 정보는 집계 마감 시각 미만에 관측된 마지막 행동을 기준으로 읽는다. 구매자 수는 최근 7일의 통과한 재생 구매에서 고유 사용자를 세고, 동점은 숫자 상품 ID 오름차순이다.

목록·체크섬·manifest는 각각 `fallback/{replay_run_id}/{list_version}/popular.json`, 같은 경로의 `popular.json.sha256`, `fallback/{replay_run_id}/manifest.json`에 게시한다. manifest의 `versions` 항목은 `list_version`, `data_cutoff_at`, `key`, `sha256`을 담는다.

게시 재시도는 이미 만든 JSON과 체크섬의 같은 바이트를 사용한다. 목록 → 체크섬 → manifest 순서로 조건부 저장하므로 실패 시 기존 manifest가 유지된다. 같은 요청의 같은 버전을 재시도하면 중복 게시를 건너뛴다.

2026-12-01 #194 및 #184 PM 댓글의 형식 2·시각 이름 변경 지시를 반영했다. 확인 당시 19 토픽 문서는 형식 2였으며, 19-1 페이지 본문은 형식 1로 표시되어 문서 동기화 확인이 필요하다.
