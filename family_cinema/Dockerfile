FROM node:22-bookworm-slim AS frontend
WORKDIR /build
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# Supervisor may supply its own BUILD_FROM; this runtime requires Python.
FROM python:3.12-slim-bookworm
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app/backend
COPY backend/requirements.lock ./
RUN pip install --no-cache-dir -r requirements.lock
COPY backend/family_cinema ./family_cinema
COPY backend/alembic ./alembic
COPY backend/alembic.ini ./
COPY --from=frontend /build/dist /app/static
CMD ["uvicorn", "family_cinema.main:production_app", "--factory", "--host", "0.0.0.0", "--port", "8099", "--no-proxy-headers", "--no-access-log"]
