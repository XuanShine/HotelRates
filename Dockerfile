# Image of HotelRates: the scheduler (run.py) and the web interface (run_ui.py)
FROM python:3.14-slim

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

WORKDIR /app

ENV PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    UV_SYSTEM_PYTHON=1 \
    UV_LINK_MODE=copy \
    TZ=Europe/Paris

# Dependencies and browser come before the code: changing the code does not reinstall them.
# libatomic1 is needed by Playwright and missing from the slim image.
COPY requirements.txt ./
RUN apt-get update \
    && apt-get install -y --no-install-recommends libatomic1 \
    && uv pip install --system --no-cache -r requirements.txt \
    && python -m playwright install --with-deps --only-shell chromium \
    && rm -rf /var/lib/apt/lists/*

COPY . .

CMD ["python", "run.py"]
