FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . /app
RUN DEBUG=true python manage.py collectstatic --noinput
RUN useradd --create-home spark
RUN chown -R spark:spark /app
USER spark
CMD ["sh","-c","gunicorn config.wsgi:application --bind 0.0.0.0:${PORT:-8080} --workers 1 --threads 10 --timeout 60"]