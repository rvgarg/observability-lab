FROM python:3.13-alpine
LABEL lab=observability
WORKDIR /app
COPY app.py .
# Tickets live in sqlite under /data, which compose mounts as a named volume.
ENV TICKET_DB=/data/tickets.db PYTHONUNBUFFERED=1
RUN mkdir /data
EXPOSE 8088
CMD ["python", "app.py"]
