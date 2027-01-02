FROM python:3.12-slim
WORKDIR /app
COPY web/ ./web/
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY outbound.py operations.py speech_player.mjs speech.py screening.py watching.py hearing.py vision.py mood.py peer_memory.py social.py homecoming.py spending.py budget.py initiative.py household.py rooms.py growth.py reflection.py dreams.py interests.py contact.py life.py snapshots.py archive.py backup.html promises.py relationship.py formation.py app.py gateway.py home_memory.py retrieval.py store.py ./
RUN mkdir -p /app/backups && chown 10001 /app/backups
USER 10001
CMD ["python","-m","uvicorn","app:app","--host","0.0.0.0","--port","8080","--workers","1"]
