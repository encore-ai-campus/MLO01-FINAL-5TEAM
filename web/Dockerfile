FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 GUNICORN_WORKERS=2 GUNICORN_THREADS=2 GUNICORN_TIMEOUT=30
WORKDIR /app
COPY requirements.txt .
RUN python -m pip install --disable-pip-version-check --no-cache-dir -r requirements.txt
COPY manage.py ./
COPY cartsite ./cartsite
COPY store ./store
COPY preview323/web_auth323.py ./preview323/web_auth323.py
COPY templates ./templates
COPY static ./static
USER nobody
EXPOSE 8000
CMD ["sh", "-c", "exec gunicorn cartsite.wsgi:application --bind 0.0.0.0:8000 --workers ${GUNICORN_WORKERS:-2} --threads ${GUNICORN_THREADS:-2} --timeout ${GUNICORN_TIMEOUT:-30} --keep-alive 5"]
