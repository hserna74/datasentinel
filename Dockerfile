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
    ffmpeg \
    gcc \
    musl-dev

COPY requirements.txt .

# Forzar la actualización absoluta de pip, herramientas y todas las dependencias a su última versión
RUN pip install --no-cache-dir --upgrade pip setuptools wheel && \
    pip install --no-cache-dir --upgrade --upgrade-strategy eager -r requirements.txt

COPY app.py .
COPY task_manager.py .
COPY routes/ ./routes/
COPY database.py .
COPY backup.py .
COPY settings.py .
COPY photo_validation.py .
COPY filesystem_backup.py .
COPY notifications.py .
COPY logging_setup.py .
COPY email_notifications.py .
COPY operation_manifest.py .
COPY heif_support.py .
COPY backup_verification.py .
COPY build_info.py .
# Modules imported by app.py / filesystem_backup.py must be included in the image.
COPY events.py .
COPY visual_similarity.py .
COPY templates/ ./templates/
COPY static/ ./static/

EXPOSE 5000

CMD ["python", "app.py"]
