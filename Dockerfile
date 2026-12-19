FROM python:3.12.16-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# The fictional scan and receipt review need only Python and the base image's timezone data.
FROM runtime AS market
COPY src/agentic_trading_lab/ ./agentic_trading_lab/
USER 10001:10001
ENTRYPOINT ["python", "-m", "agentic_trading_lab"]
CMD ["scan-market"]

FROM runtime AS worker-files
COPY pyproject.toml ./
COPY src/ ./src/
COPY fixtures/ ./fixtures/
COPY tests/ ./tests/
# The isolated permissions test copies this source into its own temporary directory.
COPY scripts/init-d1-secrets.py ./scripts/
COPY vault/Example.md ./vault/Example.md

# Override with --build-context staged=<directory>. Missing inputs fail offline.
FROM scratch AS staged
FROM runtime AS offline-install
COPY requirements.lock /payload/app/
COPY --from=worker-files /app/ /payload/app/
ARG SOURCE_DATE_EPOCH
RUN --network=none --mount=type=bind,from=staged,target=/staged \
    --mount=type=bind,from=worker-files,source=/app,target=/app,rw \
    : "${SOURCE_DATE_EPOCH:?Set the source revision timestamp}" \
    && echo '48fec46bda7f5b1638b9e959889bfbc20491247d402d120bb152687eb48143d7  /staged/libgomp1.deb' | sha256sum -c - \
    && dpkg-deb --extract /staged/libgomp1.deb /payload \
    && python -m pip install --root=/payload --no-index --find-links=/staged --only-binary=:all: \
       --no-cache-dir --no-compile --require-hashes -r /payload/app/requirements.lock \
    && export PYTHONPATH=/payload/usr/local/lib/python3.12/site-packages \
    && python -m pip install --root=/payload --no-index --no-cache-dir --no-compile --no-build-isolation --no-deps . \
    && python -m pip check \
    && find /payload -exec touch -h -d "@$SOURCE_DATE_EPOCH" {} +

FROM runtime AS worker-offline
COPY --from=offline-install /payload/ /
USER 10001:10001
ENTRYPOINT ["agentic-lab"]
CMD ["--help"]

# Keep the full worker as the default target for existing Compose builds.
FROM runtime AS worker
COPY requirements.lock ./
RUN python -m pip install --no-cache-dir --require-hashes -r requirements.lock
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1=12.2.0-14+deb12u1 && rm -rf /var/lib/apt/lists/*
COPY --from=worker-files /app/ ./
RUN python -m pip install --no-cache-dir --no-index --no-deps --no-build-isolation .

USER 10001:10001
ENTRYPOINT ["agentic-lab"]
CMD ["--help"]
