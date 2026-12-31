# 쇼핑 도우미 사진 검색

기본값은 꺼짐이다. Django 웹의 실시간 쇼핑 화면에서만 사진을 받는다.
추천 서버, 파이프라인, 재학습에는 연결하지 않는다. 외부 LLM 호출 없이 SigLIP과 한국어 색상·원화 조건을 조합한다.

## 이미지와 파일 준비

- 팀 하네스에서 관리하는 requirements.txt는 그대로 둔다. 운영 이미지 담당자가 웹과 적재 작업에
  Python 3.12 CPU 의존성 `numpy==2.6.0 Pillow==13.0.0 onnxruntime==1.32.0`을 별도 제공해야 한다.
  Linux 이미지에서는 import와 CPUExecutionProvider 사용 여부를 먼저 확인한다.
- 웹과 적재 작업에 동일한 읽기 전용 볼륨을 마운트하고 `SHOP_VISION_DIR=/models/shop-siglip`을 지정한다.
  아래 3개 파일은 디렉터리 바로 아래에 둔다. 모델은 Xenova/siglip-base-patch16-224
  리비전 4649052661e53c7000355844105f8a1792088239 의 onnx/vision_model.onnx이다.
  벡터는 저장소의 store/photo_manifest.json 순서다. 사진은 상품 ID.webp가 들어 있는 #543과 동일한 ZIP이다.
  사진 검색은 #543이 없어도 볼륨에서 썸네일을 제공한다. 운영 파일은 Git에 포함하지 않는다.

```text
f89d41bac7f4d4b87e010a467d93f98689d708916ed22f5a07f96fdfa26f475f  siglip-base-patch16-224-vision_model.onnx
524b94487814a97cd09f776c1d83a87d2985ff254f8ba2bda32142f55c68e9fc  siglip-base-patch16-224.npy
0a062db30f2634443ff3b8cc9def6fac85a0d56c29fcaa55c1c73e96e50c15fe  shop-photos.zip
```

## 적용 순서

1. 웹 DB 관리자가 vector 확장과 전용 vision 스키마를 준비한다. 기존 스키마가 있다면 소유자와 용도를 확인한다.
   적재 계정에는 vision의 USAGE·CREATE 및 전용 표 SELECT·INSERT·UPDATE, catalog.product_history 읽기 권한이 필요하다.
   PostgreSQL 연결은 기존 Django 환경변수를 사용한다. DB 비밀번호는 Secret에서만 주입한다.
2. 새 웹 버전을 시작하기 전에 web 폴더에서 `python manage.py load_shop_photos`를 실행한다.
   기존 색인도 다시 적재해야 한다. 기존 표에는 보조색 열 `accent text`가 추가되므로 최초 변경은
   표 소유자 권한으로 실행하거나 관리자가 먼저 `ALTER TABLE vision.products_768 ADD COLUMN IF NOT EXISTS accent text`를 적용한다.
   열 추가와 재적재 중에는 표 잠금이 발생할 수 있으므로 사진 검색이 한가한 시점에 진행한다.
   모델·벡터·사진 검사 및 표본 3개 재인코딩을 거친 뒤 vision.products_768에 단일 트랜잭션으로 반영한다.
   원본 표는 변경하지 않는다. 2,000개 ID와 상품 이력 대조에 실패하면 롤백한다.
3. 웹 계정에는 vision USAGE와 vision.products_768 SELECT만 추가한다.
   기존 catalog.product_history 읽기도 필요하다. 웹 계정으로 `python manage.py load_shop_photos --check-only`를 실행해
   Verified 2000을 확인한다. 운영자 권한으로 웹을 실행하지 않는다.
4. 웹에만 `CHAT_ENABLED=1`, `SHOP_PHOTO_SEARCH=1`을 적용한다. 정적 JS/CSS를 같이 갱신한다.
   프록시에서 /api/chat/photo/ 및 하위 경로를 Django로 전달하고 본문 5 MiB를 허용한다.
   워커마다 모델 1개를 지연 로드하므로 메모리와 첫 요청 시간을 확인한다. 추론은 워커당 동시에 1건이다.
   활성화 후 실제 사진 업로드와 후속 질문, 상품 이동을 확인한다. 실패 시 SHOP_PHOTO_SEARCH=0으로 복귀한다.

## 확인 범위

- JPEG/PNG/WebP 최대 5 MiB·1,600만 픽셀. 검색 서버는 원본 파일을 저장하지 않는다.
  후속 요청은 세션별로 서명된 벡터와 조건을 사용한다. 서명은 암호화가 아니다.
  HTTPS와 동일한 Django 서명 키가 필요하며 요청·응답 본문은 로그에 담지 않는다. 마지막 성공 후 10분에 만료된다.
- 사진 검색에는 코사인 거리 상위 5개를 표시한다. 후속 조건은 첫 상품과 같은 상품군 전체에 적용한다.
  예시는 검은색 → 10만 원 이하 → 갈색으로 → 가격 무관 → 조건 초기화다.
  검정 → 10만 원 이하 → 파란 포인트 → 보조색 해제 순으로 입력하면 주색과 예산은 유지된다.
  주색과 보조색을 모두 지정하려면 '검정 바탕에 파란 포인트'처럼 역할을 명시한다.
  녹색 검색은 짙은 녹색을 포함하며 짙은 녹색만 따로 지정할 수도 있다.
  사진 적재 시 배경을 제외하고 넓은 색 영역에서 보조색을 최대 하나 추정한다. 작은 장식과 조명,
  비슷한 색상은 실제와 다를 수 있다. 복잡한 제외 문장은 지원하지 않는다.
