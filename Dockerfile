FROM python:3.12-slim
# Standard library only: nothing to install.
WORKDIR /app
COPY server.py ./
COPY static ./static
RUN useradd --system --uid 10001 --home-dir /app marksman \
    && mkdir -p /app/data && chown marksman /app/data
USER marksman
ENV MARKSMAN_HOST=0.0.0.0 \
    MARKSMAN_PORT=6600 \
    MARKSMAN_DB=/app/data/marksman.db \
    PYTHONUNBUFFERED=1
EXPOSE 6600
VOLUME ["/app/data"]
CMD ["python", "server.py"]
