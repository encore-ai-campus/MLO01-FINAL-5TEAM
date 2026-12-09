FROM scratch AS team_model
ADD https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM.git#87246a591425513b41c2f8a2736f5d76d98ff163 /

FROM scratch AS ranking_selection
ADD https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM.git#e73075294125615490ee59607aa2ca16955e8e20 /

FROM python:3.12-slim
ENV PYTHONPATH=/opt/team:/opt/team/data-pipeline:/opt/team/data-pipeline/data06
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 && rm -rf /var/lib/apt/lists/*
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 WEB_CONCURRENCY=2 REC_DB_POOL_MIN=2 REC_DB_POOL_MAX=4 REC_RANK_CONCURRENCY=4 OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 PROMETHEUS_MULTIPROC_DIR=/tmp/prometheus_multiproc
WORKDIR /app
COPY requirements.txt .
RUN python -m pip install --disable-pip-version-check --no-cache-dir -r requirements.txt
COPY main.py serving_metrics.py bundle_storage.py request_bundle.py relation_lookup.py postgres_relations.py serving_runtime.py serving_tasks.py ./
COPY conversion_model.py conversion_predictions.py screen_state.py pg_retry.py ./
COPY detail_recommendations.py ./
COPY conversion_request_worker.py ./
COPY --from=team_model /ml/conversion_model/models/logistic/model.py /ml/conversion_model/models/logistic/features.py /opt/team/ml/conversion_model/models/logistic/
COPY --from=team_model /ml/conversion_model/models/logistic/bundle_registry.py /ml/conversion_model/models/logistic/calibration.py /opt/team/ml/conversion_model/models/logistic/
COPY --from=team_model /ml/conversion_model/storage.py /opt/team/ml/conversion_model/
COPY --from=team_model /libs/features/purchase_sequence.py /libs/features/recommendation_interest.py /libs/features/product_category.py /opt/team/libs/features/
COPY --from=team_model /data-pipeline/audit_2pct.py /opt/team/data-pipeline/
COPY --from=team_model /data-pipeline/reco /opt/team/data-pipeline/reco
COPY --from=team_model /ml/rec_model/hybrid_replay.py /ml/rec_model/artifact_readiness.py /ml/rec_model/price_policy.py /opt/team/ml/rec_model/
COPY --from=ranking_selection /ml/rec_model/serving_selection.py /opt/team/ml/rec_model/
# Keep request arguments and the serving adapter from the same checkout.
COPY --from=recommendation_model /inference.py /opt/team/ml/rec_model/
COPY --from=team_model /ml/rec_model/candidates /opt/team/ml/rec_model/candidates
COPY --from=team_model /ml/rec_model/data_prep/team_sessions.py /opt/team/ml/rec_model/data_prep/
# Training lineage includes these offline adapters; hash their source without importing them.
COPY --from=team_model /ml/rec_model/lineage.py /opt/team/ml/rec_model/
COPY --from=team_model /ml/rec_model/price_inputs/team_training.py /ml/rec_model/price_inputs/team_handoff.py /opt/team/ml/rec_model/price_inputs/
COPY ranking_input_version.py ./
COPY --from=feature_reader /online_features/ /opt/team/data-pipeline/data06/online_features/
COPY --from=feature_reader /redis_connection.py /opt/team/data-pipeline/data06/
COPY online_features/ ./online_features/
COPY feature_store.py online_session.py online_candidates.py online_ranking.py replay_request_generator.py ./
COPY fallback_popularity.py fallback_base.json fallback_base.json.sha256 ./
USER nobody
CMD ["python", "-m", "serving_metrics", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
