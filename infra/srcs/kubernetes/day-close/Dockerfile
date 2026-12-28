FROM spark_runtime AS dependencies
USER root
# Pin Soda's PySpark dependency to the Spark distribution already in the image.
# Keep pip's dependency metadata; use the distribution's Python and JVM files.
RUN python3 -m pip install --no-cache-dir \
        'soda-sparkdf==4.31.0' 'pyspark[connect]==4.2.0' 'protobuf==6.33.5' \
        'boto3==1.44.13' 'psutil==7.0.0' PyYAML \
    && site="$(python3 -c 'import sysconfig; print(sysconfig.get_path("purelib"))')" \
    && rm -rf "$site/pyspark" \
    && ln -s /opt/spark/python/pyspark "$site/pyspark"
# Install the metadata dependency omitted by the base image's no-deps Delta wheel.
RUN python3 -m pip install --no-cache-dir 'delta-spark==4.4.1' && python3 -m pip check

FROM dependencies
COPY --from=team-dev data-pipeline/data09/daily_quality_batch.py data-pipeline/data09/quality_gate.py data-pipeline/data09/quality_summary.py data-pipeline/data09/verify_tools.py /opt/data09/
COPY --from=team-dev data-pipeline/data09/events_contract.yaml data-pipeline/data09/required_event_checks.txt data-pipeline/data09/local-limits.json /opt/data09/
COPY --from=team-dev data-pipeline/data09/fallback_popularity.py data-pipeline/data09/publish_fallback_popularity.py /opt/data09/
COPY --from=team-dev data-pipeline/data06/completion_guard.py /opt/data06/
# The base image contains the same Delta jars that dev's local harness resolves from Maven.
RUN grep -Fq 'return configure_spark_with_delta_pip(builder).getOrCreate()' /opt/data09/verify_tools.py \
    && sed -i 's/return configure_spark_with_delta_pip(builder).getOrCreate()/return builder.getOrCreate()/' /opt/data09/verify_tools.py
COPY --from=team-dev data-pipeline/data09/run.py data-pipeline/data09/boundary_coverage.py data-pipeline/data09/boundary_evidence.py data-pipeline/data09/boundary_publish.py data-pipeline/data09/online_commit.py /opt/data09/
# daily_interest.py is inherited from the shared data_runtime stage.
RUN sha256sum /opt/data09/run.py /opt/data09/boundary_coverage.py /opt/data09/boundary_evidence.py /opt/data09/boundary_publish.py /opt/data09/online_commit.py \
    /opt/data06/online_features/daily_interest.py > /opt/data09/day-close.sha256
ENV SPARK_LOCAL_IP=127.0.0.1 PYSPARK_SUBMIT_ARGS="--master local[2] --driver-memory 3g pyspark-shell"
USER 185:0
