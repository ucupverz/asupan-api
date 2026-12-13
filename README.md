# Asupan Digital — Backend API

Flask + Telethon. Menangani order web, QRIS, bukti transfer, dan pengiriman akun
Netflix via bot Telegram (@asupanorderbot).

## Env yang wajib diset
| Key | Isi |
|---|---|
| `BOT_TOKEN` | token bot dari @BotFather |
| `ADMIN_CHAT_ID` | Telegram ID admin (@titipkopi) |
| `TITIPKOPI_STRING_SESSION` | StringSession akun titipkopi (rahasia) |
| `SELLER_TELEGRAM` | `titipkopi` |

Tanpa env tersebut server tetap jalan tapi mode bot/userbot mati.

## Endpoint
- `GET /api/config` — QRIS + info toko
- `POST /api/orders` — buat order
- `POST /api/orders/<code>/proof` — upload bukti transfer
- `GET /api/orders/<code>` — status + akun

## Deploy
Render Blueprint: lihat `render.yaml`. Atau Docker: `docker build -t asupan-api .`

> File session/DB/config **tidak** masuk repo (lihat `.gitignore`).
