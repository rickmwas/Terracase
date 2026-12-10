FROM python:3.13-slim
WORKDIR /app

RUN adduser --disabled-password --gecos "" appuser

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
RUN chown -R appuser /app
USER appuser

# Default: run the agent worker (connects to LiveKit and waits for rooms)
CMD ["python", "agent.py", "start"]
