FROM python:3.11-slim

# System libraries the analysis modules need:
#   libgl1 / libglib2.0-0 -> opencv-python-headless runtime
#   libmagic1             -> python-magic MIME sniffing (Module 01)
#   tesseract-ocr         -> OCR engine (Module 12); -eng is the language data
#   binwalk / steghide / outguess -> bounded external checks in Module 08
#   ruby / file / binutils         -> zsteg and strings/file signatures
#   Java + Commons Math            -> StegExpose and the optional F5 helper
#   exiftool / 7zip / foremost     -> StegoVeritas preflight dependencies;
#                                    recursive extraction remains disabled
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    libgl1 \
    libglib2.0-0 \
    libmagic1 \
    file \
    binutils \
    ruby \
    binwalk \
    steghide \
    outguess \
    default-jre-headless \
    libcommons-math3-java \
    curl \
    ca-certificates \
    libimage-exiftool-perl \
    7zip \
    foremost \
    tesseract-ocr \
    tesseract-ocr-eng \
    && curl -fsSL https://github.com/RickdeJager/stegseek/releases/download/v0.6/stegseek_0.6-1.deb -o /tmp/stegseek.deb \
    && apt-get install -y --no-install-recommends /tmp/stegseek.deb \
    && rm -rf /var/lib/apt/lists/* /tmp/stegseek.deb

# zsteg is distributed as a Ruby gem. Pin the verified release so a rebuild
# cannot silently change forensic behaviour.
RUN gem install --no-document zsteg -v 0.2.14

# StegExpose is archived upstream and distributed as a stable jar. It is
# routed only to PNG/BMP because its detectors are lossless-image LSB tests.
RUN mkdir -p /opt/stegexpose \
    && curl -fsSL https://github.com/b3dk7/StegExpose/raw/master/StegExpose.jar \
       -o /opt/stegexpose/StegExpose.jar

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && pip check

# Official Kali wordlists snapshot; install once at build time. The hash is
# checked on the uncompressed dictionary so a failed download fails the build.
RUN mkdir -p /opt/iiads/wordlists \
    && curl --retry 3 --connect-timeout 20 --max-time 300 -fsSL \
       https://gitlab.com/kalilinux/packages/wordlists/-/raw/b6c91471/rockyou.txt.gz \
       -o /tmp/iiads-rockyou.txt.gz \
    && gzip -dc /tmp/iiads-rockyou.txt.gz > /opt/iiads/wordlists/rockyou.txt \
    && echo '16035fea7742cb0561c513de1d946eda5716d7de294e6c732449740096686173  /opt/iiads/wordlists/rockyou.txt' | sha256sum -c - \
    && rm /tmp/iiads-rockyou.txt.gz

RUN python -m venv /opt/aletheia \
    && /opt/aletheia/bin/pip install --no-cache-dir tensorflow-cpu==2.15.1 efficientnet==1.1.1 Pillow==11.3.0 \
    && curl --retry 3 -fsSL https://raw.githubusercontent.com/daniellerch/aletheia/fde51bf432187e9fb41fe03b8da3de9cee7096a4/aletheia-models/effnetb0-A-alaska2-steghide.h5 -o /opt/aletheia/steghide.h5

COPY . .

# app/config.py creates these on import too; making them here means the image
# is correct even when the static volume is mounted empty.
RUN mkdir -p app/static/uploads app/static/ela app/static/faces \
             app/static/ocr app/static/enhanced app/static/devices \
             app/static/stego app/static/segments

EXPOSE 8000

# Fails the container (and the compose healthcheck) if the app stops serving,
# rather than leaving a dead backend that still looks "up".
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4).status == 200 else 1)"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
