# shop/server.py — Asupan Digital secure checkout + Telegram admin approve
# jalankan: python shop/server.py  -> http://127.0.0.1:8787
#
# alur:
# 1. buyer checkout di web -> POST /api/orders -> order pending_proof
# 2. popup tampil QRIS + tombol upload bukti -> POST /api/orders/<code>/proof
# 3. bukti dikirim ke Telegram admin (Saved Messages) + foto
# 4. admin balas "OK ASD-XXXX" -> server generate akun via @SSNetflixBot
#    -> kirim akun ke buyer (username Telegram) -> order delivered
# 5. popup buyer polling /api/orders/<code> -> berubah jadi detail akun

import asyncio
import json
import os
import re
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta

from flask import Flask, jsonify, request, send_file, send_from_directory

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(BASE)
STATIC = os.path.join(BASE, "static")
DB = os.path.join(BASE, "orders.db")
CONFIG = os.path.join(BASE, "config.json")

import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import netflix_orders as N

app = Flask(__name__, static_folder=None)

# ---------- config ----------
DEFAULT_CONFIG = {
    "seller_telegram": "titipkopi",
    "qris_payload": "",
    "qris_note": "Scan QRIS di atas, lalu upload bukti transfer.",
    "bot_token": "",
}
ENV = os.environ
def load_config():
    if os.path.exists(CONFIG):
        with open(CONFIG, encoding="utf-8") as f:
            cfg = json.load(f)
    else:
        cfg = {}
    merged = {**DEFAULT_CONFIG, **cfg}
    # env override (buat deploy cloud: Render/Railway/VPS)
    if ENV.get("BOT_TOKEN"):
        merged["bot_token"] = ENV["BOT_TOKEN"]
    if ENV.get("ADMIN_CHAT_ID"):
        merged["admin_chat_id"] = ENV["ADMIN_CHAT_ID"]
    if ENV.get("SELLER_TELEGRAM"):
        merged["seller_telegram"] = ENV["SELLER_TELEGRAM"]
    return merged

def save_config(cfg):
    with open(CONFIG, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)

# ---------- db ----------
def db():
    c = sqlite3.connect(DB, check_same_thread=False)
    c.execute('''CREATE TABLE IF NOT EXISTS shop_orders(
        code TEXT PRIMARY KEY, name TEXT, telegram TEXT,
        items TEXT, total INTEGER, status TEXT,
        proof_path TEXT, account TEXT,
        created_at TEXT, updated_at TEXT)''')
    try:
        c.execute("ALTER TABLE shop_orders ADD COLUMN buyer_chat_id TEXT")
    except sqlite3.OperationalError:
        pass
    try:
        c.execute("ALTER TABLE shop_orders ADD COLUMN working INTEGER DEFAULT NULL")
    except sqlite3.OperationalError:
        pass
    return c

def set_status(code, status, extra=None):
    c = db()
    sets = "status=?, updated_at=?"
    args = [status, datetime.utcnow().isoformat()]
    if extra:
        for k, v in extra.items():
            sets += f", {k}=?"
            args.append(v)
    args.append(code)
    c.execute(f"UPDATE shop_orders SET {sets} WHERE code=?", args)
    c.commit(); c.close()

def get_order(code):
    c = db()
    row = c.execute("SELECT code,name,telegram,items,total,status,proof_path,account,created_at,buyer_chat_id,working FROM shop_orders WHERE code=?", (code,)).fetchone()
    c.close()
    if not row:
        return None
    keys = ["code", "name", "telegram", "items", "total", "status", "proof_path", "account", "created_at", "buyer_chat_id", "working"]
    o = dict(zip(keys, row))
    o["items"] = json.loads(o["items"] or "[]")
    o["account"] = json.loads(o["account"]) if o["account"] else None
    return o

# ---------- qris png ----------
def ensure_qris(cfg):
    path = os.path.join(STATIC, "qris.png")
    if os.path.exists(path):
        return path
    import qrcode
    payload = cfg.get("qris_payload") or "ASUPAN DIGITAL - QRIS belum dikonfigurasi"
    img = qrcode.make(payload)
    os.makedirs(STATIC, exist_ok=True)
    img.save(path)
    return path

# ---------- bot API (inline buttons) ----------
import requests

bot_info = {}

def bot_token():
    return (load_config().get("bot_token") or "").strip()

def tg_api(method, **params):
    token = bot_token()
    if not token:
        return None
    try:
        r = requests.post(f"https://api.telegram.org/bot{token}/{method}",
                          json=params, timeout=40)
        return r.json()
    except Exception as e:
        print("[bot] api err:", repr(e))
        return None

def delivery_markup(account, code):
    row1 = []
    for label, key in [("💻 PC", "💻 PC Login"), ("📱 Mobile", "📱 Mobile Login"), ("📺 TV", "📺 TV Login")]:
        url = account["logins"].get(key)
        if url:
            row1.append({"text": label, "url": url})
    keyboard = []
    if row1:
        keyboard.append(row1)
    keyboard.append([
        {"text": "✅ WORKING", "callback_data": f"working:{code}"},
        {"text": "❌ NOT WORKING", "callback_data": f"notworking:{code}"},
    ])
    return {"inline_keyboard": keyboard}

def send_delivery_bot(chat_id, account, code):
    order = {"email": account["email"], "plan": account["plan"] or "-",
             "country": account["country"] or "-", "logins": account["logins"],
             "warranty_until": account["warranty_until"]}
    r = tg_api("sendMessage", chat_id=chat_id, text=N.fmt_delivery(order),
               reply_markup=delivery_markup(account, code),
               disable_web_page_preview=True)
    return bool(r and r.get("ok"))

def bot_notify_admin(text, photo_path=None):
    """kirim ke chat admin (Saved Messages) pake bot juga, fallback ke userbot"""
    if photo_path and admin_chat_id:
        with open(photo_path, "rb") as f:
            try:
                requests.post(f"https://api.telegram.org/bot{bot_token()}/sendPhoto",
                              data={"chat_id": admin_chat_id, "caption": text[:1000]},
                              files={"photo": f}, timeout=60)
                return True
            except Exception as e:
                print("[bot] sendPhoto err", repr(e))
                return False
    if admin_chat_id:
        r = tg_api("sendMessage", chat_id=admin_chat_id, text=text[:4000])
        return bool(r and r.get("ok"))
    return notify_admin(text, photo_path)

admin_chat_id = None
ADMIN_TARGET = None
bot_ready = threading.Event()
EXPECT_PHOTO = {}  # chat_id -> order code (nunggu screenshot)

def admin_order_card(text, code, photo_path=None):
    """kartu pesanan ke admin pakai BOT + tombol approve/reject"""
    target = ADMIN_TARGET or admin_chat_id
    if not (bot_token() and target):
        return notify_admin(text, photo_path)
    markup = {"inline_keyboard": [[
        {"text": "✅ DANA MASUK", "callback_data": f"approve:{code}"},
        {"text": "❌ TOLAK", "callback_data": f"reject:{code}"},
    ]]}
    if photo_path:
        try:
            with open(photo_path, "rb") as f:
                r = requests.post(f"https://api.telegram.org/bot{bot_token()}/sendPhoto",
                                  data={"chat_id": target, "caption": text[:1000],
                                        "reply_markup": json.dumps(markup)},
                                  files={"photo": f}, timeout=60)
            if r.ok:
                return True
            print("[bot] sendPhoto fail:", r.text[:200])
        except Exception as e:
            print("[bot] sendPhoto err:", repr(e))
    r = tg_api("sendMessage", chat_id=target, text=text[:4000], reply_markup=markup)
    if r and r.get("ok"):
        return True
    print("[bot] admin card gagal:", (r or {}).get("description", "?"), "— fallback userbot")
    return notify_admin(text, photo_path)

def bot_poller():
    global admin_chat_id, bot_ready
    token = bot_token()
    if not token:
        print("[bot] token kosong — mode bot mati, fallback teks aktif")
        return
    me = tg_api("getMe")
    if not me or not me.get("ok"):
        print("[bot] getMe gagal — token salah?")
        return
    bot_info.update(me["result"])
    print(f"[bot] jalan sebagai @{bot_info.get('username')}")
    cfg = load_config()
    if cfg.get("admin_chat_id"):
        admin_chat_id = cfg["admin_chat_id"]
    bot_ready.set()

    offset = 0
    while True:
        try:
            r = requests.get(f"https://api.telegram.org/bot{bot_token()}/getUpdates",
                             params={"timeout": 30, "offset": offset,
                                     "allowed_updates": json.dumps(["message", "callback_query"])},
                             timeout=40)
            data = r.json()
            for u in data.get("result", []):
                offset = max(offset, u["update_id"] + 1)
                _handle_update(u)
        except Exception as e:
            print("[bot] poll err:", repr(e))
            import time as _t
            _t.sleep(3)

def _handle_update(u):
    global admin_chat_id
    if "callback_query" in u:
        cq = u["callback_query"]
        data = cq.get("data", "")
        cq_id = cq["id"]
        chat_id = cq["message"]["chat"]["id"]
        if chat_id == admin_chat_id or not admin_chat_id:
            # admin chatter — biarkan userbot yang handle
            pass
        if data.startswith("working:"):
            code = data.split(":", 1)[1]
            # hanya pemilik order yang boleh lapor
            o = get_order(code)
            if not o or (o.get("buyer_chat_id") and str(chat_id) != str(o["buyer_chat_id"])):
                tg_api("answerCallbackQuery", callback_query_id=cq_id,
                       text="Tombol ini bukan buat order lu.")
                return
            EXPECT_PHOTO[chat_id] = code
            c = db()
            c.execute("UPDATE shop_orders SET working=1, updated_at=? WHERE code=?",
                      (datetime.utcnow().isoformat(), code))
            c.commit(); c.close()
            tg_api("answerCallbackQuery", callback_query_id=cq_id,
                   text="Sip! Kirim screenshot layar \"Who's watching?\" sebagai bukti ya.")
            tg_api("sendMessage", chat_id=chat_id,
                   text="📸 Terakhir step: kirim screenshot layar \"Who's watching?\" (pemilihan profil Netflix) sebagai bukti akun berfungsi. Garansi aktif setelah screenshot diterima.")
        elif data.startswith("notworking:"):
            code = data.split(":", 1)[1]
            o = get_order(code)
            if not o or (o.get("buyer_chat_id") and str(chat_id) != str(o["buyer_chat_id"])):
                tg_api("answerCallbackQuery", callback_query_id=cq_id,
                       text="Tombol ini bukan buat order lu.")
                return
            c = db()
            c.execute("UPDATE shop_orders SET working=0, updated_at=? WHERE code=?",
                      (datetime.utcnow().isoformat(), code))
            c.commit(); c.close()
            tg_api("answerCallbackQuery", callback_query_id=cq_id,
                   text="Klaim diterima. Admin akan cek & ganti akun.")
            tg_api("sendMessage", chat_id=chat_id,
                   text="⚠️ Klaim not working diterima.\nKirim screenshot kendalanya (error login / billing / limit screen).\nAkun diganti baru oleh admin @titipkopi selama masa garansi.")
            EXPECT_PHOTO[chat_id] = code
            bot_notify_admin(f"⚠️ KLAIM NOT WORKING {code}\nDari: {chat_id}\nCek order di web / netflix_orders.db.")
        elif data.startswith("approve:"):
            code = data.split(":", 1)[1]
            o = get_order(code)
            tg_api("answerCallbackQuery", callback_query_id=cq_id, text=f"⏳ Proses {code}...")
            if o and o["status"] not in ("delivered", "rejected"):
                threading.Thread(target=approve_order, args=(code,), daemon=True).start()
            else:
                tg_api("sendMessage", chat_id=chat_id, text=f"Order {code} status: {o['status'] if o else '?'}")
        elif data.startswith("reject:"):
            code = data.split(":", 1)[1]
            set_status(code, "rejected")
            tg_api("answerCallbackQuery", callback_query_id=cq_id, text=f"❌ {code} ditolak")
            tg_api("sendMessage", chat_id=chat_id, text=f"❌ {code} ditolak.")
        return

    msg = u.get("message") or {}
    chat = msg.get("chat", {})
    chat_id = chat.get("id")
    text = msg.get("text", "") or ""
    if text.startswith("/start"):
        payload = text.split(maxsplit=1)[1].strip() if len(text.split()) > 1 else ""
        if payload.upper().startswith("ASD-"):
            code = payload.upper()
            o = get_order(code)
            if o:
                c = db()
                c.execute("UPDATE shop_orders SET buyer_chat_id=?, updated_at=? WHERE code=?",
                          (str(chat_id), datetime.utcnow().isoformat(), code))
                c.commit(); c.close()
                if o["status"] == "delivered" and o["account"]:
                    send_delivery_bot(chat_id, o["account"], code)
                else:
                    tg_api("sendMessage", chat_id=chat_id,
                           text=f"Pesanan {code} diterima ✅\nTunggu konfirmasi penjual ya — akun dikirim ke chat ini otomatis.")
            else:
                tg_api("sendMessage", chat_id=chat_id, text="Kode pesanan ga ketemu.")
        else:
            tg_api("sendMessage", chat_id=chat_id,
                   text="Halo! Buka link pesanan dari web buat terima akun otomatis.")
        return

    if "photo" in msg:
        code = EXPECT_PHOTO.pop(chat_id, None)
        file_id = msg["photo"][-1]["file_id"]
        try:
            fi = tg_api("getFile", file_id=file_id)
            path = fi["result"]["file_path"]
            content = requests.get(f"https://api.telegram.org/file/bot{bot_token()}/{path}", timeout=60).content
            os.makedirs(STATIC, exist_ok=True)
            local = os.path.join(STATIC, f"buyer_{code or chat_id}.jpg")
            open(local, "wb").write(content)
            bot_notify_admin(f"📸 Screenshot dari buyer (order {code or '-'})\nchat_id {chat_id}", photo_path=local)
            tg_api("sendMessage", chat_id=chat_id,
                   text="✅ Screenshot diterima. Garansi tercatat. Makasih!")
        except Exception as e:
            print("[bot] photo err", repr(e))

# ---------- telegram admin loop ----------
client = None
admin_ready = threading.Event()
tg_loop = None
tg_queue = None
tg_sent = threading.Event()

def notify_admin(text, photo=None):
    """kirim notifikasi ke Saved Messages admin (akun telethon BABA)"""
    global tg_loop, tg_queue
    if client is None or not admin_ready.is_set() or tg_loop is None:
        return False
    try:
        tg_loop.call_soon_threadsafe(tg_queue.put_nowait, (text, photo))
        return True
    except Exception as e:
        print("[tg] notify gagal:", repr(e))
        return False

def deliver_to_buyer(username, account):
    """deprecated — delivery sekarang jalan di dalam loop client server"""
    return False

async def _deliver(username, account):
    order = {"email": account["email"], "plan": account["plan"] or "-",
             "country": account["country"] or "-", "logins": account["logins"],
             "warranty_until": account["warranty_until"]}
    await client.send_message(username, N.fmt_delivery_text(order))

async def _approve_job(code):
    """generate + kirim akun pake client server yang sama (hindari session lock)"""
    o = get_order(code)
    try:
        await client.send_message("me", f"⏳ Generate akun untuk {code} ({o['telegram']})...")
    except Exception as e:
        print("[tg] ack err", repr(e))
    try:
        bot_ss = await client.get_entity("SSNetflixBot")
        bot_genai = await client.get_entity("Netflix_GenAI")
        import netflix_sources as NS
        acct = await NS.generate_dual(client, bot_ss, bot_genai, N.PHOTO_BACKUP)
    except Exception as e:
        import traceback
        traceback.print_exc()
        set_status(code, "paid")
        try:
            await client.send_message("me", f"❌ Generate gagal {code}: {e}")
        except Exception:
            pass
        return

    now = datetime.utcnow()
    warranty = now + timedelta(days=N.GARANSI_HARI)
    c = sqlite3.connect(N.DB)
    c.execute("INSERT INTO orders(user,email,country,plan,logins,generated_at,warranty_until,status) VALUES(?,?,?,?,?,?,?,?)",
              (o["telegram"], acct["email"], acct["country"], acct["plan"],
               json.dumps(acct["logins"]), now.isoformat(), warranty.isoformat(), "active"))
    c.commit(); c.close()

    account = {"email": acct["email"], "country": acct["country"], "plan": acct["plan"],
               "logins": acct["logins"], "warranty_until": warranty.isoformat()}
    set_status(code, "delivered", {"account": json.dumps(account)})

    try:
        chat_id = o.get("buyer_chat_id")
        sent = False
        if chat_id and bot_token():
            sent = send_delivery_bot(chat_id, account, code)
        if not sent:
            # fallback: kirim via BOT ke @username (bukan userbot) supaya ada tombol
            try:
                tg_ent = await client.get_entity(o["telegram"].lstrip("@"))
                tid = tg_ent.id
                c2 = db()
                c2.execute("UPDATE shop_orders SET buyer_chat_id=? WHERE code=?", (str(tid), code))
                c2.commit(); c2.close()
                if bot_token():
                    sent = send_delivery_bot(tid, account, code)
            except Exception as e2:
                print("[deliver] bot-fallback gagal:", repr(e2))
        if not sent:
            await _deliver(o["telegram"], account)
        await client.send_message("me",
            f"✅ Akun terkirim ke @{o['telegram']} (via {'bot' if sent else 'userbot'})\nEmail: {acct['email']}\nPlan: {acct['plan']} | {acct['country']}")
    except Exception as e:
        links = "\n".join(f"- {k}: {v}" for k, v in account["logins"].items())
        await client.send_message("me",
            f"⚠️ Akun siap tapi gagal kirim ke @{o['telegram']}: {e}\nEmail: {acct['email']}\n{links}")

def approve_order(code):
    o = get_order(code)
    if not o:
        notify_admin(f"Order {code} ga ketemu.")
        return
    if o["status"] in ("delivered", "rejected"):
        notify_admin(f"Order {code} udah {o['status']}, skip.")
        return
    asyncio.run_coroutine_threadsafe(_approve_job(code), tg_loop)

TK_API_ID = 37532856
TK_API_HASH = "8d3af02849f6a62da45559efb9f2c8e6"
TK_SESSION = r"C:\Users\acong\Downloads\asupan-digital\shop\titipkopi_session.session"

ADMIN_OK_RE = re.compile(r"^\s*OK\s+(ASD-[A-Z0-9]{6})\s*$", re.I)
ADMIN_NO_RE = re.compile(r"^\s*(TOLAK|NO)\s+(ASD-[A-Z0-9]{6})\s*$", re.I)

def start_telegram():
    global client, tg_loop, tg_queue
    from telethon import TelegramClient, events

    tg_loop = asyncio.new_event_loop()
    tg_queue = asyncio.Queue()
    # cloud: pakai StringSession dari env (ga butuh file .session)
    ss = ENV.get("TITIPKOPI_STRING_SESSION")
    if ss:
        from telethon.sessions import StringSession
        client = TelegramClient(StringSession(ss), TK_API_ID, TK_API_HASH, loop=tg_loop)
    else:
        client = TelegramClient(TK_SESSION, TK_API_ID, TK_API_HASH, loop=tg_loop)

    async def run():
        global ADMIN_TARGET
        await client.connect()
        me = await client.get_me()
        print(f"[tg] admin loop sebagai {me.first_name} (@{me.username})")
        # admin target = Saved Messages akun titipkopi itu sendiri
        ADMIN_TARGET = me.id
        print(f"[tg] admin target = Saved Messages ({me.id})")

        last_id = 0
        try:
            async for m in client.iter_messages("me", limit=1):
                last_id = m.id
        except Exception as e:
            print("[tg] init last_id err", repr(e))

        async def admin_poller():
            nonlocal last_id
            while True:
                await asyncio.sleep(5)
                try:
                    msgs = await client.get_messages("me", limit=20, min_id=last_id)
                    for m in sorted(msgs, key=lambda x: x.id):
                        if m.id > last_id:
                            last_id = m.id
                        txt = m.text or ""
                        om = ADMIN_OK_RE.match(txt)
                        if om:
                            code = om.group(1).upper()
                            threading.Thread(target=approve_order, args=(code,), daemon=True).start()
                            continue
                        nm = ADMIN_NO_RE.match(txt)
                        if nm:
                            code = nm.group(1).upper()
                            set_status(code, "rejected")
                except Exception as e:
                    print("[tg] poller err:", repr(e))

        async def sender():
            while True:
                text, photo = await tg_queue.get()
                try:
                    if photo:
                        await client.send_file("me", photo, caption=text)
                    else:
                        await client.send_message("me", text)
                except Exception as e:
                    print("[tg] sender err:", repr(e))

        asyncio.create_task(sender())
        asyncio.create_task(admin_poller())
        admin_ready.set()
        await client.run_until_disconnected()

    def thread():
        asyncio.set_event_loop(tg_loop)
        tg_loop.run_until_complete(run())

    t = threading.Thread(target=thread, daemon=True)
    t.start()
    admin_ready.wait(timeout=30)
    print("[tg] siap")

# ---------- routes ----------
@app.get("/")
def index():
    return send_file(os.path.join(ROOT, "index.html"))

@app.get("/static/<path:p>")
def static(p):
    return send_from_directory(STATIC, p)

@app.get("/api/config")
def api_config():
    cfg = load_config()
    p = ensure_qris(cfg)
    v = int(os.path.getmtime(p))
    return jsonify({"seller": cfg["seller_telegram"],
                    "qris": f"/static/qris.png?v={v}",
                    "qris_note": cfg.get("qris_note", ""),
                    "qris_configured": bool(cfg.get("qris_payload"))})

@app.post("/api/orders")
def api_create_order():
    body = request.get_json(force=True, silent=True) or {}
    name = (body.get("name") or "").strip()
    tg = (body.get("telegram") or "").strip().lstrip("@")
    items = body.get("items") or []
    total = body.get("total") or 0
    if not name or not tg:
        return jsonify({"error": "nama & telegram wajib"}), 400
    code = "ASD-" + "".join(str(uuid.uuid4()).upper().replace("-", "")[:6])
    c = db()
    c.execute("INSERT INTO shop_orders(code,name,telegram,items,total,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
              (code, name, tg, json.dumps(items), total, "pending_proof",
               datetime.utcnow().isoformat(), datetime.utcnow().isoformat()))
    c.commit(); c.close()

    cfg = load_config()
    lines = "\n".join(f"- {i.get('name')} ({i.get('plan')}): Rp{i.get('price', 0):,}".replace(",", ".") for i in items)
    admin_order_card(
        f"🔔 PESANAN BARU {code}\n"
        f"Nama: {name}\nTelegram: @{tg}\nTotal: Rp{total:,}\n\n{lines}\n\n"
        f"Menunggu bukti transfer...\n",
        code)

    link = None
    if bot_token():
        if not bot_info.get("username"):
            me = tg_api("getMe")
            if me and me.get("ok"):
                bot_info.update(me["result"])
        if bot_info.get("username"):
            link = f"https://t.me/{bot_info['username']}?start={code}"
    qp = os.path.join(STATIC, "qris.png")
    qv = int(os.path.getmtime(qp)) if os.path.exists(qp) else 0
    return jsonify({"code": code, "qris": f"/static/qris.png?v={qv}", "note": cfg.get("qris_note", ""), "bot_link": link})

@app.post("/api/orders/<code>/proof")
def api_upload_proof(code):
    o = get_order(code)
    if not o:
        return jsonify({"error": "order ga ketemu"}), 404
    f = request.files.get("proof")
    if not f:
        return jsonify({"error": "file kosong"}), 400
    ext = os.path.splitext(f.filename or "proof.jpg")[1] or ".jpg"
    path = os.path.join(STATIC, f"proof_{code}{ext}")
    f.save(path)
    set_status(code, "proof_sent", {"proof_path": path})

    admin_order_card(
        f"💸 BUKTI TRANSFER {code}\n"
        f"Nama: {o['name']}\nTelegram: @{o['telegram']}\nTotal: Rp{o['total']:,}\n\n"
        f"Tekan tombol di bawah buat kirim akun.",
        code, photo_path=path)
    return jsonify({"ok": True, "status": "proof_sent"})

@app.post("/api/dev/card/<code>")
def api_dev_card(code):
    o = get_order(code)
    if not o:
        return jsonify({"error": "not found"}), 404
    lines = "\n".join(f"- {i.get('name')} ({i.get('plan')}): Rp{i.get('price', 0):,}".replace(",", ".") for i in o["items"])
    ok = admin_order_card(
        f"💸 BUKTI TRANSFER {code}\nNama: {o['name']}\nTelegram: @{o['telegram']}\n"
        f"Total: Rp{o['total']:,}\n\n{lines}\n\nTekan DANA MASUK buat kirim akun.",
        code, photo_path=o.get("proof_path"))
    return jsonify({"ok": bool(ok)})

@app.post("/api/dev/say")
def api_dev_say():
    body = request.get_json(force=True, silent=True)
    txt = body.get("text", "")
    to = body.get("to", "me")
    async def send():
        await client.send_message(to, txt)
    fut = asyncio.run_coroutine_threadsafe(send(), tg_loop)
    fut.result(timeout=30)
    return jsonify({"ok": True})

@app.get("/api/dev/messages")
def api_dev_messages():
    async def read_me():
        out = []
        async for m in client.iter_messages("me", limit=8):
            out.append({"id": m.id, "out": m.out, "text": (m.text or "")[:300],
                        "date": m.date.isoformat()})
        return out
    fut = asyncio.run_coroutine_threadsafe(read_me(), tg_loop)
    return jsonify(fut.result(timeout=30))

@app.post("/api/dev/approve/<code>")
def api_dev_approve(code):
    threading.Thread(target=approve_order, args=(code,), daemon=True).start()
    return jsonify({"ok": True, "queued": code})

@app.get("/api/orders/<code>")
def api_order_status(code):
    o = get_order(code)
    if not o:
        return jsonify({"error": "not found"}), 404
    out = {"code": o["code"], "status": o["status"], "name": o["name"],
           "total": o["total"], "items": o["items"]}
    if o["status"] == "delivered" and o["account"]:
        out["account"] = o["account"]
    return jsonify(out)

# ---------- main ----------
if __name__ == "__main__":
    load_config()
    ensure_qris(load_config())
    start_telegram()
    threading.Thread(target=bot_poller, daemon=True).start()
    print("[web] http://127.0.0.1:8799")
    app.run(host="0.0.0.0", port=8799, debug=False, use_reloader=False)
