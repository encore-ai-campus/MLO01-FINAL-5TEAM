# 319번 모델 비교용 질문 해석 검증

[최종 평가 절차](FINAL_EVALUATION.md)에서 소수 문항의 요청별 수집·채점을 먼저 확인한다. 공식 80문항의 세 방식 비교, 장애 대체와 배치 중 홈 표시 시간은 별도로 검증한다.

공용 `interpretation.v1`과 PM의 `category_groups.csv` 원본을 파일 인자로 읽는다. 로컬 검수 환경은 Python 3.12.14와 jsonschema 4.26.0이다. 이 모듈에서 네트워크 호출이나 모델 로딩을 하지 않는다.

## 연결 순서

1. 비교 시작 시 `Interpretation`을 새로 만든다. 생성자는 두 파일을 한 번씩 읽고 원본 SHA-256을 대조한다. 다르면 비교를 중단한다. 실행 중에는 읽어 둔 판을 유지한다.
2. `structured_outputs()`의 반환값을 요청의 동명 필드에 넣는다. 응답이 잘렸거나 완료에 실패했다면 그 사유를 별도로 기록한다. 시간 초과·거절·형식 위반도 비교 대상에 남긴다.
3. 정상 종료 응답에서 `message.content` 원문 문자열을 전달한다. 미리 객체로 변환하거나 키를 정렬하면 중복 키가 사라질 수 있다. 결과의 상품 존재 여부, 가격 순서, 질문 의미와 정답 일치는 별도 대조한다.

```python
from ml.llm.generation import Interpretation, OutputError

contract = Interpretation(schema_path, catalog_path)
request_fields = {"structured_outputs": contract.structured_outputs()}
generation_sha256 = contract.generation_sha256

def inspect_content(raw_content):
    try:
        return {"valid": True, "interpretation": contract.validate(raw_content)}
    except OutputError as exc:
        return {"valid": False, "reason": exc.reason, "path": exc.path}
```

`generation_sha256`은 생성용 JSON 객체만 UTF-8로 직렬화한 값이다. 키 순서를 유지하고 구분자 공백과 끝 개행을 생략한다. 요청 전체의 해시와 구분한다.

## 원본 확인

공용 `interpretation.schema.json`은 Git 원본(LF)과 Windows에서 `core.autocrlf=true`로 받은 사본(CRLF)의 SHA-256을 [각각 고정한다](generation.py). 파일을 변환하지 않고 읽은 바이트 그대로 대조한다. 줄바꿈을 섞거나 공백·내용을 바꾸면 `schema_sha256 mismatch`로 중단한다. PM의 `category_groups.csv`는 원본 해시 하나만 사용하며 줄바꿈이 달라져도 `catalog_sha256 mismatch`로 중단한다.

스키마를 갱신할 때는 두 사본의 차이가 줄바꿈뿐인지 확인한 뒤 공용 조건과 생성 분기, 시험, 두 기대 해시를 함께 검토한다.

## 로컬 명령

작업 사본 루트에서 실행한다. `SCHEMA`와 `CSV`에는 각각 원본 파일 경로를 넣는다. 두 번째 명령은 표준 입력으로 응답 본문 문자열 하나를 받는다. 입력 원문을 표준 출력에 싣지 않는다. 공용 형식이 같은 저장소에 있으면 `SCHEMA` 인자를 생략할 수 있다. 기본값은 실행 모듈 위치에서 찾은 저장소의 `libs/llm/interpretation.schema.json`이다. Python에서도 `Interpretation(catalog_path=catalog_path)`로 같은 경로를 쓴다.

```text
python -B -X utf8 -m ml.llm request SCHEMA CSV
python -B -X utf8 -m ml.llm validate SCHEMA CSV
```

정상은 종료 코드 0, 출력 거절은 1이다. 경로·해시 오류나 Draft 2020-12를 지원하는 jsonschema가 없는 환경에서는 종료 코드 2로 중단한다. 준비 오류는 모델 응답 실패율에 포함하지 않는다. 모델 비교 전 검수 환경에서 `request`가 성공하는지 먼저 확인한다. 기본 하네스의 단위 시험에는 이 패키지가 필요하지 않다.

## 시험 범위

- 일반 단위 시험은 `python -B -m unittest discover -s ml/llm/tests -v`로 실행한다. 표준 라이브러리로만 원문 파싱, 잘못된 파일의 거절, 참조 개수 분기를 확인한다. 환경변수와 외부 원본이 없어도 실행한다.
- 실제 파일 통합 검수는 jsonschema를 설치한 검수 환경에서 `ML_CATEGORY_GROUPS`에 PM의 원본 CSV 경로를 지정하고 `python -B -m unittest -v ml.llm.tests.contract_checks`로 실행한다. Windows 새 사본에서는 `ML_INTERPRETATION_SCHEMA`를 설정하지 않아야 해당 사본의 스키마를 사용한다. 별도 파일을 검수할 때만 이 변수에 경로를 지정한다. 파일 누락과 SHA-256 불일치는 검수 실패다. 가상 원본이나 자동 내려받기를 사용하지 않는다.
- 같은 환경에서 `python -B -m unittest -v ml.llm.tests.checkout_checks`를 실행한다. 먼저 스키마 원본 해시를 확인하고 줄바꿈이 섞인 파일은 시험 준비 단계에서 거부한다. 검증한 원본으로만 LF와 CRLF 임시 파일을 만들어 생성 요청과 해시가 같은지, 스키마 내용이나 CSV 줄바꿈을 바꾸면 거부하는지 확인한다.

## 적용 범위

- [생성 분기](projection.py)는 공용 키 순서, 참조, 정렬, 연산, 수치, 분류 270개를 활용한다. 한 조건이라도 기준 상품을 요구하면 참조 한 개를 남기는 방식으로 분기한다. `changes`의 자유 분류명에는 상황용 키 목록을 강제하지 않는다.
- [원문 검사](generation.py)는 JSON 형식, 중복 키, 비정상 수, 공용 Draft 2020-12 전체 조건과 PM 분류표를 검사한다. 생성 문법이 허용한 중복 배열과 공백 문자열도 거절한다. 생성 문법에 다시 맞춰 쓰거나 실패 출력을 자동 보정하지 않는다.
- xgrammar의 문자열·토큰 제약은 JSON 키의 순서나 정수의 표기에 더 엄격할 수 있다. 원문 검사는 유효한 JSON 객체의 키 순서에 의존하지 않는다. 서버의 실제 제약 지원, 모델별 지연 시간과 정확도는 실측이 필요하다.
