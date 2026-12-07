# Superset for PennyPerfect (card 9.3). The lean image has no database drivers: add the StarRocks
# client (docs.starrocks.io: Apache Superset). The image is pinned by tag and digest, pulled from
# Docker Hub directly (not the Scarf gateway); the client by version only (a hash pin is for
# production). Both versions are reviewed changes.
FROM apache/superset:6.1.0@sha256:16b50bbef6648912a79e3293d418fefa743ce555d36c5af6b85d859119ed7f88

USER root
RUN . /app/.venv/bin/activate && uv pip install --no-cache "starrocks==1.3.5"
COPY --chown=superset superset_config.py /app/pythonpath/superset_config.py
COPY --chown=superset --chmod=755 bootstrap.sh /app/pp/bootstrap.sh
COPY --chown=superset create_admin.py /app/pp/create_admin.py
USER superset

CMD ["/app/pp/bootstrap.sh"]
