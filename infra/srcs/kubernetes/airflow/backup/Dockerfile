FROM seonghyeonjo2/final-project@sha256:b1a1fff4905a21d5b60429a98cfc719dca134bb86dc5c73cbf98e43bacc8dd0c
USER root
RUN apt-get update \
    && apt-get install -y --no-install-recommends openssh-client \
    && rm -rf /var/lib/apt/lists/*
USER ubuntu
