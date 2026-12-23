FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt constraints.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd --system --uid 10001 --create-home medroute
COPY medroute/ medroute/
COPY alembic/ alembic/
COPY alembic.ini .
USER medroute
EXPOSE 8000
CMD ["python", "-m", "medroute.bootstrap"]
