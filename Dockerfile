FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 SCOPELEDGER_ENV=production SCOPELEDGER_HOST=0.0.0.0 SCOPELEDGER_PORT=8080 \
    SCOPELEDGER_DB_PATH=/data/scopeledger.db
RUN useradd --create-home --uid 10001 app && mkdir /data && chown app /data
WORKDIR /srv/scopeledger
COPY backend ./backend
COPY frontend ./frontend
USER app
VOLUME /data
EXPOSE 8080
HEALTHCHECK CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8080/api/health')" || exit 1
# SCOPELEDGER_SECRET_KEY and SCOPELEDGER_PUBLIC_URL must be provided at run time.
CMD ["python", "backend/app/main.py"]
