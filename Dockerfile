# mealie-sidecar: one small image, three services. Each service runs a
# different script from /app (see docker-compose.yml). Stdlib Python only.
FROM python:3.13-alpine
LABEL org.opencontainers.image.title="mealie-sidecar" \
      org.opencontainers.image.description="AI auto-tagging and recipe pictures for Mealie" \
      org.opencontainers.image.source="https://github.com/hibikipr/mealie-sidecar" \
      org.opencontainers.image.licenses="MIT"
RUN adduser -D -H -u 10001 helper
WORKDIR /app
COPY app/ /app/
RUN python -m py_compile /app/*.py
USER helper
CMD ["python", "-u", "/app/autotag.py"]
