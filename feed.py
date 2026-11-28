#!/usr/bin/env python3
# feed.py — farmer FEED on TON (@FEEDonTONbot) untuk Termux.
#
# File di folder yang sama:
#   sessions.txt  : 1 session string Telegram per baris
#   tele_api.txt  : baris 1 = api_id, baris 2 = api_hash
#   wallet.txt    : 1 privkey TON per baris (pasangan sessions.txt per nomor akun)
#                   -> BELUM DIPAKAI. Konek wallet di-skip dulu (manual juga error).
#
# Cara jalan: python3 feed.py
#   1) pilih akun: 1 akun / semua / from X to end
#   2) pilih mode: daily / spin / task / semua
#
# API (dari bundle resmi tonfeed.fun):
#   POST /api/auth {initData, ref} -> session
#   GET  /api/feed-tab -> state
#   POST /api/feed-tab?action=sync|spin|claim|redeem|group
#   Header: Authorization: Bearer <session>, x-telegram-init-data: <initData> (POST)
import asyncio, json, os, sys, time, urllib.request, urllib.error, uuid
from urllib.parse import unquote

BASE = os.path.dirname(os.path.abspath(__file__)) + os.sep
API = "https://app.tonfeed.fun"
BOT = "FEEDonTONbot"
START_PARAM = "r_I0030rTg-7Nh"                 # referral dari link Rime
REF = START_PARAM[2:] if START_PARAM.startswith("r_") else START_PARAM
UA = "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 Chrome/120 Mobile Safari/537.36"

# ---------- file helpers ----------
def read_lines(name):
    try:
        with open(BASE + name) as f:
            return [l.strip() for l in f.read().splitlines() if l.strip()]
    except FileNotFoundError:
        return []

def read_api():
    lines = read_lines("tele_api.txt")
    if len(lines) < 2:
        print("tele_api.txt tidak ada / kurang baris (api_id, api_hash)")
        sys.exit(1)
    return int(lines[0].split("=")[-1].strip()), lines[1].split("=")[-1].strip()

# ---------- http ----------
def http(method, path, session=None, init_data=None, body=None, raw=False):
    url = API + path
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("User-Agent", UA)
    req.add_header("Origin", API)
    req.add_header("Referer", API + "/")
    if session:
        req.add_header("Authorization", "Bearer " + session)
    if method != "GET":
        req.add_header("Content-Type", "application/json")
        req.add_header("x-telegram-init-data", init_data or "")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            text = r.read().decode() or "{}"
            if raw:
                return text
            return json.loads(text)
    except urllib.error.HTTPError as e:
        try:
            text = e.read().decode() or "{}"
            if raw:
                return text
            out = json.loads(text)
            out["_http"] = e.code
            return out
        except Exception:
            return {"ok": False, "message": f"HTTP {e.code}", "_http": e.code}
    except Exception as e:
        return {"ok": False, "message": str(e)}

def nonce():
    return uuid.uuid4().hex[:40]

def granted_str(r):
    g = (r or {}).get("granted") or {}
    parts = []
    if g.get("spins"): parts.append(f"+{g['spins']} spin")
    if g.get("pieces"): parts.append(f"+{g['pieces']} piece")
    if g.get("points"): parts.append(f"+{g['points']} pts")
    if (r or {}).get("replay"): parts.append("(replay)")
    return ", ".join(parts) if parts else (r or {}).get("message") or "ok"

def bal_str(state):
    b = (state or {}).get("balance") or {}
    return f"spins {b.get('spins', '?')} | pieces {b.get('pieces', '?')} | pts {b.get('points', '?')}"

# ---------- telegram: start bot + ambil initData ----------
async def ensure_started(app):
    # generate card wajib start bot dulu -> kalau chat masih kosong, kirim /start
    try:
        hist = [m async for m in app.get_chat_history(BOT, limit=1)]
        if not hist:
            await app.send_message(BOT, "/start")
            await asyncio.sleep(2)
    except Exception:
        try:
            await app.send_message(BOT, "/start")
            await asyncio.sleep(2)
        except Exception:
            pass

async def get_init_data(app):
    from pyrogram.raw.functions.messages import RequestWebView
    peer = await app.resolve_peer(BOT)
    # 1) coba RequestAppWebView (bawa start_param -> referral ikut di initData)
    try:
        from pyrogram.raw.functions.messages import RequestAppWebView
        from pyrogram.raw.types import InputBotAppShortName, InputUser
        bot_app = InputBotAppShortName(
            bot_id=InputUser(user_id=peer.user_id, access_hash=peer.access_hash),
            short_name="",
        )
        wv = await app.invoke(RequestAppWebView(
            peer=peer, app=bot_app, platform="android", start_param=START_PARAM))
        return unquote(wv.url.split("#tgWebAppData=")[1].split("&")[0])
    except Exception:
        pass
    # 2) fallback RequestWebView biasa (ref dikirim manual di body /api/auth)
    wv = await app.invoke(RequestWebView(
        peer=peer, bot=peer, platform="android", from_bot_menu=True,
        url="https://app.tonfeed.fun/"))
    return unquote(wv.url.split("#tgWebAppData=")[1].split("&")[0])

# ---------- mode: daily ----------
def do_daily(ctx, state):
    n = ctx["n"]; out = []
    claims = [
        ("checkin",   {"kind": "checkin"}),
        ("box(hantu)",{"kind": "box"}),
        ("free-spin", {"kind": "free_spin"}),
        ("piece",     {"kind": "piece"}),
        ("score",     {"kind": "score"}),
    ]
    for label, body in claims:
        r = http("POST", "/api/feed-tab?action=claim", ctx["session"], ctx["init_data"], body)
        out.append(f"{label}: {granted_str(r)}")
        time.sleep(1)
    print(f"[{n}] daily -> " + " | ".join(out))

# ---------- mode: spin ----------
def do_spin(ctx, state):
    n = ctx["n"]
    spins = ((state or {}).get("balance") or {}).get("spins") or 0
    if not spins:
        print(f"[{n}] spin -> tidak ada spin")
        return
    before = ((state or {}).get("balance") or {}).get("points") or 0
    total = 0
    for _ in range(60):
        if spins <= 0:
            break
        cnt = min(spins, 10)
        r = http("POST", "/api/feed-tab?action=spin", ctx["session"], ctx["init_data"],
                 {"count": cnt, "nonce": nonce()})
        b = r.get("balance") or {}
        if "spins" not in b:
            print(f"[{n}] spin berhenti: {r.get('message') or r}")
            break
        total += cnt
        spins = b.get("spins") or 0
        after = b.get("points") or before
        time.sleep(1)
    print(f"[{n}] spin -> {total}x, pts {before} -> {after}, sisa spins {spins}")

# ---------- mode: task ----------
async def do_task(ctx, state, app):
    n = ctx["n"]; done = []
    s = state or {}
    # missions (visits + daily)
    missions = s.get("missions") or {}
    for m in (missions.get("visits") or []) + (missions.get("daily") or []):
        if m.get("claimed"):
            continue
        r = http("POST", "/api/feed-tab?action=claim", ctx["session"], ctx["init_data"],
                 {"kind": "mission", "item": m.get("id")})
        done.append(f"mission {m.get('id')}: {granted_str(r)}")
        time.sleep(1)
    # history (one-time, by level)
    for h in s.get("history") or []:
        if not h.get("enabled") or not (h.get("due") or 0):
            continue
        r = http("POST", "/api/feed-tab?action=claim", ctx["session"], ctx["init_data"],
                 {"kind": "history", "item": h.get("item")})
        done.append(f"history {h.get('item')}: {granted_str(r)}")
        time.sleep(1)
    # task: citizen card
    r = http("POST", "/api/feed-tab?action=claim", ctx["session"], ctx["init_data"],
             {"kind": "task", "item": "card"})
    done.append(f"task card: {granted_str(r)}")
    # task: join channel / group (join dulu via Telegram, lalu claim; server verifikasi member)
    links = s.get("links") or {}
    for item, key in (("channel", "channel"), ("group", "group")):
        url = links.get(key) or ""
        uname = url.rstrip("/").split("/")[-1] if "t.me/" in url else ""
        if uname:
            try:
                await app.join_chat(uname)
            except Exception:
                pass  # sudah member / error lain -> tetap coba claim
            time.sleep(2)
        r = http("POST", "/api/feed-tab?action=claim", ctx["session"], ctx["init_data"],
                 {"kind": "task", "item": item})
        done.append(f"task {item}: {granted_str(r)}")
        time.sleep(1)
    # task wallet: SKIP (konek wallet belum dipakai)
    # weekly + early citizen (coba claim, gagal tidak apa-apa)
    for kind in ("weekly", "early_citizen"):
        r = http("POST", "/api/feed-tab?action=claim", ctx["session"], ctx["init_data"],
                 {"kind": kind})
        done.append(f"{kind}: {granted_str(r)}")
        time.sleep(1)
    # redeem kode sendiri (codes.personal)
    codes = (s.get("codes") or {}).get("personal") or []
    for c in codes:
        code = c.get("code") if isinstance(c, dict) else c
        if not code or (isinstance(c, dict) and c.get("redeemed")):
            continue
        r = http("POST", "/api/feed-tab?action=redeem", ctx["session"], ctx["init_data"],
                 {"code": code})
        done.append(f"redeem {code}: {granted_str(r)}")
        time.sleep(1)
    print(f"[{n}] task -> " + " | ".join(done) if done else f"[{n}] task -> tidak ada yang bisa di-claim")

# ---------- per akun ----------
async def run_account(n, session_str, api_id, api_hash, mode):
    from pyrogram import Client
    app = Client(f"feed_{n}", api_id=api_id, api_hash=api_hash, session_string=session_str)
    async with app:
        me = await app.get_me()
        uname = f"@{me.username}" if me.username else f"id{me.id}"
        print(f"=== Akun {n} {uname} ===")
        await ensure_started(app)
        init_data = await get_init_data(app)
        auth = {}
        for attempt in range(3):
            auth = http("POST", "/api/auth", None, init_data, {"initData": init_data, "ref": REF})
            if auth.get("session"):
                break
            print(f"[{n}] auth coba {attempt + 1} gagal: {auth.get('state') or ''} {auth.get('message') or ''} (http {auth.get('_http') or '-'})")
            if attempt < 2:
                await asyncio.sleep(5 * (attempt + 1))
        session = auth.get("session")
        if not session:
            print(f"[{n}] auth gagal total: {json.dumps(auth)[:300]}")
            return
        # citizen card: kalau belum terbit, issue dulu (POST /api/citizen?action=issue, respons stream).
        # Server bisa balas BOT_CHAT_MISSING -> bot minta izin kirim pesan (requestWriteAccess).
        # Di script: kirim /start card ke bot (bikin chat + izin), lalu issue ulang.
        card = auth.get("card") or {}
        if not card.get("code"):
            txt = http("POST", "/api/citizen?action=issue", session, init_data, {}, raw=True)
            if "BOT_CHAT_MISSING" in str(txt):
                print(f"[{n}] bot minta izin -> kirim /start card")
                try:
                    await app.send_message(BOT, "/start card")
                except Exception:
                    pass
                await asyncio.sleep(3)
                http("POST", "/api/citizen?action=issue", session, init_data, {}, raw=True)
            auth = http("POST", "/api/auth", None, init_data, {"initData": init_data, "ref": REF})
            session = auth.get("session") or session
            card = auth.get("card") or {}
            print(f"[{n}] card diterbitkan: {card.get('code') or '?' }")
        ctx = {"n": n, "session": session, "init_data": init_data}
        state = http("POST", "/api/feed-tab?action=sync", session, init_data, {})
        if state.get("status") == "SCHEMA_PENDING" or not state.get("balance"):
            state = http("GET", "/api/feed-tab", session)
        print(f"[{n}] {bal_str(state)}")
        if mode in ("daily", "semua"):
            do_daily(ctx, state)
            state = http("GET", "/api/feed-tab", session)
        if mode in ("task", "semua"):
            await do_task(ctx, state, app)
            state = http("GET", "/api/feed-tab", session)
        if mode in ("spin", "semua"):
            do_spin(ctx, state)
            state = http("GET", "/api/feed-tab", session)
        print(f"[{n}] selesai | {bal_str(state)}")

# ---------- menu ----------
def ask(prompt, options):
    while True:
        print(prompt)
        for i, o in enumerate(options, 1):
            print(f"  {i}. {o}")
        v = input("> ").strip()
        if v.isdigit() and 1 <= int(v) <= len(options):
            return int(v)

async def main():
    sessions = read_lines("sessions.txt")
    if not sessions:
        print("sessions.txt kosong / tidak ada")
        return
    api_id, api_hash = read_api()
    total = len(sessions)
    print(f"FEED on TON farmer | {total} akun di sessions.txt")
    pick = ask("Pilih akun:", ["1 akun", "Semua", "From X to end"])
    if pick == 1:
        while True:
            v = input(f"Nomor akun (1-{total})? ").strip()
            if v.isdigit() and 1 <= int(v) <= total:
                idxs = [int(v) - 1]; break
    elif pick == 2:
        idxs = list(range(total))
    else:
        while True:
            v = input(f"Mulai dari akun ke- (1-{total})? ").strip()
            if v.isdigit() and 1 <= int(v) <= total:
                idxs = list(range(int(v) - 1, total)); break
    mpick = ask("Pilih mode:", ["Daily (check-in, hantu/box, free spin, piece, score)",
                                "Spin", "Task (mission, history, join, kode)", "Semua"])
    mode = {1: "daily", 2: "spin", 3: "task", 4: "semua"}[mpick]
    for i in idxs:
        try:
            await run_account(i + 1, sessions[i], api_id, api_hash, mode)
        except Exception as e:
            print(f"[{i + 1}] error: {e}")
        if i != idxs[-1]:
            await asyncio.sleep(3)
    print("Beresss.")

if __name__ == "__main__":
    asyncio.run(main())
