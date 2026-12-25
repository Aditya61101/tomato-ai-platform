FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY gateway_model.py demo.py verify_demo.py server.py copilot.py verify.py verify_chat.py ./
USER 65532:65532
ENV PYTHONDONTWRITEBYTECODE=1
RUN python verify.py && python verify_chat.py && python verify_demo.py
CMD ["uvicorn", "server:create_app", "--factory", "--host", "0.0.0.0", "--port", "8090", "--no-access-log", "--limit-concurrency", "24"]
