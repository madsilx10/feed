#!/usr/bin/env python3
# feed.py — farmer FEED on TON (@FEEDonTONbot) untuk Termux.
#
# File di folder yang sama:
#   sessions.txt  : 1 session string Telegram per baris
#   tele_api.txt  : baris 1 = api_id, baris 2 = api_hash
#   wallet.txt    : 1 privkey TON per baris (pasangan sessions.txt per nomor akun)
#                   Format: mnemonic 24 kata ATAU hex seed 32 byte.
#                   Dipakai buat konek wallet (wajib biar referral keitung).
#                   Baris kosong diabaikan (boleh dikasih jarak antar phrase).
#                   Akun yang tidak mau dikonek wallet: tulis "-" sebagai barisnya.
#
# Cara jalan: python3 feed.py
#   1) pilih akun: 1 akun / semua / from X to end
#   2) pilih mode: daily / spin / task / semua / timed / dump (print semua task + simpan JSON)
#
# API (dari bundle resmi tonfeed.fun):
#   POST /api/auth {initData, ref} -> session
#   GET  /api/feed-tab -> state
#   POST /api/feed-tab?action=sync|spin|claim|redeem|group
#   claim kinds: checkin, box (hantu harian), free_spin, piece, score, mission, history,
#                task, weekly, early_citizen, ghost (event hantu: {item: page, event: id, slot: index})
#   Header: Authorization: Bearer <session>, x-telegram-init-data: <initData> (POST)
import asyncio, base64, datetime, hashlib, json, os, re, struct, sys, time, urllib.request, urllib.error, uuid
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

def read_lines_keep_blank(name):
    # untuk wallet.txt: baris kosong = akun itu skip konek wallet (index harus tetap sejajar)
    try:
        with open(BASE + name) as f:
            return [l.strip() or None for l in f.read().splitlines()]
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
        with urllib.request.urlopen(req, timeout=30) as r:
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

def find_balance(state):
    if not isinstance(state, dict):
        return {}
    cands = [state.get("balance")]
    for k in ("state", "feed", "data"):
        sub = state.get(k)
        if isinstance(sub, dict):
            cands.append(sub.get("balance"))
    for c in cands:
        if isinstance(c, dict) and c:
            return c
    return {}

def find_ghosts(state):
    if not isinstance(state, dict):
        return {}
    cands = [state.get("ghosts")]
    for k in ("state", "feed", "data"):
        sub = state.get(k)
        if isinstance(sub, dict):
            cands.append(sub.get("ghosts"))
    for c in cands:
        if isinstance(c, dict) and c.get("id"):
            return c
    return {}

def bal_str(state):
    b = find_balance(state)
    return f"spins {b.get('spins', '?')} | pieces {b.get('pieces', '?')} | pts {b.get('points', '?')}"

# ---------- TON wallet v4R2 + ton_proof (pure python, terverifikasi vs @ton/ton) ----------
_b = 256
_q = 2**255 - 19
_l = 2**252 + 27742317777372353535851937790883648493
def _H(m): return hashlib.sha512(m).digest()
_d = -121665 * pow(121666, _q - 2, _q) % _q
_I = pow(2, (_q - 1) // 4, _q)
def _xrecover(y):
    xx = (y * y - 1) * pow(_d * y * y + 1, _q - 2, _q)
    x = pow(xx, (_q + 3) // 8, _q)
    if (x * x - xx) % _q != 0: x = (x * _I) % _q
    if x % 2 != 0: x = _q - x
    return x
_By = 4 * pow(5, _q - 2, _q) % _q
_B = [_xrecover(_By) % _q, _By % _q]
def _edwards(P, Q):
    x1, y1 = P; x2, y2 = Q
    x3 = (x1 * y2 + x2 * y1) * pow(1 + _d * x1 * x2 * y1 * y2, _q - 2, _q)
    y3 = (y1 * y2 + x1 * x2) * pow(1 - _d * x1 * x2 * y1 * y2, _q - 2, _q)
    return [x3 % _q, y3 % _q]
def _scalarmult(P, e):
    if e == 0: return [0, 1]
    Q = _scalarmult(P, e // 2); Q = _edwards(Q, Q)
    if e & 1: Q = _edwards(Q, P)
    return Q
def _encodepoint(P):
    bits = [(P[1] >> i) & 1 for i in range(_b - 1)] + [P[0] & 1]
    return bytes(sum(bits[i * 8 + j] << j for j in range(8)) for i in range(_b // 8))
def _bit(h, i): return (h[i // 8] >> (i % 8)) & 1
def _secret_expand(sk):
    h = _H(sk)
    a = 2**(_b - 2) + sum(2**i * _bit(h, i) for i in range(3, _b - 2))
    return h, a
def ed25519_publickey(seed32):
    _, a = _secret_expand(seed32)
    return _encodepoint(_scalarmult(_B, a))
def ed25519_sign(msg, seed32):
    h, a = _secret_expand(seed32)
    pk = _encodepoint(_scalarmult(_B, a))
    r = int.from_bytes(_H(h[_b // 8:_b // 4] + msg), 'little')
    R = _scalarmult(_B, r)
    S = (r + int.from_bytes(_H(_encodepoint(R) + pk + msg), 'little') * a) % _l
    return _encodepoint(R) + S.to_bytes(_b // 8, 'little')

class Cell:
    def __init__(self, data, bit_len, refs=None):
        self.data = data; self.bit_len = bit_len; self.refs = refs or []
    def depth(self):
        return 0 if not self.refs else 1 + max(r.depth() for r in self.refs)
    def hash(self):
        d1 = len(self.refs)
        d2 = (self.bit_len // 8) * 2 + (1 if self.bit_len % 8 else 0)
        out = bytes([d1, d2]) + self.data[:(self.bit_len + 7) // 8]
        for r in self.refs: out += r.depth().to_bytes(2, 'big')
        for r in self.refs: out += r.hash()
        return hashlib.sha256(out).digest()

class Builder:
    def __init__(self): self.bits = []
    def store_uint(self, v, n):
        for i in range(n - 1, -1, -1): self.bits.append((v >> i) & 1)
        return self
    def store_bit(self, b):
        self.bits.append(1 if b else 0); return self
    def store_bytes(self, bs):
        for byte in bs:
            for i in range(7, -1, -1): self.bits.append((byte >> i) & 1)
        return self
    def end_cell(self, refs=None):
        bits = list(self.bits); bit_len = len(bits)
        if bit_len % 8:
            bits.append(1)
            while len(bits) % 8: bits.append(0)
        data = bytes(sum(bits[i + j] << (7 - j) for j in range(8)) for i in range(0, len(bits), 8))
        return Cell(data, bit_len, refs or [])

def boc_parse(boc):
    assert boc[:4] == bytes.fromhex('b5ee9c72'), 'bad boc magic'
    pos = 4
    flags = boc[pos]; pos += 1
    has_idx = flags & 0x80; size_bytes = flags & 0x07
    off_bytes = boc[pos]; pos += 1
    def read_int(n):
        nonlocal pos
        v = int.from_bytes(boc[pos:pos + n], 'big'); pos += n; return v
    cells_n = read_int(size_bytes); roots_n = read_int(size_bytes)
    read_int(size_bytes); read_int(off_bytes)
    roots = [read_int(size_bytes) for _ in range(roots_n)]
    if has_idx: pos += cells_n * off_bytes
    raw = []
    for _ in range(cells_n):
        d1 = boc[pos]; d2 = boc[pos + 1]; pos += 2
        refs_n = d1 & 0x07
        data_len = (d2 // 2) + (d2 % 2)
        data = boc[pos:pos + data_len]; pos += data_len
        if d2 % 2:
            last = data[-1]; pad = 0
            while not (last >> pad) & 1: pad += 1
            bit_len = (data_len - 1) * 8 + (7 - pad)
        else:
            bit_len = data_len * 8
        refs = [read_int(size_bytes) for _ in range(refs_n)]
        raw.append((data, bit_len, refs))
    cells = [None] * cells_n
    def build(i):
        if cells[i] is None:
            data, bit_len, refs = raw[i]
            cells[i] = Cell(data, bit_len, [build(r) for r in refs])
        return cells[i]
    return [build(r) for r in roots]

def boc_serialize(root):
    flat = []
    def visit(c):
        idx = len(flat); flat.append(None)
        ref_idx = [visit(r) for r in c.refs]
        flat[idx] = (c, ref_idx)
        return idx
    visit(root)
    size_bytes = 1
    body = b''
    for c, ref_idx in flat:
        d1 = len(c.refs)
        d2 = (c.bit_len // 8) * 2 + (1 if c.bit_len % 8 else 0)
        body += bytes([d1, d2]) + c.data[:(c.bit_len + 7) // 8]
        for ri in ref_idx: body += ri.to_bytes(size_bytes, 'big')
    off_bytes = max(1, (len(body).bit_length() + 7) // 8)
    out = bytes.fromhex('b5ee9c72') + bytes([size_bytes, off_bytes])
    out += len(flat).to_bytes(size_bytes, 'big') + (1).to_bytes(size_bytes, 'big')
    out += (0).to_bytes(size_bytes, 'big') + len(body).to_bytes(off_bytes, 'big')
    out += (0).to_bytes(size_bytes, 'big') + body
    return out

V4_CODE_BOC = ("te6ccgECFAEAAtQAART/APSkE/S88sgLAQIBIAIDAgFIBAUE+PKDCNcYINMf0x/THwL4I7vyZO1E0NMf0x/T//QE0VFDuvKhUVG68qIF+QFUEGT5EPKj+AAkpMjLH1JAyx9SMMv/UhD0AMntVPgPAdMHIcAAn2xRkyDXSpbTB9QC+wDoMOAhwAHjACHAAuMAAcADkTDjDQOkyMsfEssfy/8QERITAubQAdDTAyFxsJJfBOAi10nBIJJfBOAC0x8hghBwbHVnvSKCEGRzdHK9sJJfBeAD+kAwIPpEAcjKB8v/ydDtRNCBAUDXIfQEMFyBAQj0Cm+hMbOSXwfgBdM/yCWCEHBsdWe6kjgw4w0DghBkc3RyupJfBuMNBgcCASAICQB4AfoA9AQw+CdvIjBQCqEhvvLgUIIQcGx1Z4MesXCAGFAEywUmzxZY+gIZ9ADLaRfLH1Jgyz8gyYBA+wAGAIpQBIEBCPRZMO1E0IEBQNcgyAHPFvQAye1UAXKwjiOCEGRzdHKDHrFwgBhQBcsFUAPPFiP6AhPLassfyz/JgED7AJJfA+ICASAKCwBZvSQrb2omhAgKBrkPoCGEcNQICEekk30pkQzmkD6f+YN4EoAbeBAUiYcVnzGEAgFYDA0AEbjJftRNDXCx+AA9sp37UTQgQFA1yH0BDACyMoHy//J0AGBAQj0Cm+hMYAIBIA4PABmtznaiaEAga5Drhf/AABmvHfaiaEAQa5DrhY/AAG7SB/oA1NQi+QAFyMoHFcv/ydB3dIAYyMsFywIizxZQBfoCFMtrEszMyXP7AMhAFIEBCPRR8qcCAHCBAQjXGPoA0z/IVCBHgQEI9FHyp4IQbm90ZXB0gBjIywXLAlAGzxZQBPoCFMtqEssfyz/Jc/sAAgBsgQEI1xj6ANM/MFIkgQEI9Fnyp4IQZHN0cnB0gBjIywXLAlAFzxZQA/oCE8tqyx8Syz/Jc/sAAAr0AMntVA==")

def v4_state_init(pubkey, workchain=0, wallet_id=None):
    code = boc_parse(base64.b64decode(V4_CODE_BOC))[0]
    if wallet_id is None: wallet_id = 698983191 + workchain
    data = (Builder().store_uint(0, 32).store_uint(wallet_id, 32)
            .store_bytes(pubkey).store_bit(0).end_cell())
    return Builder().store_bit(0).store_bit(0).store_bit(1).store_bit(1).store_bit(0).end_cell([code, data])

def seed_from_privkey(s):
    s = s.strip()
    if ' ' in s:
        return hashlib.pbkdf2_hmac('sha512', s.encode(), b'TON default seed', 100000, 64)[:32]
    try:
        b = bytes.fromhex(s)
        if len(b) == 32: return b
        if len(b) == 64: return b[:32]
    except ValueError:
        pass
    b = base64.b64decode(s)
    if len(b) == 32: return b
    if len(b) == 64: return b[:32]
    raise ValueError('format privkey tidak dikenal')

def ton_proof(seed, domain, payload, timestamp):
    pubkey = ed25519_publickey(seed)
    si = v4_state_init(pubkey)
    addr_hash = si.hash()
    msg = (b'ton-proof-item-v2/' + struct.pack('>i', 0) + addr_hash
           + struct.pack('<I', len(domain.encode())) + domain.encode()
           + struct.pack('<Q', timestamp) + payload.encode())
    digest = hashlib.sha256(b'\xff\xff' + b'ton-connect' + hashlib.sha256(msg).digest()).digest()
    sig = ed25519_sign(digest, seed)
    account = {
        'address': '0:' + addr_hash.hex(),
        'chain': '-239',
        'walletStateInit': base64.b64encode(boc_serialize(si)).decode(),
        'publicKey': pubkey.hex(),
    }
    proof = {
        'timestamp': timestamp,
        'domain': {'lengthBytes': len(domain.encode()), 'value': domain},
        'signature': base64.b64encode(sig).decode(),
        'payload': payload,
    }
    return account, proof

def friendly_addr(raw, bounceable=False):
    # raw "0:<hex>" -> format friendly UQ.../EQ... (yang ditampilkan Tonkeeper)
    def crc16(data):
        crc = 0
        for b in data:
            crc ^= b << 8
            for _ in range(8):
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
        return crc
    wc, h = raw.split(':')
    tag = 0x11 if bounceable else 0x51
    payload = bytes([tag, int(wc) & 0xFF]) + bytes.fromhex(h)
    payload += crc16(payload).to_bytes(2, 'big')
    return base64.urlsafe_b64encode(payload).decode()

def connect_wallet(ctx, privkey):
    n = ctx["n"]
    ch = http("POST", "/api/wallet?action=challenge", ctx["session"], ctx["init_data"], {})
    payload = ch.get("payload") or (ch.get("challenge") or {}).get("payload")
    if not payload:
        print(f"[{n}] wallet: challenge gagal {json.dumps(ch)[:200]}")
        return False
    try:
        seed = seed_from_privkey(privkey)
        account, proof = ton_proof(seed, "app.tonfeed.fun", payload, int(time.time()))
    except Exception as e:
        print(f"[{n}] wallet: privkey error {e}")
        return False
    r = http("POST", "/api/wallet?action=connect", ctx["session"], ctx["init_data"],
             {"account": account, "proof": proof, "appName": "TON wallet"})
    if r.get("walletAddress") or r.get("ok"):
        wa = r.get("walletAddress") or account['address']
        try:
            wa = f"{wa} ({friendly_addr(wa)})"
        except Exception:
            pass
        print(f"[{n}] wallet terkonek: {wa}")
        return True
    print(f"[{n}] wallet gagal: {r.get('state') or ''} {r.get('message') or json.dumps(r)[:200]}")
    return False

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
def do_timed(ctx, state):
    # klaim yang tergantung jam: free_spin (tiap 4 jam), piece (tiap 1 jam, kedaluwarsa),
    # group_pieces (kalau ada kepingan grup). Dicek dari state dulu biar ga nembak pas
    # belum ready / ga claim dobel pas mode semua (daily lalu task).
    out = []
    s = state or {}
    fs = s.get("freeSpin") or {}
    if not s.get("freeSpin") or fs.get("ready"):
        r = http("POST", "/api/feed-tab?action=claim", ctx["session"], ctx["init_data"], {"kind": "free_spin"})
        out.append(f"free-spin: {granted_str(r)}"); time.sleep(1)
    pc = s.get("piece") or {}
    if not pc.get("claimed"):
        r = http("POST", "/api/feed-tab?action=claim", ctx["session"], ctx["init_data"], {"kind": "piece"})
        out.append(f"piece: {granted_str(r)}"); time.sleep(1)
    gp = s.get("groupPieces") or {}
    if (gp.get("pieces") or 0) > 0 and not gp.get("claimed"):
        r = http("POST", "/api/feed-tab?action=claim", ctx["session"], ctx["init_data"], {"kind": "group_pieces"})
        out.append(f"group-pieces: {granted_str(r)}"); time.sleep(1)
    return out

def do_daily(ctx, state):
    n = ctx["n"]; out = []
    claims = [
        ("checkin",   {"kind": "checkin"}),
        ("box(hantu)",{"kind": "box"}),
        ("score",     {"kind": "score"}),
    ]
    for label, body in claims:
        r = http("POST", "/api/feed-tab?action=claim", ctx["session"], ctx["init_data"], body)
        out.append(f"{label}: {granted_str(r)}")
        time.sleep(1)
    out += do_timed(ctx, state)
    print(f"[{n}] daily -> " + " | ".join(out))

# ---------- ghost event (hantu di semua menu, total dari state.ghosts) ----------
def do_ghosts(ctx, state):
    n = ctx["n"]
    g = find_ghosts(state)
    if not g:
        return
    # cek event masih buka
    closes = g.get("closesAt")
    end = None
    if isinstance(closes, (int, float)):
        end = closes / 1000 if closes > 10**12 else closes
    elif isinstance(closes, str):
        try:
            from datetime import datetime
            end = datetime.fromisoformat(closes.replace("Z", "+00:00")).timestamp()
        except Exception:
            end = None
    if end and end <= time.time():
        print(f"[{n}] ghosts: event sudah tutup")
        return
    eid = g.get("id")
    caught = set(g.get("caught") or [])
    total = g.get("count") or 0
    got = 0; spins_got = 0
    slots = g.get("slots")
    if isinstance(slots, list) and slots:
        targets = [s for s in slots if s.get("index") not in caught]
        for s in targets:
            r = http("POST", "/api/feed-tab?action=claim", ctx["session"], ctx["init_data"],
                     {"kind": "ghost", "item": s.get("page"), "event": eid, "slot": s.get("index")})
            gr = (r or {}).get("granted") or {}
            if gr.get("spins") or r.get("box") is not None:
                got += 1
                spins_got += gr.get("spins") or 0
            time.sleep(1)
        print(f"[{n}] ghosts: {len(caught) + got}/{total or len(slots)} caught (+{spins_got} spin)")
    else:
        pages = [p for p in (g.get("pages") or []) if p not in caught]
        for p in pages:
            r = http("POST", "/api/feed-tab?action=claim", ctx["session"], ctx["init_data"],
                     {"kind": "ghost", "item": p, "event": eid})
            gr = (r or {}).get("granted") or {}
            if gr.get("spins") or r.get("box") is not None:
                got += 1
                spins_got += gr.get("spins") or 0
            time.sleep(1)
        if pages:
            print(f"[{n}] ghosts: {len(caught) + got}/{total or len(pages)} caught (+{spins_got} spin)")

# ---------- mode: spin ----------
def do_spin(ctx, state):
    n = ctx["n"]
    bal = find_balance(state)
    spins = bal.get("spins") or 0
    before = bal.get("points") or 0
    after = before
    total = 0
    for _ in range(60):
        if spins <= 0 and total > 0:
            break
        cnt = min(spins, 10) if spins > 0 else 1   # spins tidak diketahui -> probe 1x
        r = http("POST", "/api/feed-tab?action=spin", ctx["session"], ctx["init_data"],
                 {"count": cnt, "nonce": nonce()})
        b = r.get("balance") or {}
        if "spins" not in b:
            if total == 0:
                print(f"[{n}] spin -> {r.get('message') or 'tidak ada spin'}")
            else:
                print(f"[{n}] spin berhenti: {r.get('message') or r}")
            break
        total += cnt
        spins = b.get("spins") or 0
        after = b.get("points") or before
        time.sleep(1)
    if total:
        print(f"[{n}] spin -> {total}x, pts {before} -> {after}, sisa spins {spins}")

# ---------- partner task: Boinkers (mingguan, +50 spin) ----------
BK_API = "https://boink.boinkers.co"
def bk_http(method, path, token=None, body=None):
    # Boinkers kirim token mentah di header Authorization, TANPA prefix "Bearer"
    # (bundle: setAuthorizationHeader -> {Authorization: authService.token})
    req = urllib.request.Request(BK_API + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json", "User-Agent": UA,
                 **({"Authorization": token} if token else {})})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            return {"_err": e.code, **json.loads(e.read().decode() or "{}")}
        except Exception:
            return {"_err": e.code}
    except Exception as e:
        return {"_err": str(e)[:120]}

def bk_find_orders(obj, out=None):
    # cari kandidat "order" mesin slot dari state Boinkers (struktur belum pasti)
    if out is None:
        out = []
    if isinstance(obj, dict):
        v = obj.get("order")
        if isinstance(v, int) and v not in out:
            out.append(v)
        for x in obj.values():
            bk_find_orders(x, out)
    elif isinstance(obj, list):
        for x in obj:
            bk_find_orders(x, out)
    return out

async def do_boinkers(ctx, state, app):
    # state.missions.boinkers {spins, claimed, nextAt, url}: buka Boinkers + spin sekali,
    # balik ke FEED lalu claim {kind:mission, item:partner:boinkers} (server cek ke Boinkers).
    n = ctx["n"]
    s = state or {}
    bk = (s.get("missions") or {}).get("boinkers") or {}
    if not bk:
        return None
    nxt = bk.get("nextAt") or ""
    if bk.get("claimed") and nxt:
        try:
            if datetime.datetime.fromisoformat(nxt.replace("Z", "+00:00")) > datetime.datetime.now(datetime.timezone.utc):
                return f"boinkers: udah (weekly, lagi {nxt[:10]})"
        except Exception:
            pass
    def try_claim():
        return http("POST", "/api/feed-tab?action=claim", ctx["session"], ctx["init_data"],
                    {"kind": "mission", "item": "partner:boinkers"})
    r = try_claim()
    if (r or {}).get("granted"):
        return f"boinkers: {granted_str(r)}"
    url = bk.get("url") or ""
    if not url:
        return "boinkers: url kosong"
    try:
        from pyrogram.raw.functions.messages import RequestWebView, RequestAppWebView
        from pyrogram.raw.types import InputBotAppShortName, InputUser
        m = re.search(r"t\.me/([A-Za-z0-9_]+)(?:/([A-Za-z0-9_]+))?", url)
        bot = m.group(1) if m else ""
        short = (m.group(2) or "") if m else ""
        q = re.search(r"[?&]startapp=([^&]+)", url)
        startapp = unquote(q.group(1)) if q else ""
        if not bot:
            return "boinkers: url tidak kebaca"
        peer = await app.resolve_peer(bot)
        try:
            await app.send_message(bot, "/start" + (f" {startapp}" if startapp else ""))
        except Exception:
            pass
        await asyncio.sleep(3)
        wv = None
        try:
            bot_app = InputBotAppShortName(
                bot_id=InputUser(user_id=peer.user_id, access_hash=peer.access_hash),
                short_name=short)
            wv = await app.invoke(RequestAppWebView(peer=peer, app=bot_app, platform="android",
                                                    start_param=startapp or None))
        except Exception:
            wv = await app.invoke(RequestWebView(peer=peer, bot=peer, platform="android",
                                                 from_bot_menu=True, url=url))
        bk_init = unquote(wv.url.split("#tgWebAppData=")[1].split("&")[0]) if "#tgWebAppData=" in wv.url else ""
        if not bk_init:
            return "boinkers: initData Boinkers kosong"
    except Exception as e:
        return f"boinkers: gagal buka ({str(e)[:60]})"
    # login Boinkers pakai initData -> token, lalu spin mesin slot (petSpin)
    login = bk_http("POST", "/public/users/loginByTelegram", body={"initDataString": bk_init})
    token = (login or {}).get("token")
    if not token:
        return f"boinkers: login gagal ({json.dumps(login)[:100]})"
    print(f"[{n}] boinkers: login OK, spin 5x...")
    me = bk_http("GET", "/api/users/me", token)
    orders = bk_find_orders(me)[:3] or [1]
    ge = ((me or {}).get("gamesEnergy") or {}).get("slotMachine") or {}
    # liveOp pet (yg dipakai client buat spin) ada di config publik, bukan di /me:
    # config-v3.json -> liveOps.find(dynamicLiveOp.eventPresentationType == "pet" && !isSideEvent)
    live_id = ""
    live_src = ""
    for path, tok in (("/public/data/config-v3.json", None), ("/api/data/userConfig", token)):
        cfg = bk_http("GET", path, tok)
        for lo in (cfg or {}).get("liveOps") or []:
            dl = (lo or {}).get("dynamicLiveOp") or {}
            if dl.get("eventPresentationType") == "pet" and not dl.get("isSideEvent"):
                live_id = lo.get("_id") or ""
                live_src = path.split("/")[-1]
                break
        if live_id:
            break
    print(f"[{n}] boinkers: energy={ge.get('energy')} orders={orders} liveOp={live_id[:12]} ({live_src})")
    last_err = ""
    def try_spin(order):
        nonlocal spun, last_err
        sr = bk_http("POST", f"/api/play/petSpin/{order}", token, {"liveOpId": live_id})
        if sr and not sr.get("_err") and not sr.get("error"):
            spun += 1
            return True
        last_err = json.dumps(sr)[:200]
        return False
    spun = 0
    for order in orders:
        while spun < 5:
            if not try_spin(order):
                break
            time.sleep(2)
        if spun >= 5:
            break
    if not spun:
        # mungkin harus selesaikan FTUE dulu
        bk_http("POST", "/api/users/completeFTUE", token, {})
        for order in orders:
            while spun < 5:
                if not try_spin(order):
                    break
                time.sleep(2)
            if spun >= 5:
                break
    if not spun and last_err:
        print(f"[{n}] boinkers: spin error {last_err}")
    print(f"[{n}] boinkers: spin {spun}x (order {orders}), claim FEED...")
    await asyncio.sleep(3)
    r = try_claim()
    if (r or {}).get("granted"):
        return f"boinkers: {granted_str(r)}"
    msg = (r or {}).get("message") or (r or {}).get("error") or "belum ke-claim"
    return f"boinkers: {msg} (spin {spun}x)"

# ---------- mode: task ----------
async def do_task(ctx, state, app):
    n = ctx["n"]; done = []
    s = state or {}
    # klaim tergantung jam dulu (free_spin/piece/group_pieces) biar mode task juga nangkep
    done += do_timed(ctx, state)
    # missions (visits + daily)
    missions = s.get("missions") or {}
    for m in (missions.get("visits") or []) + (missions.get("daily") or []):
        if m.get("claimed"):
            continue
        r = http("POST", "/api/feed-tab?action=claim", ctx["session"], ctx["init_data"],
                 {"kind": "mission", "item": m.get("id")})
        done.append(f"mission {m.get('id')}: {granted_str(r)}")
        time.sleep(1)
    # partner task Boinkers (mingguan +50 spin, paling atas menu Misi)
    bk = await do_boinkers(ctx, state, app)
    if bk:
        done.append(bk)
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
                await asyncio.wait_for(app.join_chat(uname), timeout=20)
            except Exception:
                pass  # sudah member / timeout / error lain -> tetap coba claim
            time.sleep(2)
        r = http("POST", "/api/feed-tab?action=claim", ctx["session"], ctx["init_data"],
                 {"kind": "task", "item": item})
        done.append(f"task {item}: {granted_str(r)}")
        time.sleep(1)
    # task: konek wallet (server verifikasi wallet sudah terkonek)
    r = http("POST", "/api/feed-tab?action=claim", ctx["session"], ctx["init_data"],
             {"kind": "task", "item": "wallet"})
    done.append(f"task wallet: {granted_str(r)}")
    time.sleep(1)
    # weekly + early citizen (coba claim, gagal tidak apa-apa)
    for kind in ("weekly", "early_citizen"):
        r = http("POST", "/api/feed-tab?action=claim", ctx["session"], ctx["init_data"],
                 {"kind": kind})
        done.append(f"{kind}: {granted_str(r)}")
        time.sleep(1)
    # kode: kode sendiri (3 slot: dasar, konek wallet, join channel/group) + kode akun lain dari codes.txt
    print(f"[{n}] task: mission/history/join beres, lanjut kode...")
    # Tiap kode +1 spin, limit perDay (10) per hari. Hari "personal": kode sendiri cuma buat share
    # kecuali server bilang ownRedeemable.
    codes = s.get("codes") or {}
    per_day = codes.get("perDay") or 10
    collected = codes.get("collected") or 0
    personal = codes.get("personal")
    own_redeemable = codes.get("ownRedeemable")
    own_codes = [o.get("code") for o in (codes.get("own") or []) if o.get("code")]
    for o in codes.get("own") or []:
        if not o.get("unlocked") or o.get("claimed") or not o.get("code"):
            continue
        if personal and not own_redeemable:
            done.append(f"kode sendiri {o['code']}: hari personal (share saja)")
            continue
        if collected >= per_day:
            break
        r = http("POST", "/api/feed-tab?action=redeem", ctx["session"], ctx["init_data"],
                 {"code": o["code"]})
        done.append(f"kode sendiri {o['code']}: {granted_str(r)}")
        collected += 1
        time.sleep(1)
    # kode dari akun lain (pool codes.txt)
    if collected < per_day:
        pool = [c for c in read_lines("codes.txt") if c not in own_codes]
        fails = 0
        for code in pool:
            if collected >= per_day or fails >= 5:
                break
            r = http("POST", "/api/feed-tab?action=redeem", ctx["session"], ctx["init_data"],
                     {"code": code})
            if r.get("granted") or r.get("ok"):
                done.append(f"kode {code}: {granted_str(r)}")
                collected += 1
                fails = 0
            else:
                fails += 1
            time.sleep(1)
    print(f"[{n}] task -> " + " | ".join(done) if done else f"[{n}] task -> tidak ada yang bisa di-claim")

# ---------- mode: dump (cek task partner, mis. BonkBot 50 spin) ----------
def do_dump(ctx, state):
    n = ctx["n"]; s = state or {}
    path = BASE + f"dump-tasks-{n}.json"
    try:
        with open(path, "w") as f:
            json.dump(s, f, indent=2, ensure_ascii=False)
        print(f"[{n}] dump: state full disimpan ke dump-tasks-{n}.json")
    except Exception as e:
        print(f"[{n}] dump: gagal simpan JSON ({e})")
    print(f"[{n}] dump keys: {','.join(sorted(s.keys()))[:300]}")
    # cari semua field yg nyebut bonk/partner/special (task partner dari server)
    hits = []
    def walk(obj, p):
        if isinstance(obj, dict):
            for k, v in obj.items():
                walk(v, f"{p}.{k}" if p else str(k))
        elif isinstance(obj, list):
            for i, v in enumerate(obj):
                walk(v, f"{p}[{i}]")
        elif isinstance(obj, str) and any(w in obj.lower() for w in ("bonk", "partner", "special")):
            hits.append(f"{p} = {obj[:160]}")
    walk(s, "")
    # kunci yg namanya sendiri mengandung kata itu (mis. state.partner_tasks)
    def walk_keys(obj, p):
        if isinstance(obj, dict):
            for k, v in obj.items():
                np = f"{p}.{k}" if p else str(k)
                if any(w in str(k).lower() for w in ("bonk", "partner", "special")):
                    hits.append(f"{np} (key) = {json.dumps(v)[:300]}")
                walk_keys(v, np)
        elif isinstance(obj, list):
            for i, v in enumerate(obj):
                walk_keys(v, f"{p}[{i}]")
    walk_keys(s, "")
    if hits:
        for h in hits[:30]:
            print(f"[{n}] dump hit: {h}")
    else:
        print(f"[{n}] dump hit: tidak ada field bonk/partner/special di state")
    # ringkasan task yg dikenal script
    missions = s.get("missions") or {}
    if missions.get("boinkers"):
        print(f"[{n}] dump boinkers: {json.dumps(missions['boinkers'])[:300]}")
    for grp in ("visits", "daily"):
        for m in missions.get(grp) or []:
            print(f"[{n}] dump mission {grp} id={m.get('id')} claimed={m.get('claimed')}")
    for h in s.get("history") or []:
        print(f"[{n}] dump history item={h.get('item')} enabled={h.get('enabled')} due={h.get('due')}")
    links = s.get("links") or {}
    if links:
        print(f"[{n}] dump links: {json.dumps(links)[:300]}")
    codes = s.get("codes") or {}
    if codes:
        print(f"[{n}] dump codes perDay={codes.get('perDay')} collected={codes.get('collected')} personal={codes.get('personal')} ownRedeemable={codes.get('ownRedeemable')}")
    gh = find_ghosts(s)
    if gh:
        print(f"[{n}] dump ghosts: event={gh.get('id')} slots={len(gh.get('slots') or [])} caught={len(gh.get('caught') or [])}")
    print(f"[{n}] dump selesai | {bal_str(s)}")

# ---------- per akun ----------
async def run_account(n, session_str, api_id, api_hash, mode, privkey=None):
    from pyrogram import Client
    app = Client(f"feed_{n}", api_id=api_id, api_hash=api_hash, session_string=session_str,
                 in_memory=True, no_updates=True)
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
                txt = http("POST", "/api/citizen?action=issue", session, init_data, {}, raw=True)
            # respons issue itu stream JSON per baris -> cari code di dalamnya
            for line in str(txt).splitlines():
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                c = obj.get("card") or {}
                if c.get("code"):
                    card = c
            auth = http("POST", "/api/auth", None, init_data, {"initData": init_data, "ref": REF})
            session = auth.get("session") or session
            if not card.get("code"):
                card = auth.get("card") or {}
            print(f"[{n}] card diterbitkan: {card.get('code') or '?'}")
        ctx = {"n": n, "session": session, "init_data": init_data}
        # konek wallet (wajib biar referral keitung) kalau ada privkey di wallet.txt
        if privkey:
            connect_wallet(ctx, privkey)
        state = http("POST", "/api/feed-tab?action=sync", session, init_data, {})
        if state.get("status") == "SCHEMA_PENDING" or not find_balance(state):
            state = http("GET", "/api/feed-tab", session)
        if not find_balance(state):
            print(f"[{n}] debug state keys: {','.join(sorted(state.keys()))[:200]}")
            print(f"[{n}] debug state raw: {json.dumps(state)[:300]}")
        # simpan kode sendiri ke pool codes.txt (buat di-redeem akun lain)
        try:
            own = [o.get("code") for o in ((state.get("codes") or {}).get("own") or [])
                   if o.get("code") and o.get("unlocked")]
            if own:
                pool = set(read_lines("codes.txt"))
                new = [c for c in own if c not in pool]
                if new:
                    with open(BASE + "codes.txt", "a") as f:
                        f.write("\n".join(new) + "\n")
        except Exception:
            pass
        print(f"[{n}] {bal_str(state)}")
        if mode == "timed":
            out = do_timed(ctx, state)
            print(f"[{n}] timed -> " + (" | ".join(out) if out else "tidak ada yang ready"))
            state = http("GET", "/api/feed-tab", session)
        if mode == "dump":
            do_dump(ctx, state)
        if mode == "boinkers":
            print(f"[{n}] " + (await do_boinkers(ctx, state, app) or "boinkers: tidak ada"))
            state = http("GET", "/api/feed-tab", session)
        if mode in ("daily", "semua"):
            do_daily(ctx, state)
            do_ghosts(ctx, state)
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
    mpick = ask("Pilih mode:", ["Daily (check-in, box hantu, ghost event, free spin, piece, score)",
                                "Spin", "Task (mission, history, join, kode)", "Semua",
                                "Timed (free spin 4 jam, piece 1 jam, group pieces)",
                                "Dump task (print semua task/mission + simpan JSON, buat cek BonkBot)",
                                "Boinkers (spin 5x + claim +50 spin mingguan)"])
    mode = {1: "daily", 2: "spin", 3: "task", 4: "semua", 5: "timed", 6: "dump", 7: "boinkers"}[mpick]
    wallets = read_lines("wallet.txt")   # baris kosong diabaikan; "-" = skip akun itu
    for i in idxs:
        try:
            pk = wallets[i] if i < len(wallets) else None
            if pk and pk.lower() in ("-", "skip"):
                pk = None
            await run_account(i + 1, sessions[i], api_id, api_hash, mode, pk)
        except Exception as e:
            print(f"[{i + 1}] error: {e}")
        if i != idxs[-1]:
            await asyncio.sleep(3)
    print("Beresss.")

if __name__ == "__main__":
    asyncio.run(main())
