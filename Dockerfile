FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN useradd --create-home --uid 10001 app

COPY requirements.txt ./requirements.txt
RUN python -m pip install --upgrade pip && \
    python -m pip install -r requirements.txt && \
    python -m spacy download en_core_web_sm && \
    python -m guardrails_ai.detect_pii.post_install

COPY --chown=app:app . .
RUN mkdir -p /app/logs && chown -R app:app /app

USER app

EXPOSE 5000
CMD ["python", "app.py"]
