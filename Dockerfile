FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TZ=America/Sao_Paulo
WORKDIR /srv
RUN apt-get update && apt-get install -y --no-install-recommends tzdata postgresql-client && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
RUN useradd -r -u 1001 kura && mkdir -p /srv/dados && chown -R kura /srv/dados
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]

# Alvo exclusivo para VPS dedicada de cliente (PAPEL=no):
# remove fisicamente todos os arquivos do painel central `kura`.
FROM base AS cliente
RUN rm -rf \
    /srv/app/console_kura.py \
    /srv/app/ativacao.py \
    /srv/app/templates/console \
    /srv/app/migrations/001_plataforma.sql
USER kura

# Alvo padrão (VPS da FGG tech / TrueNAS — PAPEL=gestao ou PAPEL=tudo):
# mantém o painel central `kura` e os utilitários de provisionamento.
FROM base AS gestao
COPY Dockerfile docker-compose.yml requirements.txt ./fonte/
COPY deploy ./fonte/deploy
USER kura
