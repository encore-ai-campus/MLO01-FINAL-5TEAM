# 홈 탐색용 최초 관측 상품 파일

시연 전에 로컬에서 생성한다. Jenkins는 기존 추천 API의 `test_home_supplements` 4건을 실행하며 원본 파일을 요구하지 않는다.

저장소 루트에서 Python 3.11 이상과 data-pipeline/requirements.txt에 고정된 DuckDB 2.0.0으로 실행한다.

```sh
cd data-pipeline
python -m unittest discover -s tests -p test_make_home_pool.py
python data08/make_home_pool.py "$SOURCE_DIR" "$REPLAY_RUN_ID" "$NEW_OUTPUT_DIR"
```

입력 폴더에는 원본 열을 유지한 2019-Oct.parquet와 2019-Nov.parquet가 필요하다. 새 폴더에 pool.json과 마감별 counts.csv를 생성하고 JSON의 SHA-256을 출력한다. 원본과 결과는 저장소에 넣지 않는다. 승인된 실행에서만 읽기 전용 파일 경로를 REC_HOME_NEW_PRODUCTS_FILE에 지정한다. API는 시작 시 한 번 읽으며 실행 ID가 다르거나 유효 구간 밖이면 보충하지 않는다.

- 기준은 10월부터 **로그에 처음 나타난 상품**이다. listed_at과 published_at은 최초 관측 시각을 넣는 시연용 값이다. active는 시연 후보 자격을 나타낸다. 등록일·공개일·판매 상태를 확인한 자료로 사용할 수 없다.
- 11월 매일 UTC 자정 직전 7일에 최초 관측된 상품을 선별한다. 자정 이후 새 상품은 다음 마감부터 반영한다. 서빙 시점에도 7일을 초과한 상품은 기존 규칙에서 제외된다.
- 마감 전 마지막 관측의 가격이 양수이고 분류가 유효해야 한다. 분류 코드가 없으면 분류 ID 문자열을 쓴다. buyers_7d는 해당 구간 원본 구매 로그의 고유 구매자 수다.
- 분류마다 최초 관측 시각이 최신인 상품부터 한 개씩 순환 선정한다. 같은 순번이면 최신 관측을 우선하고 동률은 상품 ID 오름차순으로 해소한다. 구간별 상한은 2,000개다.
