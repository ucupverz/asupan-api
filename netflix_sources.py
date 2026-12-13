# netflix_sources.py — dual source generator (permanen di shop/)
import asyncio
import re

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36"}

FIELDS = {
    "email": r"Email\s*:?\*?\*?\s*`([^`]+)`",
    "phone": r"Phone\s*:?\*?\*?\s*`([^`]+)`",
    "country": r"Country\s*:?\*?\*?\s*`([^`]+)`",
    "plan": r"Plan\s*:?\*?\*?\s*`([^`]+)`",
    "quality": r"Quality\s*:?\*?\*?\s*`([^`]+)`",
    "streams": r"Max Streams\s*:?\*?\*?\s*`([^`]+)`",
    "status": r"Status\s*:?\*?\*?\s*`([^`]+)`",
    "member_since": r"Member Since\s*:?\*?\*?\s*`([^`]+)`",
    "payment": r"Payment\s*:?\*?\*?\s*`([^`]+)`",
}

def parse_acct(txt, m):
    a = {}
    for k, p in FIELDS.items():
        mm = re.search(p, txt)
        a[k] = mm.group(1).strip() if mm else None
    a["logins"] = {}
    for row in (m.buttons or []):
        for b in row:
            if b.url and "netflix.com" in b.url:
                a["logins"][b.text.strip()] = b.url
    return a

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

def ad_url(m):
    for row in (m.buttons or []):
        for b in row:
            if b.url and "telebotcreator.com/ads" in b.url:
                return b.url
    return None

def hit_ad(url):
    import requests
    try:
        requests.get(url, allow_redirects=True, timeout=30, headers=UA)
        print("[ad] ok")
    except Exception as e:
        print("[ad] err", str(e)[:80])

async def wait_bot(client, bot, secs=7):
    await asyncio.sleep(secs)
    msgs = await client.get_messages(bot, limit=10)
    for m in msgs:
        if not m.out:
            return m
    return msgs[0]

async def find_generated(client, bot, window=6):
    recent = await client.get_messages(bot, limit=window)
    for rm in recent:
        if not rm.out and "Generated Successfully" in (rm.text or ""):
            return parse_acct(rm.text, rm)
    return None

async def gen_ss(client, bot, photo):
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
            await client.send_file(bot, photo, caption="")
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
        raise RuntimeError("SS dashboard ga kebuka: " + (m.text or "")[:80])
    await g.click()
    for step in range(50):
        m = await wait_bot(client, bot, 7)
        if m is None:
            continue
        got = await find_generated(client, bot)
        if got:
            return got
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
            await client.send_file(bot, photo, caption="")
            continue
    raise RuntimeError("SS generate timeout")

async def gen_genai(client, bot, photo):
    m = (await client.get_messages(bot, limit=1))[0]
    if not btn(m, "Generate Now"):
        await client.send_message(bot, "/start")
        m = await wait_bot(client, bot, 6)
    g = btn(m, "Generate Now")
    if not g:
        raise RuntimeError("GenAI dashboard ga kebuka: " + (m.text or "")[:80])
    await g.click()
    for step in range(40):
        m = await wait_bot(client, bot, 7)
        if m is None:
            continue
        got = await find_generated(client, bot)
        if got:
            return got
        txt = m.text or ""
        if "Select" in txt and "ountry" in txt:
            c = btn_prefix(m, "Brazil")
            if c:
                await c.click()
            continue
        if "verify this account" in txt and btn(m, "Working"):
            await btn(m, "Working").click()
            continue
        if "upload your photo" in txt.lower():
            await client.send_file(bot, photo, caption="")
            continue
        g = btn(m, "Generate Now")
        if g:
            await g.click()
            continue
    raise RuntimeError("GenAI generate timeout")

async def generate_dual(client, bot_ss, bot_genai, photo):
    try:
        print("[source] SSNetflixBot...")
        return await gen_ss(client, bot_ss, photo)
    except Exception as e:
        print(f"[source] SS gagal: {str(e)[:100]} -> fallback GenAI")
        return await gen_genai(client, bot_genai, photo)
