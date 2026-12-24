FROM python:3.13-slim

ARG GIT_SHA=unknown
LABEL org.opencontainers.image.source="https://github.com/Gopakumar7/MindzAssetManagementPlatform" \
      org.opencontainers.image.revision="${GIT_SHA}" \
      org.opencontainers.image.title="MindZen ALCM Backend"

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN groupadd --gid 10001 mindzen \
    && useradd --uid 10001 --gid 10001 --shell /usr/sbin/nologin --no-create-home mindzen

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=10001:10001 . .

USER 10001:10001

EXPOSE 8000

HEALTHCHECK --interval=10s --timeout=5s --start-period=15s --retries=5 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health/ready', timeout=3)"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
