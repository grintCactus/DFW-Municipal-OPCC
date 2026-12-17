# DFW Municipal OPCC: the page as one container.
#
# deploy/tools/build_package.py puts this file together with what it copies: models/, data/, shared/, web/ and known_answer/.
# It builds on linux/arm64 (the server) and linux/amd64. deploy/server/docker-compose.yml says how it runs.
FROM python:3.12-slim

LABEL org.opencontainers.image.title="DFW Municipal OPCC" \
      org.opencontainers.image.source="https://github.com/grintCactus/DFW-Municipal-OPCC"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Tesseract reads scanned schedules, pdftotext (poppler) the PDFs that hold text.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
        tesseract-ocr tesseract-ocr-eng tesseract-ocr-osd poppler-utils \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip install --only-binary=:all: -r /app/requirements.txt

# shared/ocr_engines.py looks for Tesseract under tools/tesseract, as on the computer it was written on.
RUN set -eux; \
    tessdata="$(dirname "$(find /usr/share/tesseract-ocr -name eng.traineddata | head -n 1)")"; \
    test -f "$tessdata/osd.traineddata"; \
    mkdir -p /app/tools/tesseract/bin /app/tools/tesseract/share; \
    ln -s "$(command -v tesseract)" /app/tools/tesseract/bin/tesseract; \
    ln -s "$tessdata" /app/tools/tesseract/share/tessdata; \
    command -v pdftotext

# What changes least comes first, so that an update of the programs copies the programs only.
COPY models/ /app/models/
COPY data/ /app/data/
COPY known_answer/ /app/known_answer/
COPY shared/ /app/shared/
COPY web/ /app/web/

# The programs are compiled once here: the folder is read-only when the page runs. web/.local is where the answers of DeepSeek are
# kept; the server puts a folder of its own there.
RUN python -m compileall -q /app/shared /app/web && mkdir -p /app/web/.local

USER 1000

ENV BIDEST_PUBLIC=1 PORT=7860
EXPOSE 7860

HEALTHCHECK --interval=30s --timeout=5s --start-period=120s --retries=3 \
  CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/api/health' % os.environ.get('PORT', '7860'), timeout=4)" || exit 1

CMD ["python", "web/run.py", "--public"]
