FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    DAIZHANG_DATA_DIR=/data \
    DAIZHANG_HOST=0.0.0.0 \
    DAIZHANG_PORT=8790

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY daizhang ./daizhang
RUN pip install . \
    && useradd --system --uid 1000 --home /data daizhang \
    && mkdir -p /data && chown daizhang /data

USER daizhang
VOLUME ["/data"]
EXPOSE 8790

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8790/healthz', timeout=3).status == 200 else 1)"

CMD ["python", "-m", "daizhang", "serve", "--proxy-headers"]
