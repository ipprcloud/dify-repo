# base image
ARG BASE_IMAGE
FROM ${BASE_IMAGE} AS base

# production stage
FROM base AS production

ENV FLASK_APP=app.py
ENV EDITION=SELF_HOSTED
ENV DEPLOY_ENV=PRODUCTION
ENV CONSOLE_API_URL=http://127.0.0.1:5001
ENV CONSOLE_WEB_URL=http://127.0.0.1:3000
ENV SERVICE_API_URL=http://127.0.0.1:5001
ENV APP_WEB_URL=http://127.0.0.1:3000

EXPOSE 5001

ENV PYTHONIOENCODING=utf-8

# Copy source code
COPY --chown=dify:dify . /app/api/
