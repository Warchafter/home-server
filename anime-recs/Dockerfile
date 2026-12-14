# Anime Recs — seasonal anime picks from your MAL history (see app.py)
# Pinned patch release (Diun skips this locally built image — bump by hand)
FROM python:3.12.16-slim

RUN useradd --uid 1000 --user-group --no-create-home ar \
 && mkdir /data && chown 1000:1000 /data

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# demo.py (synthetic data for UI work) and the tests deliberately not copied
COPY app.py recommend.py mal.py sonarr.py ./
COPY static ./static

USER ar
# /data is a named volume; Docker seeds a new volume with this directory's
# ownership (1000), so no manual chown is needed
VOLUME /data
EXPOSE 8000
CMD ["python", "app.py"]
