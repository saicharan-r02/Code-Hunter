# CodeHunter in one image. The same image runs the dashboard/API ("serve") and the workers ("worker").
FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    CODEHUNTER_HOME=/data

WORKDIR /opt/codehunter
COPY pyproject.toml README.md LICENSE ./
COPY codehunter ./codehunter
RUN pip install ".[ai]" \
 && useradd --create-home --uid 1000 hunter \
 && mkdir -p /data /repos \
 && chown hunter /data /repos

USER hunter
EXPOSE 8765
HEALTHCHECK --interval=15s --timeout=4s --start-period=10s \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8765/api/health', timeout=3).status == 200 else 1)"
ENTRYPOINT ["hunt"]
CMD ["serve", "--host", "0.0.0.0", "--port", "8765"]
