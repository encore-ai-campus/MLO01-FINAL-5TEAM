# 3주-데이터-04 공통 피처 검증 (2026-12-02)

## 결과와 O/X
| 항목 | 로컬 | 팀 |
|---|---|---|
| 학습·조회 공통 관심 계산 연결 | O | 실제 API 연결 X |
| 실제 Redis/Delta 후보 100개·float32 피처 18개 비교 | O · 차이 0 | 팀 환경 X |
| 6일 전 장바구니·자정·두 브라우저·미래 제외 | O | 팀 통합 X |
| available_at 동일 시각은 이전 판본 | O | 팀 통합 X |
| 12월 카테고리 10·11월 마지막 값 보정·신규 unknown | O | 실제 12월 평가 작업 연결 X |
| 10월 학습 표 재생성 | O · 요청 26,000, 후보 행 2,600,000 | ML 재전달·수신 X |
| Redis 관심 목록 MEMORY USAGE | O · 30,401명, 79,149,248 bytes | 팀 전체 사용자·확정 예산 비교 X |

## 구현
libs/features/recommendation_interest.py의 공통 계산을 학습과 온라인 조회가 함께 사용한다. 배치 20+10개에 오늘의 관심 기록을 합치고 다시 자르지 않는다. 현재 세션 기여분을 빼서 이전 세션 관심을 얻는다.
12월 보정은 category_reference.py와 libs/features/product_category.py에서 제공한다. 10·11월만으로 107,633개 상품 참조를 만들었고, 원본 카탈로그는 변경하지 않는다. 학습 PriceState에 category_reference를 넘겨 적용한다. 실제 12월 평가 호출부의 참조 전달은 후속 연결 대상이다.

## 근거
- ML 공통 코드 단위 시험: 21개 통과(ml-parity-tests.log).
- 실제 Redis/Delta 시험: verification.json. 100×18 배열, 후보 순서 모두 동일. 합성 경계 입력을 사용했다.
- 학습 표: ranking/verification.json. 공용 10월 표본 848,343행을 SQLite 입력과 대조. 10/8·15·22·25 기존 관계표 재사용, 모든 후보의 과거 시점 및 같은 방문 미래 구매 정답 검사 통과.
- 새 Parquet은 기존 배포본을 덮어쓰지 않은 새 산출물이다. 모델 재학습·성능 평가는 하지 않았다.

## 메모리
10·11월 공용 2% 표본에서 11/18 이전 7일 관심 목록을 계산했다. 30,401명 사용자 키 합계 75.48 MiB, 평균 2,603.51 bytes, p95 8,256 bytes, 최대 10,304 bytes. Redis 전체 used_memory 증가 80,098,064 bytes. TTL 8일.
기존 11/19 임시 견적 256MiB의 29.49%이지만, 관심 목록만의 값이다. 현재 팀 승인 예산과 전체 사용자 용량은 미확인으로 남긴다.

## PM 댓글 초안
@ducks9372 #170 공통 관심 계산을 학습·온라인 조회에 연결하고 로컬 검증했습니다. 실제 Redis·Delta 입력 기준 후보 100개와 특징 18개 차이 0건이며, 6일 전 장바구니·자정 경계·두 브라우저·available_at 경계·12월 카테고리 보정 시험을 통과했습니다. 10월 학습 표도 기존 주별 관계표로 26,000요청·2,600,000행 재생성했습니다. 2% 표본 30,401명의 관심 키 메모리는 75.48MiB였습니다. 첨부에 코드·검증 JSON·시험 로그·학습 표를 넣었습니다. 팀 API 연결, ML 재수신, 전체 사용자 기준 메모리와 확정 예산 대조는 남아 있습니다.

## 12/02 추가 연결
- ranking_replay CLI에 --category-reference 경로를 추가했다. 10·11월 참조 JSON을 PriceState에 전달하고 결과에 category_reference_sha256을 기록한다.
- 호출 예: python -m ml.rec_model.ranking_replay [기존 인자] --category-reference category-reference-oct-nov.json
- 기존 학습·재생 회귀 시험 6개 통과. 실제 12월 전체 평가와 팀 API 적용은 미실행이다.
