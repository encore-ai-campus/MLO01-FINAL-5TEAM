# 상품 속성 (catalog.product_attribute)

시연용 상품의 조건 검색과 비교 설명에 사용한다. 추천 모델 입력과 시점별 가격 조회는 기존 경로를 유지한다.

| 열 | 자료형 | 규칙 |
|---|---|---|
| product_id | bigint | 양수, 상품 번호 |
| category_key | text | products.parquet의 카테고리 이름 |
| attribute | text | 속성명 |
| value | text | 원본 표시 문자열 |
| unit | text | 단위가 없으면 빈 문자열 |
| type | text | number, range, enum, bool |
| value_num | numeric, NULL 허용 | 수치 또는 범위 하한 |
| value_max | numeric, NULL 허용 | 범위에만 상한 저장 |
| percentile | double precision, NULL 허용 | 유효한 number만 0~100 |

기본 키는 (product_id, attribute)다. 보조 인덱스는 (category_key, attribute, unit, value_num)이다.
원본에 없는 속성은 행을 추가하지 않는다. 같은 카테고리, 속성, 단위의 수치가 있는 상품만 모아
100 × 자신보다 작은 값의 개수 / (유효 상품 수 − 1)로 계산한다. 동점은 같은 백분위수이고
한 상품만 있으면 0이다. 범위는 상하한을 그대로 보존하고 순위를 매기지 않는다.
이 산식은 이번 구현에서 선택한 기준이다. prices나 price_percentile은 속성 백분위수에 쓰지 않는다.

## 적재와 대조

먼저 name_vectors.md의 공용 DB 준비 순서에 따라 init_product_search.sql을 적용한다. 12-22 폴더의 products.parquet, product_attributes.parquet, summary.json을 사용한다.
data-pipeline에서 UTF-8 환경으로 실행한다. 아래 명령은 Bash 기준이며 PGSERVICE는 대상 DB로 지정한다.

~~~sh
set -o pipefail
python data08/load_attributes.py "$INPUT_DIR" | psql -X -v ON_ERROR_STOP=1
psql -X -v ON_ERROR_STOP=1 -f data08/verify_attributes.sql
~~~

한 트랜잭션에서 상품 200,458개와 속성 1,068,824행, 상품 연결, 기본 키 및 저장값을 대조한다.
동일 자료를 다시 넣어도 기존 행을 바꾸지 않는다. 같은 키의 값이 다르면 전체 롤백한다.
검증 SQL에서 duplicates와 mismatches 모두 0인지 확인한다.
