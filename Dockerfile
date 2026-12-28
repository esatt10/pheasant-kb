FROM node:22-alpine AS ui
WORKDIR /ui
COPY ui/package.json ui/package-lock.json ./
RUN npm ci
COPY ui/ ./
COPY extensions /extensions
ARG PHEASANT_BUILD_EXTENSIONS=
ENV VITE_PHEASANT_API_BASE=""
RUN PHEASANT_BUILD_EXTENSIONS="${PHEASANT_BUILD_EXTENSIONS}" npm run build

FROM python:3.12-slim AS runtime

LABEL org.opencontainers.image.title="pheasant" \
      org.opencontainers.image.description="A knowledge harness for you and your agents: your sources, indexed into one searchable, cited and interactive knowledge base" \
      org.opencontainers.image.source="https://github.com/esatt10/pheasant-kb" \
      org.opencontainers.image.licenses="AGPL-3.0-only OR LicenseRef-pheasant-commercial"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    PHEASANT_CONFIG=/config/pheasant.yaml \
    PHEASANT_UI_DIST=/app/ui \
    PHEASANT_IN_CONTAINER=1

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends git curl \
       libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 fonts-inter \
    && rm -rf /var/lib/apt/lists/*

ARG PHEASANT_EXTRAS=mcp,agent,vector,wasm,grpc,analytics,otel
COPY pyproject.toml README.md LICENSE /app/
RUN PHEASANT_EXTRAS="${PHEASANT_EXTRAS}" python -c "import os,subprocess,sys,tomllib; p=tomllib.load(open('pyproject.toml','rb'))['project']; extras=[x for x in os.environ.get('PHEASANT_EXTRAS','').split(',') if x]; optional=p.get('optional-dependencies',{}); missing=[x for x in extras if x not in optional]; missing and (_ for _ in ()).throw(ValueError(f'unknown extras: {missing}')); deps=list(p['dependencies']) + [dep for x in extras for dep in optional[x]]; subprocess.check_call([sys.executable,'-m','pip','install','--no-cache-dir',*deps])"
COPY src /app/src
COPY .agents/skills /app/.agents/skills
COPY scripts/benchmark_mutations.py /app/scripts/benchmark_mutations.py
COPY scripts/benchmark_job_publication.py /app/scripts/benchmark_job_publication.py
RUN pip install --no-cache-dir --no-deps .
ARG PHEASANT_BUILD_EXTENSIONS=
RUN --mount=type=bind,source=extensions,target=/extensions \
    PHEASANT_BUILD_EXTENSIONS="${PHEASANT_BUILD_EXTENSIONS}" python -c "import os,re,subprocess,sys; names=[name.strip() for name in os.environ['PHEASANT_BUILD_EXTENSIONS'].split(',') if name.strip()]; assert all(re.fullmatch('[a-z][a-z0-9-]{0,39}',name) for name in names); names and subprocess.check_call([sys.executable,'-m','pip','install','--no-cache-dir',*['/extensions/'+name for name in names]])"

COPY --from=ui /ui/dist /app/ui
COPY pheasant.example.yaml /app/pheasant.default.yaml
COPY docker-entrypoint.sh /app/docker-entrypoint.sh
RUN chmod +x /app/docker-entrypoint.sh

RUN useradd --create-home --uid 10001 pheasant \
    && mkdir -p /state /exports /workspace /config /memory \
    && chown -R pheasant:pheasant /state /exports /app /config /memory
USER pheasant
LABEL org.opencontainers.image.pheasant.authorization="roles-v1"

EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD curl -fsS http://127.0.0.1:8765/health || exit 1

ENTRYPOINT ["/app/docker-entrypoint.sh"]
CMD ["serve"]
