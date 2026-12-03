-- #183 구매 전환 예측 기록 테이블 및 세션당 쿠폰 1회 제한 제약
-- 적용 대상: 예측 DB(CONVERSION_DATABASE_DSN 대상 PostgreSQL 15+ / 18)

CREATE SCHEMA IF NOT EXISTS conversion;

CREATE TABLE IF NOT EXISTS conversion.prediction (
    prediction_id            text PRIMARY KEY,
    source                   text NOT NULL CHECK (source IN ('replay', 'web', 'loadtest', 'test')),
    replay_run_id            text,
    user_id                  text,
    session_id               text NOT NULL,
    raw_session_id           text,
    event_id                 text NOT NULL,
    sequence                 bigint NOT NULL,
    event_type               text NOT NULL CHECK (event_type IN ('view', 'cart', 'purchase')),
    occurred_at              timestamptz(3) NOT NULL,
    replay_clock_at          timestamptz(3) NOT NULL,
    produced_at              timestamptz(3) NOT NULL,
    created_at               timestamptz(3) NOT NULL DEFAULT clock_timestamp(),
    input_event_id           text,
    input_occurred_at        timestamptz(3),
    input_version            text,
    feature_revision         text,
    inputs                   jsonb,
    status                   text NOT NULL CHECK (status IN ('ok', 'invalid_input')),
    reason                   text,
    purchase_probability     double precision CHECK (purchase_probability BETWEEN 0 AND 1),
    coupon_eligible          boolean NOT NULL,
    conversion_model_version text NOT NULL,
    model_format             text,
    model_artifact_sha256    text,
    model_bundle_sha256      text,
    coupon_rule_version      text NOT NULL,
    label_version            text NOT NULL,
    coupon_claimed_at        timestamptz(3),
    coupon_shown             boolean,
    coupon_shown_at          timestamptz(3),
    published_at             timestamptz(3),
    -- 같은 출처·실행(비재생 NULL 포함)·행동 ID의 예측은 1건만 저장한다.
    CONSTRAINT predictions_one_per_event
        UNIQUE NULLS NOT DISTINCT (source, replay_run_id, event_id),
    CONSTRAINT predictions_coupon_claim_shown_check
        CHECK (coupon_claimed_at IS NULL OR coupon_shown IS NOT FALSE)
);

-- 쿠폰 안내는 같은 출처·실행(비재생 NULL 포함)·세션당 1회만 허용한다.
CREATE UNIQUE INDEX IF NOT EXISTS predictions_one_coupon_per_session
    ON conversion.prediction (source, replay_run_id, session_id)
    NULLS NOT DISTINCT
    WHERE coupon_claimed_at IS NOT NULL;

-- 다음 화면에서 띄울 쿠폰 조회(선점 완료 후 아직 안내하지 않은 예측)
CREATE INDEX IF NOT EXISTS predictions_pending_coupon
    ON conversion.prediction (source, replay_run_id, session_id)
    WHERE coupon_claimed_at IS NOT NULL AND coupon_shown IS NULL;

-- 세션 종료 후 구매 정답 연결 조회
CREATE INDEX IF NOT EXISTS predictions_by_session
    ON conversion.prediction (source, replay_run_id, session_id);

-- Kafka 발행을 확인하지 못한 예측 조회(시험 출처 제외)
CREATE INDEX IF NOT EXISTS predictions_unpublished
    ON conversion.prediction (created_at)
    WHERE published_at IS NULL AND source <> 'test';
