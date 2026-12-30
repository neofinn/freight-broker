# The built-in CRM and TMS: separate, empty copies of Kokal CRM and TMS at fixed versions. To update, change the commits.
FROM node:22-bookworm AS kokal
ARG CRM_COMMIT=d866b0a238b265021dd67518260ed224131897db
ARG TMS_COMMIT=a6e32b76fcead79fd5cd5026deaa54327aa82012
RUN set -e; for app in "crm $CRM_COMMIT" "tms $TMS_COMMIT"; do set -- $app; \
      git init -q /kokal/$1; cd /kokal/$1; \
      git fetch -q --depth 1 https://github.com/neofinn/kokal-$1 $2; git checkout -q FETCH_HEAD; \
      npm ci --omit=dev --silent; rm -rf .git; done

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

COPY --from=kokal /usr/local/bin/node /usr/local/bin/node
COPY --from=kokal /kokal /opt/kokal
ENV KOKAL_DIR=/opt/kokal
RUN node --version

COPY pyproject.toml README.md ./
COPY salesbot ./salesbot
RUN pip install --no-cache-dir .

RUN useradd --create-home salesbot && mkdir -p /data && chown salesbot /data
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
ENV SALESBOT_DATA_DIR=/data SALESBOT_WEB_HOST=0.0.0.0
VOLUME ["/data"]
EXPOSE 8000

ENTRYPOINT ["docker-entrypoint.sh"]
CMD ["python", "-m", "salesbot", "web"]
