FROM python:3.11-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app

WORKDIR /app

RUN apt-get update \
    && apt-get install --no-install-recommends -y ca-certificates git \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /tmp/requirements.txt
RUN python -m pip install --no-cache-dir --requirement /tmp/requirements.txt \
    && python -m pip check \
    && rm /tmp/requirements.txt

COPY *.py /app/workflow_builder/
RUN mkdir -p /workspace /skills /templates /qualification

EXPOSE 8080/tcp
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
    CMD ["python", "-m", "workflow_builder.server", "--healthcheck"]
CMD ["python", "-m", "workflow_builder.server"]
