FROM python:3.12-slim-trixie
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg libheif-examples \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir pillow==13.0.0 pypdfium2==5.15.2 \
    && useradd --uid 10001 --create-home --shell /usr/sbin/nologin opener
COPY src/pheasant/media/opener.py /worker/opener.py
USER 10001
ENTRYPOINT ["python", "-I", "/worker/opener.py", "serve"]
