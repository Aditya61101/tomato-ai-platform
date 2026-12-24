FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY server.py verify.py ./
USER 65532:65532
ENV PYTHONDONTWRITEBYTECODE=1
RUN python verify.py
CMD ["uvicorn", "server:create_app", "--factory", "--host", "0.0.0.0", "--port", "8090", "--no-access-log", "--limit-concurrency", "24"]
