# 대화 평가와 운영 분리

서비스에서는 CHAT_ENDPOINT가 있어도 사전과 이름 벡터로 해석한다. 상품 순위를 정한 다음 근거만 설명 서버에 전달한다. 실패 시 검증된 고정 문구를 쓴다. 서비스 요청으로 해석 모델이나 평가 기록을 켤 수 없다. 사진 검색 활성 설정은 변경하지 않는다.

## 오프라인 평가

README의 로컬 실행 환경에 ML 채점기 의존성을 준비한다. CHAT_DAY, 상품 스냅샷, 순위 모델을 고정한다. evaluation용 실행에서만 검수된 80문항 ID를 허용한다. 저장소 밖의 접근이 제한된 경로에 매번 새 파일을 쓴다.

```sh
python capture323.py --method rule --version rule-v1 --output "$CHAT_LOG_DIR/rule.jsonl" F24 U12
# 기본 모델 전용 CHAT_ENDPOINT와 CHAT_MODEL을 지정한 후
python capture323.py --method base --version "$CHAT_MODEL" --output "$CHAT_LOG_DIR/base.jsonl" F24 U12
# 비교 전용 LoRA 서버·모델명으로 전환한 후
python capture323.py --method lora --version "$CHAT_MODEL" --output "$CHAT_LOG_DIR/lora.jsonl" F24 U12
```

각 줄에서 question_id, method, version, row를 읽어 ml.llm.chat_pilot.capture(manifest, method, question_id, version, row)에 전달한다. 기존 입력 해시와 직전 질문을 보존하며 직전 검색이 성립하지 않으면 수집을 중단한다. 평가 경로의 기본 모델과 LoRA만 모델 해석을 시도한다. 실패한 응답 원문은 저장하지 않는다. 동일 문항의 순위와 근거가 달라지면 세 방식의 동일 조건 비교에서 제외하고 ML 채점기에서 판정한다. 모의 실행은 실측으로 제출하지 않는다.

## 요청과 화면 표시 연결

row.call_id, row.trace.request_id, row.log.request_id, row.reply.request_id가 일치해야 한다. row.output은 해석 JSON 문자열 또는 실패 사유이고 row.evidence는 순서가 있는 evidence.v1이다. log.interpretation_ms는 해석 시간, log.elapsed_ms는 서버 계산 시간이다. 운영 turns.jsonl에 평가용 원문·근거 사본을 추가하지 않는다.

웹에서는 window.addEventListener('shopping-chat-timing', e => console.log(e.detail))로 요청 ID, 결과, 두 번째 애니메이션 프레임 시각 및 화면 대기 시간을 별도로 수집한다. 화면 표시 시각은 브라우저 프레임 기준 근사치다. 응답 전 네트워크 단절처럼 요청 ID를 받지 못한 경우에는 null로 남겨 서버 처리 시간과 혼동하지 않는다. 독립 평가 CLI 결과와 실서비스 화면 측정은 별개 요청이다.
