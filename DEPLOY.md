# Deploying DevOps Copilot on AWS EC2 (t3.micro)

One container, Docker Compose, the index stored on the instance in `./data`.

## 1. Instance

- AMI: Ubuntu Server 24.04 LTS, type `t3.micro`, 20 GB gp3 root volume.
- Security group (inbound):
  - `80/tcp` from `0.0.0.0/0`
  - `443/tcp` from `0.0.0.0/0`
  - `22/tcp` from **your IP only** (`x.x.x.x/32`)
  - nothing else; port 8000 stays closed, the container is only reachable through the reverse proxy below.
- Outbound: allow all (Gemini API, GitHub for docs).

## 2. Install Docker

```bash
sudo apt-get update
sudo apt-get install -y docker.io docker-compose-v2
sudo usermod -aG docker ubuntu
newgrp docker
```

## 3. Get the code and the key

```bash
git clone https://github.com/<you>/devops-copilot.git
cd devops-copilot
echo 'GEMINI_API_KEY=AIza...' > .env   # read by docker compose; never commit this file
chmod 600 .env
```

## 4. Build the index (once, and after each docs refresh)

A t3.micro has 1 GB RAM, so build the image and run ingest with swap enabled:

```bash
sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile
docker compose build
./fetch_docs.sh
docker compose run --rm copilot python ingest.py
```

`./data` is bind-mounted into the container, so the index survives restarts and rebuilds.

## 5. Run

```bash
docker compose up -d
curl http://localhost:8000/health   # {"status":"ok"}
```

`restart: unless-stopped` in `docker-compose.yml` brings the container back after a reboot or crash.

## 6. HTTPS on 80/443 with Caddy

```bash
sudo apt-get install -y caddy
sudo tee /etc/caddy/Caddyfile > /dev/null <<'EOF'
copilot.example.com {
    reverse_proxy 127.0.0.1:8000
}
EOF
sudo systemctl restart caddy
```

Point the DNS record at the instance; Caddy obtains and renews the certificate.

## 7. Updating

```bash
git pull
docker compose build
docker compose up -d
```

Refresh the docs with `./fetch_docs.sh && docker compose run --rm copilot python ingest.py`; only new or changed chunks are embedded.
