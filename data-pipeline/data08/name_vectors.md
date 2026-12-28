# 7주 데이터 03 · 상품 명칭 연결 모델 선정 및 적재

한국어 평가 질문을 카테고리·브랜드·속성 값별로 20개씩 고정했다. 각 질문은 유형을 알고 있다고 가정하고 같은 유형 내에서 코사인 유사도 순으로 조회했다. 한 질문의 정답 키는 하나다. 1위 정확도를 먼저 비교하고 동률이면 상위 3개 포함률과 CPU 지연 순으로 선택한다.

| 모델 | 카테고리 | 브랜드 | 속성 값 | 1위 | 상위 3개 | CPU 중앙값 | CPU p95 | 전체 벡터 생성 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| BGE-M3 | 17/20 | 15/20 | 15/20 | 47/60 (78.3%) | 58/60 (96.7%) | 23.99 ms | 41.69 ms | 73.35초 |
| multilingual-e5-small | 10/20 | 8/20 | 13/20 | 31/60 (51.7%) | 46/60 (76.7%) | 4.30 ms | 18.54 ms | 41.34초 |

BGE-M3를 선택했다. 1위 정답이 16개 더 많았다. 마키타와 ‘연결 방식 선이 없는’은 상위 3개 안에도 정답이 없었다. 한글 브랜드 별칭과 속성명 필터를 후속 검토한다. 직접 작성한 소규모 질문으로 측정했으므로 운영 정확도는 별도 검증이 필요하다.

## 측정 범위

Intel Core i5-1340P, ONNX Runtime CPU 2스레드, Xenova INT8, 최대 64토큰, 문서 배치 32개. BGE-M3는 CLS, E5는 query 및 passage 접두어와 마스크 적용 평균을 사용해 단위 벡터로 정규화했다. 단건 예열 후 질문 60개를 3회씩 처리했다. 시간은 토큰화부터 임베딩과 메모리 상위 3개 검색까지의 경과 시간이다. 모델 로드와 DB, 네트워크는 제외했다. 모델별 metrics.json에 리비전과 원시 집계값을 기록했다. predictions.csv 열 순서는 유형, 질문, 정답, 1~3위다.

## PostgreSQL 검증

격리된 로컬 w7-vector-315의 catalog DB에 vector 확장을 사용했다. catalog.name_embedding에 BGE-M3 1,024차원 벡터를 적재했다. 모델 버전·유형·명칭 키가 기본 키다. 카테고리 270개, 브랜드 4,845개, 속성명과 값 조합 956개로 총 6,071행이다. 동일 입력 2회 적재 후에도 6,071행이다. 전체 키와 표시명 일치, float32 벡터 불일치 0건, pgvector 코사인 거리 검색의 상위 3개 순서 불일치 0/60건이다.

카테고리는 상품과 한국어 분류표의 합집합, 브랜드는 상품 이력 전체, 속성은 enum과 bool이다. 숫자 범위는 SQL로 처리한다. 명칭 사전은 시점별 판매 가능 상품 목록과 구분하며 실제 상품 조회 시 요청 시점 조건이 필요하다. 위 수치는 최초 격리 시험 기준이다. 12/28 공용 DB에는 숫자·범위 속성 261개를 추가해 6,332행을 적재했고, 벡터 불일치와 44개 질의의 상위 3개 순서 차이는 모두 0건이다.
## 공용 DB 준비 순서

1. 인프라 담당자가 주 노드와 모든 대기 노드에 PostgreSQL 18용 pgvector 확장 파일을 동일하게 설치한다. 대상 DB의 관리자가 주 노드에서 한 번만 `CREATE EXTENSION IF NOT EXISTS vector;`를 실행한다. 전환 후보 노드에서도 벡터 조회가 가능해야 한다.
2. 기존 catalog 스키마 소유자가 data-pipeline에서 `psql -X -v ON_ERROR_STOP=1 -f data08/init_product_search.sql`을 실행한다. 대상은 신규 표 두 개다. rec_catalog_writer에는 두 표의 SELECT와 INSERT만 부여한다. 기존 스키마 USAGE 및 임시 표 권한을 전제로 한다.
3. rec_catalog_writer로 product_attribute.md의 명령과 아래 벡터 명령을 실행한다. 다른 서비스 계정의 조회 권한은 배포 시 별도 확인한다.

## 명칭 비교와 적재 재현

실험용 Python 3.12 환경에서 numpy, duckdb, tokenizers 0.22.2, onnxruntime 1.32.0을 사용했다. 모델별 폴더 이름은 bge-m3와 multilingual-e5-small이다. 각각 tokenizer.json, model_int8.onnx 및 해당 커밋 해시를 담은 revision 파일을 준비한다. 모델 파일과 실제 상품 자료는 저장소에 포함하지 않는다.

- Xenova/bge-m3 4de13258303883538bd53b696b452bf8099f0858
- Xenova/multilingual-e5-small 761b726dd34fb83930e26aab4e9ac3899aa1fa78

~~~sh
set -eo pipefail
export OPENBLAS_NUM_THREADS=1 RAYON_NUM_THREADS=1 PYTHONUTF8=1
for m in bge-m3 multilingual-e5-small; do
  python data08/name_vectors.py --input "$INPUT_DIR" --labels ../web/store/data/category_ko.csv --history "$HISTORY_CSV" --model "$MODEL_ROOT/$m" --output "names-$m"
done
python data08/load_name_vectors.py names-bge-m3 | psql -X -v ON_ERROR_STOP=1
psql -X -v ON_ERROR_STOP=1 -c "SELECT model_version,kind,vector_dims(embedding),count(*) FROM catalog.name_embedding GROUP BY 1,2,3 ORDER BY 1,2;"
~~~

새 비교를 돌릴 때는 새 출력 경로를 사용한다. 동일 결과 디렉터리의 적재는 반복할 수 있다. 임베딩의 버전과 유형을 모두 지정한 뒤 코사인 거리 오름차순, 동점이면 name_key 순으로 검색한다.

## 12/28 숫자 속성과 자연어 대조

위 60문항은 기존 비교다. 이번에는 기존 벡터를 보존하고 number 및 range 속성 이름 261개를 추가했다. kind=value 아래 numeric:속성명 키를 사용한다. 일반 값은 속성=값이다. 무게·용량·화면 크기에 설명어를 넣었다. 새 CSV는 헤더 없이 자연어 20문항과 숫자 예시 4문항이다.

| 모델 | 속성명 포함 1위 | 제외 1위 | 제외 상위 3 | 숫자 예시 1위 | CPU p95 |
|---|---:|---:|---:|---:|---:|
| BGE-M3 | 15/20 | 6/20 | 12/20 | 3/4 | 113.02ms |
| multilingual-e5-small | 13/20 | 4/20 | 8/20 | 1/4 | 4.25ms |

각 모델에서 속성 후보 1,217개 대상으로 44문항을 3회 반복했다. CPU 시간은 질의 인코딩 및 검색을 포함하고 DB 통신은 제외했다. 질문은 표현과 문맥도 달라져 속성명 삭제만의 인과 효과로 볼 수 없다. 정확도 우선으로 BGE-M3를 유지한다. 단일 정답 소규모 비교이며 실제 서비스 정확도로 일반화할 수 없다.

공용 pgvector에서 가벼운, 용량 큰은 1위가 무게, 용량이다. 가벼운 노트북은 전체 속성 검색에서 노트북 수납=예가 1위이고 무게가 2위다. 수치 조건을 찾는 경우 아래처럼 후보를 제한하면 예시 4개 모두 정답이 1위다. 조건 추출과 결과 필터링은 호출 측에서 수행한다.

~~~sql
SELECT name_key, label FROM catalog.name_embedding
WHERE model_version = $1 AND kind='value' AND starts_with(name_key,'numeric:')
ORDER BY embedding <=> $2::vector, name_key LIMIT 3;
~~~
