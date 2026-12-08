# Command Center — read-only live dashboard (see app.py)
# Pinned patch release (Diun skips this locally built image — bump by hand)
FROM python:3.12.16-slim

RUN useradd --uid 1000 --user-group --no-create-home cc

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# demo.py (synthetic data for UI work) deliberately not copied
COPY app.py state.py sources.py journeys.py ./
COPY static ./static

USER cc
EXPOSE 8000
CMD ["python", "app.py"]
