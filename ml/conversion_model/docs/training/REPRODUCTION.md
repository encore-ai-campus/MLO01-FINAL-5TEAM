# 구매 전환 예측 10월 학습 재현 증빙

MLO01T5-173의 공식 공용 2% 구매 전환 예측 모델을 11월 30일에 재현 학습했습니다. 11월 27일 원실행의 Git 커밋은 확인되지 않았으며, PM은 재현 커밋과 산출물 대조 기록을 학습 코드 버전 증빙으로 인정했습니다.

## 소스와 학습 설정

| 항목 | 값 |
|---|---|
| 재현 커밋 | [`f901db3d50b487f6d77f295ab03c4267ae8a71ef`](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/commit/f901db3d50b487f6d77f295ab03c4267ae8a71ef) |
| 공용 표본 버전 | `rees46-2019-oct-dec-2pct-v1` |
| 학습 설정 SHA-256 | `901ee912d2d0d7bcab7c19cead62b7b84ebee1687e896a7071559d2ea28d378b` |
| 학습 소스 파일 목록 SHA-256 | `3f4f63da8ffebbf1d6e6888ed3ce4ae7fb586eb83711da9c206e7e0c3a91bae5` |

재현 실행이 기록한 학습 소스 25개를 원본 커밋의 파일과 대조했습니다. 학습 설정은 11월 27일 원본 보고서와 SHA-256이 같습니다. 10월 27~31일 개발 평가에서 같은 예측·정답 118,815행을 비교했습니다.

| 대조 파일 | 11월 27일과 11월 30일의 공통 SHA-256 |
|---|---|
| `logistic.json` | `1c197410ff4f945daed603f4ab6e63a8ab625f31addcfcfc356df29425284d9b` |
| `lightgbm.txt` | `dafb8c547aefe4450e002642d27969d983c1ad7000e26b96e44fd00b1e64de93` |
| `preprocessor.json` | `7b41c490e03037b4ccef42972439efa703b1b06b31093e9c20a4fecc5c80acab` |
| `comparison.csv` | `f2fd0ca7760ab9a00c9bb702544f2ace3ad79df56022c96c0ce81544f32d7b17` |
| `first_coupon_targets.csv` | `95964d73d86a961808144cca813078364c8a8162a35cfa4a1ea2304e945b58f0` |

## 백엔드 파일 호출 검수

오재석 님은 11월 30일 공유폴더 `share/ml-kim/MLO01T5-173_백엔드_호출검수/`의 `logistic.json`과 `input.json`을 사용했습니다. 상품 102를 조회한 뒤 104를 장바구니에 추가한 사례에서 입력 6개가 일치했고, 구매 확률 `0.13299370166339736`(약 13.30%), `coupon_eligible=true`를 재현했습니다. [Plane 173번](https://ohio-carlo-lip-associate.trycloudflare.com/team3/browse/MLO01T5-173/)

실제 API의 동일 요청 재시도, `prediction_id`·`conversion_model_version` 유지, DB 저장 1건과 쿠폰 표시 1회는 183번 백엔드 연동 후 확인합니다. [Plane 183번](https://ohio-carlo-lip-associate.trycloudflare.com/team3/browse/MLO01T5-183/)
