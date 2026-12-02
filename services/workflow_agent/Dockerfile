FROM python:3.11-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app

WORKDIR /app

COPY requirements.txt /tmp/requirements.txt
RUN python -m pip install --no-cache-dir --requirement /tmp/requirements.txt \
    && python -m pip check \
    && rm /tmp/requirements.txt

COPY *.py /app/workflow_agent/

EXPOSE 8081/tcp
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
    CMD ["python", "-m", "workflow_agent.server", "--healthcheck"]

CMD ["python", "-m", "workflow_agent.server"]
