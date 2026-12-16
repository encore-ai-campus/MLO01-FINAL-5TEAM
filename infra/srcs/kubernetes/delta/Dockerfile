ARG DATA06_IMAGE=team5/data06-dev:0331c73
FROM spark:4.2.0-scala2.13-java21-python3-ubuntu AS spark_distribution

FROM ${DATA06_IMAGE} AS connectors
# Resolve the same packages as dev's Delta job during the build.
RUN set -eu; \
    touch /tmp/resolve.py; \
    spark-submit --master 'local[1]' \
        --conf spark.jars.ivy=/tmp/ivy \
        --conf spark.jars.ivySettings=/opt/data06/ivy.xml \
        --packages io.delta:delta-spark_2.13:4.4.1,org.apache.spark:spark-sql-kafka-0-10_2.13:4.2.0,org.apache.hadoop:hadoop-aws:3.5.0,software.amazon.awssdk:bundle:2.35.4 \
        /tmp/resolve.py; \
    mkdir /resolved; \
    for jar in /tmp/ivy/jars/*.jar; do \
        artifact=${jar##*/}; \
        filename=${artifact#*_}; \
        module=$(printf '%s\n' "$filename" | sed -E 's/-[0-9]+\.[0-9].*\.jar$//'); \
        if ! ls "$SPARK_HOME/jars/$module"-[0-9]*.jar >/dev/null 2>&1; then \
            cp "$jar" "/resolved/$filename"; \
        fi; \
    done

FROM ${DATA06_IMAGE} AS app
RUN apt-get update && apt-get install -y --no-install-recommends patch
COPY table-paths.patch /tmp/table-paths.patch
RUN sed -i 's/\r$//' /opt/data06/refined.py /tmp/table-paths.patch \
    && patch --batch --forward --fuzz=0 -p3 -d /opt/data06 < /tmp/table-paths.patch

FROM ${DATA06_IMAGE}
COPY --from=connectors /resolved/ /opt/spark/jars/
COPY --from=app /opt/data06/refined.py /opt/data06/refined.py
COPY --from=spark_distribution /opt/entrypoint.sh /opt/entrypoint.sh
RUN apt-get update && apt-get install -y --no-install-recommends tini gosu \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 185 --gid 0 --home-dir /opt/spark/work-dir --no-create-home spark \
    && install -d -o 185 -g 0 -m 0775 /opt/spark/work-dir
ENV HOME=/opt/spark/work-dir
WORKDIR /opt/spark/work-dir
USER 185:0
ENTRYPOINT ["/opt/entrypoint.sh"]
