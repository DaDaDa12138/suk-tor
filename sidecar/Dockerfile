FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
RUN pip install --no-cache-dir fastapi==0.162.0 uvicorn==0.54.0 httpx==0.28.1
COPY oneshot_proxy.py /app/oneshot_proxy.py

EXPOSE 6119
CMD ["python", "-m", "uvicorn", "oneshot_proxy:app", "--host", "0.0.0.0", "--port", "6119"]
