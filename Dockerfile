FROM python:3.11-alpine

WORKDIR /app

# Build metadata is injected by CI; defaults keep local builds usable.
ARG BUILD_NUMBER=unknown
ARG BUILD_COMMIT=unknown
ARG BUILD_DATE=unknown
ENV DATASENTINEL_BUILD_NUMBER=${BUILD_NUMBER} \
    DATASENTINEL_BUILD_COMMIT=${BUILD_COMMIT} \
    DATASENTINEL_BUILD_DATE=${BUILD_DATE}

# Forzar la actualización completa de paquetes del sistema operativo base
RUN apk update && apk upgrade --no-cache && \
    apk add --no-cache \
    libheif-dev \
    libraw-dev \
    libexif-dev \
    exiftool \
    tzdata \
    ffmpeg \
    gcc \
    musl-dev

COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip setuptools wheel && \
    pip install --no-cache-dir --upgrade --upgrade-strategy eager -r requirements.txt

# All runtime Python code, Flask routes, templates and static assets live together.
COPY application/ ./application/

EXPOSE 5000
CMD ["python", "application/app.py"]
