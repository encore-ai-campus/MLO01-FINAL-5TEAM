# PR #168 리뷰 반영 검증

2026-12-03 · 데이터 파이프라인 변경만 적용.

- `delta.tables`와 PySpark 함수의 import를 실제 Delta 저장/학습표 작업 함수 안으로 옮겼다. `label_group`은 공통 UTC 변환과 순수 정답 판정만 사용하며 session_outcomes·stream을 import하지 않는다.
- `main()`에서만 SparkSession 생성 함수를 불러온다. 정답 판정 시험 4개는 Spark·Delta import를 모두 차단한 자식 프로세스에서도 skip 없이 통과한다.
- 관련 단위·회귀21개 통과(skip0). 별도로 Spark는 제공하되 Delta import를 차단한 전체 시험은80개 중67개 통과·13개 환경 조건상 skip, 오류/실패0이다. 시험 이미지에는 저장소가 쓰는 LightGBM4.7·SciPy1.15.3·Narwhals2.29·psutil7 및 libgomp를 제공했으며 운영 이미지를 변경한 것은 아니다.
- 실제 Spark4.2/Delta4.4.1 작업 재실행: 새 예측 형식 경계15/15, 16입력→15정답, 재실행15행·내용동일, 저장된 팀시험예측4건의 정답/상태차이0.
- 작성자용 `PM_답글.txt`는 PR 변경 목록에서 제외했다. 이후 전달문은 로컬 전달 ZIP에만 둔다. 기존 Git 이력을 강제로 재작성하거나 완전히 삭제했다는 뜻은 아니다.
- 공유폴더 업로드는 서버 복구 후 진행할 배포 사항이며, 리뷰 요청에 따라 병합 조건과 구분한다.
