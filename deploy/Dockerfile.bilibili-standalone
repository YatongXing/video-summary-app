FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN sed -i "s|http://deb.debian.org|https://deb.debian.org|g" /etc/apt/sources.list.d/debian.sources \
    && apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

COPY deploy/bilibili/requirements.txt /opt/bilibili/requirements.txt
RUN pip install --no-cache-dir --no-deps --require-hashes -r /opt/bilibili/requirements.txt

COPY backend/app/bilibili_evidence.py /opt/bilibili/
COPY deploy/bilibili/egress.py deploy/bilibili/extract.py deploy/bilibili/runner.py /opt/bilibili/

RUN useradd --system --uid 10001 --create-home appuser
USER 10001:10001
WORKDIR /opt/bilibili
ENTRYPOINT ["python", "-B"]
CMD ["/opt/bilibili/runner.py"]
