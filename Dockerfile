FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 TZ=Europe/Berlin DATA_DIR=/data
RUN pip install --no-cache-dir tzdata
WORKDIR /app
COPY common.py collector.py report.py run_reports.py probe.py replay.py gold.py web.py ticker.py publish.py metrics.py ./
COPY web ./web
HEALTHCHECK --interval=60s --timeout=5s --start-period=120s \
  CMD python -c "import os,time,sys; sys.exit(0 if time.time()-int(open('/data/heartbeat').read())<180 else 1)"
CMD ["python", "collector.py"]
