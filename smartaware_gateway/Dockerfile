# Built by Home Assistant on the Pi from this folder. src/ is a copy of the project's gateway/ (made by sync.py).
FROM python:3.12-alpine
WORKDIR /opt/sa-gateway
COPY src/ ./src/
RUN pip install --no-cache-dir ./src && rm -rf ./src
COPY run.py /run.py
CMD ["python", "-u", "/run.py"]
