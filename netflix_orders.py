# netflix_orders.py — order + garansi 28 hari (versi permanen di shop/)
# fmt_delivery = teks akun untuk buyer (tanpa link mentah, link lewat inline button)
import asyncio
import json
import os
import re
import sqlite3
import sys
from datetime import datetime, timedelta

BASE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(BASE, "netflix_orders.db")
PHOTO_BACKUP = os.path.join(BASE, "verify.jpg")

api_id = 29548812
api_hash = "d2549af30272655cf1ed55caf67c06e4"
SESSION = r"C:\Users\acong\AppData\Roaming\PLN Studio\userbot_session.session"
GARANSI_HARI = 28

FIELDS = {
    "email": r"📧 Email:\*\* `([^`]+)`",
    "phone": r"📞 Phone:\*\* `([^`]+)`",
    "country": r"🌍 Country:\*\* `([^`]+)`",
    "plan": r"📦 Plan:\*\* `([^`]+)`",
    "quality": r"📺 Quality:\*\* `([^`]+)`",
    "streams": r"👥 Max Streams:\*\* `([^`]+)`",
    "profiles": r"👤 Profiles \(\d+\):\*\* `([^`]+)`",
    "status": r"🛡️ Status:\*\* `([^`]+)`",
    "member_since": r"🗓️ Member Since:\*\* `([^`\n]+)`",
    "payment": r"💳 Payment:\*\* `([^`]+)`",
}

def db():
    c = sqlite3.connect(DB)
    c.execute('''CREATE TABLE IF NOT EXISTS orders(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user TEXT, email TEXT, country TEXT, plan TEXT,
        logins TEXT, generated_at TEXT,
        warranty_until TEXT, replaced_by_order INTEGER DEFAULT NULL,
        status TEXT DEFAULT 'active')''')
    c.execute('''CREATE TABLE IF NOT EXISTS claims(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user TEXT, order_id INTEGER, screenshot TEXT,
        claimed_at TEXT, approved INTEGER)''')
    return c

def fmt_delivery(order):
    return f'''🎬 AKUN NETFLIX — {order['plan']} | {order['country']}

📧 Email: {order['email']}

⏳ Garansi {GARANSI_HARI} hari (sampai {order['warranty_until'][:10]}).

Pilih tombol login di bawah — tanpa password:
• 💻 PC untuk laptop/komputer
• 📱 Mobile untuk HP
• 📺 TV untuk Smart TV

─────────────────
LAPORAN GARANSI (WAJIB):
Setelah login, tekan tombol di bawah:
• ✅ WORKING — kalau akun bisa login dan aman nonton.
  Setelah tekan WORKING, WAJIB kirim screenshot halaman
  "Who's watching?" (pemilihan profil Netflix) sebagai bukti
  akun berfungsi. Tanpa screenshot, garansi tidak aktif.
• ❌ NOT WORKING — kalau akun tidak bisa login, kena billing,
  atau limit screen. Sertakan screenshot kendalanya, akun
  diganti baru oleh admin @titipkopi selama masa garansi.'''

def fmt_delivery_text(order):
    return fmt_delivery(order) + f'''

💻 PC: {order['logins'].get('💻 PC Login','-')}
📱 Mobile: {order['logins'].get('📱 Mobile Login','-')}
📺 TV: {order['logins'].get('📺 TV Login','-')}'''

# ---------- generator lama (single source) tetap ada buat kompatibilitas ----------
def ad_url(m):
    for row in (m.buttons or []):
        for b in row:
            if b.url and "telebotcreator.com/ads" in b.url:
                return b.url
    return None

def btn(m, *texts):
    for row in (m.buttons or []):
        for b in row:
            if b.text in texts:
                return b
    return None

def btn_prefix(m, prefix):
    for row in (m.buttons or []):
        for b in row:
            if (b.text or "").startswith(prefix):
                return b
    return None

def hit_ad(url):
    import requests
    UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36"}
    try:
        requests.get(url, allow_redirects=True, timeout=30, headers=UA)
        print("[ad] ok")
    except Exception as e:
        print("[ad] err", str(e)[:80])

def parse_acct(txt, m):
    a = {k: (re.search(p, txt).group(1) if re.search(p, txt) else None) for k, p in FIELDS.items()}
    a["logins"] = {}
    for row in (m.buttons or []):
        for b in row:
            if b.url and "netflix.com" in b.url:
                a["logins"][b.text] = b.url
    return a

async def wait_bot(client, bot, secs=7):
    await asyncio.sleep(secs)
    msgs = await client.get_messages(bot, limit=10)
    for m in msgs:
        if not m.out:
            return m
    return msgs[0]

async def generate(client, bot, photo_path):
    m = (await client.get_messages(bot, limit=1))[0]
    for _ in range(6):
        if "Must Join" not in (m.text or ""):
            break
        j = btn(m, "Joined Successfully ✅")
        if not j:
            await client.send_message(bot, "/start")
            m = await wait_bot(client, bot, 6)
            j = btn(m, "Joined Successfully ✅")
        if j:
            await j.click()
            m = await wait_bot(client, bot, 6)
    for _ in range(5):
        txt = m.text or ""
        if "Please upload your photo" in txt:
            await client.send_file(bot, photo_path, caption="")
            m = await wait_bot(client, bot, 8)
        elif "verify this account" in txt and btn(m, "Working ✅"):
            await btn(m, "Working ✅").click()
            m = await wait_bot(client, bot, 6)
        elif ad_url(m):
            hit_ad(ad_url(m))
            await asyncio.sleep(3)
            await client.send_message(bot, "/start")
            m = await wait_bot(client, bot, 6)
        elif btn_prefix(m, "Okay"):
            await btn_prefix(m, "Okay").click()
            m = await wait_bot(client, bot, 6)
        else:
            break
    for _ in range(3):
        if btn(m, "🎬 Generate Now"):
            break
        await client.send_message(bot, "/home")
        m = await wait_bot(client, bot, 5)
    g = btn(m, "🎬 Generate Now")
    if not g:
        raise RuntimeError("dashboard ga kebuka: " + (m.text or "")[:80])
    await g.click()
    for step in range(50):
        m = await wait_bot(client, bot, 7)
        if m is None:
            continue
        recent = await client.get_messages(bot, limit=6)
        for rm in recent:
            if not rm.out and "Generated Successfully" in (rm.text or ""):
                return parse_acct(rm.text, rm)
        txt = m.text or ""
        if "Select a Country" in txt:
            c = btn_prefix(m, "Brazil")
            if c:
                await c.click()
            continue
        if ad_url(m):
            hit_ad(ad_url(m))
            await asyncio.sleep(3)
            continue
        ok = btn_prefix(m, "Okay")
        if ok:
            await ok.click()
            continue
        if btn(m, "🎬 Generate Now"):
            await btn(m, "🎬 Generate Now").click()
            continue
        if "verify this account" in txt and btn(m, "Working ✅"):
            await btn(m, "Working ✅").click()
            continue
        if "Please upload your photo" in txt:
            await client.send_file(bot, photo_path, caption="")
            continue
    raise RuntimeError("generate timeout")

async def do_generate_for(user, photo_path=None, is_claim=False, replaced_id=None):
    from telethon import TelegramClient
    photo_path = photo_path or PHOTO_BACKUP
    client = TelegramClient(SESSION, api_id, api_hash)
    await client.connect()
    bot = await client.get_entity("SSNetflixBot")
    acct = await generate(client, bot, photo_path)
    await client.disconnect()
    now = datetime.utcnow()
    warranty = now + timedelta(days=GARANSI_HARI)
    c = db()
    cur = c.execute(
        "INSERT INTO orders(user,email,country,plan,logins,generated_at,warranty_until,replaced_by_order,status) VALUES(?,?,?,?,?,?,?,?,?)",
        (user, acct["email"], acct["country"], acct["plan"],
         json.dumps(acct["logins"]), now.isoformat(), warranty.isoformat(),
         replaced_id, "replacement" if is_claim else "active"))
    oid = cur.lastrowid
    if replaced_id:
        c.execute("UPDATE orders SET status='replaced' WHERE id=?", (replaced_id,))
    c.commit(); c.close()
    print(f"[+] order #{oid} {user} {acct['email']}")
    return oid
