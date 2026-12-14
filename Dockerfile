FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY archive.py backup.html promises.py relationship.py formation.py app.py gateway.py home_memory.py retrieval.py store.py ./
USER 10001
CMD ["python","-m","uvicorn","app:app","--host","0.0.0.0","--port","8080","--workers","1"]
