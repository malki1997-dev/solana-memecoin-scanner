# Crypto Memecoin Scanner 24/7 (Solana Live Stream HUD)

Architecture Full-Stack complète pour le scan en temps réel (24/7) des nouveaux memecoins Solana via **DexScreener**, l'audit de sécurité automatique et à la demande (`!check`) via **RugCheck**, la détection de **Whale Alerts** et **Breaking News**, avec synthèse vocale **Edge-TTS** et interface **Angular 1920x1080 Dark Mode** optimisée pour diffusion OBS / YouTube / Twitch sans barre de défilement.

---

## Structure du Projet

```text
memcoins/
├── .env.example              # Modèle des variables d'environnement (aucune URL codée en dur)
├── .env                      # Configuration locale active
├── docker-compose.yml        # Orchestration multi-arch (linux/amd64 & linux/arm64 Oracle Ampere)
├── backend/                  # Python 3.13 + FastAPI + Uvicorn + WebSockets + httpx + edge-tts
│   ├── Dockerfile
│   ├── requirements.txt
│   ├── config.py
│   ├── scanner.py            # Boucle 10s DexScreener Solana + Audit RugCheck (SAFE/WARNING/DANGER)
│   ├── news_bot.py           # Breaking News (CryptoPanic / RSS Fallback) + Détection WHALE BUY
│   ├── main.py               # WebSocket /ws/live + POST /api/check/{token_address} + Edge-TTS
│   └── tests/
│       └── test_backend.py   # Tests unitaires et d'intégration FastAPI / WebSocket
└── frontend/                 # Angular 19 Standalone (Dark Mode, 1920x1080 fixe sans scrollbar)
    ├── Dockerfile            # Multi-arch Node 22 Alpine -> Nginx Alpine + injection env.js
    ├── nginx.conf
    ├── docker-entrypoint.sh
    └── src/
        ├── environments/environment.ts
        └── app/              # Layout 3 zones + Bandeau défilant + QR Code dynamique + Audio/TTS
```

---

## Lancement en Local

### 1. Backend (FastAPI + Scanner + Edge-TTS)
```bash
cd backend
pip install -r requirements.txt
pytest
uvicorn main:app --host 0.0.0.0 --port 8000
```

### 2. Frontend (Angular 1920x1080 Broadcast HUD)
```bash
cd frontend
npm install
npm start
```
Ouvrir ensuite `http://localhost:4200` (en résolution 1920x1080 ou source navigateur OBS 1920x1080).

---

## Déploiement Docker Multi-Arch (AMD64 / ARM64 Oracle Cloud Ampere)

```bash
cp .env.example .env
docker compose up --build -d
```
