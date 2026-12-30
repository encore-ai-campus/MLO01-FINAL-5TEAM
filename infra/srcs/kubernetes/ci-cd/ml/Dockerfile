ARG ML_BASE_IMAGE=ml_base
FROM $ML_BASE_IMAGE

USER root
RUN pip install --no-cache-dir \
        -r ml/conversion_model/requirements-training.txt \
        -r ml/requirements-trial-registry.txt \
        pandas==2.2.3 pyarrow==26.0.1 deltalake==1.7.0 \
    && pip check
USER ubuntu
