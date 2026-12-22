FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --only-binary=:all: -r requirements.txt
COPY server.py team.py sensors.py collector.py ./
COPY static ./static
RUN groupadd --gid 10001 dashboard && useradd --uid 10001 --gid 10001 dashboard \
    && mkdir /data && chown dashboard:dashboard /data
USER 10001:10001
ENV DASHBOARD_BIND=0.0.0.0 DASHBOARD_DATA=/data PYTHONDONTWRITEBYTECODE=1
EXPOSE 8080
CMD ["python", "server.py"]
