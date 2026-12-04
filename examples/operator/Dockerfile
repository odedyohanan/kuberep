# Multi-arch (amd64/arm64/...) Python base, pinned by index digest. No package installs at build
# time: the controller uses only the Python standard library, so builds need no network access.
FROM python:3.13-alpine@sha256:9ef1a599f863231c3d91e941389bfdc4a2d6070557243d54df1a4e57015b960e
COPY controller.py /app/controller.py
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
USER 65532:65532
EXPOSE 8080
ENTRYPOINT ["python", "/app/controller.py"]
