FROM python:3.13-alpine
LABEL lab=observability
WORKDIR /app
COPY chaos.py .
ENV PYTHONUNBUFFERED=1
USER nobody
ENTRYPOINT ["python", "chaos.py"]
