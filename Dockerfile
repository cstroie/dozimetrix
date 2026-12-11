# syntax=docker/dockerfile:1
# Dozimetrix: one image for every role (web, DICOM receiver, query/retrieve, HIS worker).
# See docs/deploy.md, "Docker". Configuration: /etc/dozimetrix/dozimetrix.toml (mounted);
# data and the site secret: /var/lib/dozimetrix (a volume: back it up).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1

RUN useradd --system --home-dir /var/lib/dozimetrix --create-home --uid 10001 dozimetrix

LABEL org.opencontainers.image.title="Dozimetrix" \
      org.opencontainers.image.description="Patient radiation exposure monitoring for medical imaging" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.source="https://github.com/cstroie/dozimetrix"

# tesseract reads the dose pages some scanners send as screenshots (ingest/dosepage.py)
RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/dozimetrix
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY dozimetrix ./dozimetrix
# Install exactly the versions in uv.lock (the 30-day quarantine applies), then the app itself.
# The extras: numpy for DX/CR image quality and the grading viewer, Pillow for the dose pages.
RUN --mount=from=ghcr.io/astral-sh/uv:0.8.6,source=/uv,target=/bin/uv \
    uv export --locked --no-dev --no-emit-project --extra imagequality --extra ocr -o /tmp/requirements.txt \
    && pip install -r /tmp/requirements.txt \
    && pip install --no-deps . \
    && rm -rf /opt/dozimetrix/dozimetrix /root/.cache /tmp/requirements.txt

COPY deploy/docker/entrypoint.sh /usr/local/bin/dozimetrix-entrypoint
RUN chmod 0755 /usr/local/bin/dozimetrix-entrypoint

USER dozimetrix
WORKDIR /var/lib/dozimetrix
VOLUME ["/var/lib/dozimetrix"]
EXPOSE 8104 11112

ENTRYPOINT ["dozimetrix-entrypoint"]
CMD ["serve"]
