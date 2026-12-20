# mistnet decoy server image.
#
# Pure standard-library Python (no pip packages, no C extensions), so an Alpine
# base with its small musl-based Python is enough and keeps the image tiny.
# Build context is the mistnet/ root (see docker-compose.yml), so the server
# source is copied from there. Config and firmware are mounted at run time, not
# baked in, so no operator detail ever lands in the image.

FROM python:3.13-alpine

WORKDIR /app
# Unbuffered stdout so request logs appear live in `docker logs`.
ENV PYTHONUNBUFFERED=1
COPY server/fota_server.py /app/server/fota_server.py

# config.toml, firmware/ and logs/ are bind-mounted at run time.
EXPOSE 8080
ENTRYPOINT ["python3", "/app/server/fota_server.py", "--config", "/app/config.toml"]
