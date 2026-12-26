"""Telegram bot: يجلب الأرقام المميزة من Touch (MTC) و Alfa ويرسلها لك.

الاستعمال:
  1) انسخ .env.example إلى .env وضع BOT_TOKEN (من @BotFather)
  2) python bot.py
  3) ابعت /start للبوت من تلغرام (بيسجل CHAT_ID تلقائيًا)
بعدها يعمل وحده: يفحص تلقائيًا ويرسل كل رقم مميز جديد برسالة مستقلة، بدون أوامر أو قوائم.
البوت عام: أي شخص يرسل /start يصله كل رقم جديد.
(/stop لإيقاف الإشعارات و /start لإعادتها)
"""
import json
import os
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import requests

BASE = Path(__file__).parent
UA = {"User-Agent": "Mozilla/5.0"}


def load_env():
    f = BASE / ".env"
    if f.exists():
        for line in f.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


load_env()
TOKEN = os.environ.get("BOT_TOKEN", "")
CHECK_MIN = int(os.environ.get("CHECK_MINUTES", "2"))
API = f"https://api.telegram.org/bot{TOKEN}"
# على السيرفر: ضع DATA_DIR على مجلد دائم لا يُمسح عند إعادة التشغيل، وإلا تضيع الأرقام التي نزلت أثناء التوقف
DATA_DIR = Path(os.environ.get("DATA_DIR") or BASE)
STATE_FILE = DATA_DIR / "state.json"


# ---------- خادم الويب (للاستضافة على 0.0.0.0) ----------
class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"Bot is running!")

    def log_message(self, format, *args):
        pass


def start_web_server():
    port = int(os.environ.get("PORT", "8080"))
    server = HTTPServer(("0.0.0.0", port), HealthHandler)
    print(f"Web server listening on 0.0.0.0:{port}")
    server.serve_forever()


# ---------- الحالة ----------
def load_state():
    for f in (STATE_FILE, BASE / "state.json"):  # أول تشغيل مع DATA_DIR يبدأ من الملف المرفق مع البوت
        if f.exists():
            return json.loads(f.read_text(encoding="utf-8"))
    return {"chat_id": os.environ.get("CHAT_ID") or None, "seen": [], "active": True}


def save_state(s):
    """كتابة آمنة: إذا انقطع البوت أثناء الحفظ يبقى الملف السابق سليمًا."""
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(s), encoding="utf-8")
    os.replace(tmp, STATE_FILE)
    REMOTE["dirty"] = True


# ---------- نسخة الحالة في تلغرام ----------
# الاستضافة المجانية تمسح الملفات عند كل إعادة تشغيل، لذلك تُحفظ الحالة كملف مثبّت في محادثة CHAT_ID.
OWNER = (os.environ.get("CHAT_ID") or "").strip()
REMOTE_NAME = "bot_state.json"
REMOTE = {"on": bool(OWNER), "msg": None, "dirty": False}


def tg(method, **kw):
    j = requests.post(f"{API}/{method}", timeout=30, **kw).json()
    if not j.get("ok"):
        raise RuntimeError(f"Telegram {method}: {j.get('description', 'failed')}")
    return j["result"]


def remote_load():
    """يرجع الحالة المحفوظة في تلغرام، أو None إذا لم توجد. يرمي خطأ إذا تعذّرت القراءة."""
    pin = tg("getChat", data={"chat_id": OWNER}).get("pinned_message") or {}
    doc = pin.get("document") or {}
    if doc.get("file_name") != REMOTE_NAME:
        return None
    path = tg("getFile", data={"file_id": doc["file_id"]})["file_path"]
    r = requests.get(f"https://api.telegram.org/file/bot{TOKEN}/{path}", timeout=30)
    r.raise_for_status()
    st = r.json()
    REMOTE["msg"] = pin["message_id"]
    return st


def restore_state():
    """الملف المحلي أحدث إن وجد، وإلا نسخة تلغرام. لا نبدأ من الصفر بسبب عطل مؤقت، حتى لا تضيع الذاكرة."""
    while REMOTE["on"]:
        try:
            saved = remote_load()
            if saved and not STATE_FILE.exists():
                return saved
            break
        except Exception as e:
            print("state restore failed:", safe(e), flush=True)
            if "chat not found" in str(e) or "Forbidden" in str(e):
                print("CHAT_ID is wrong or never started the bot - Telegram backup is OFF", flush=True)
                REMOTE["on"] = False
            else:
                time.sleep(10)
    return load_state()


def remote_sync(st):
    """يحدّث الملف المثبّت إذا تغيّرت الحالة. عند الفشل يعيد المحاولة في الدورة التالية."""
    if not (REMOTE["on"] and REMOTE["dirty"]):
        return
    body = json.dumps(st).encode()
    try:
        if REMOTE["msg"]:
            try:
                tg("editMessageMedia", files={"f": (REMOTE_NAME, body)}, data={
                    "chat_id": OWNER, "message_id": REMOTE["msg"],
                    "media": json.dumps({"type": "document", "media": "attach://f"})})
            except RuntimeError as e:
                if "message to edit not found" in str(e) or "can't be edited" in str(e):
                    REMOTE["msg"] = None  # حُذفت الرسالة: نرسل غيرها
                elif "not modified" not in str(e):
                    raise
        if not REMOTE["msg"]:
            m = tg("sendDocument", files={"document": (REMOTE_NAME, body)}, data={
                "chat_id": OWNER, "disable_notification": "true",
                "caption": "💾 ذاكرة البوت. لا تحذف هذه الرسالة ولا تلغِ تثبيتها."})
            tg("pinChatMessage", data={
                "chat_id": OWNER, "message_id": m["message_id"], "disable_notification": "true"})
            REMOTE["msg"] = m["message_id"]
        REMOTE["dirty"] = False
    except Exception as e:
        print("state backup failed:", safe(e), flush=True)


def pretty(n):
    return f"{n[:2]} {n[2:5]} {n[5:]}"


# ---------- المصادر ----------
TOUCH_URL = "https://www.touch.com.lb/api/book-your-number/search"
TOUCH_CATEGORIES = ["diamondA", "diamondB", "golden", "silver", "bronze", "chrome"]
TOUCH_LABEL = {
    "diamondA": "Diamond A",
    "diamondB": "Diamond B",
    "golden": "Golden",
    "silver": "Silver",
    "bronze": "Bronze",
    "chrome": "Chrome",
}


def touch_category(cat):
    r = requests.post(
        TOUCH_URL,
        json={"reservation_type": cat, "gsm_pattern": [""] * 8},
        headers=UA,
        timeout=30,
    )
    r.raise_for_status()
    return r.json().get("numbers", [])


def fetch_touch(cats=None):
    """الفئات المميزة رسميًا فقط. فشل فئة لا يُسقط باقي الفئات."""
    out, errs, ok = {}, [], []
    for c in cats or TOUCH_CATEGORIES:
        try:
            for n in touch_category(c):
                out[n] = f"Touch ({TOUCH_LABEL.get(c, c)})"
            ok.append(f"Touch:{c}")
        except Exception as e:
            errs.append(f"Touch {TOUCH_LABEL.get(c, c)}: {safe(e)}")
    return out, errs, ok


ALFA_URL = "https://estore.alfa.com.lb/api/vanity/numbers"
PRICES = {}


def fetch_alfa():
    """قسم Special Numbers (vanity) في estore.alfa.com.lb - API عام بدون تسجيل دخول."""
    out, page = {}, 1
    while page <= 50:
        r = requests.get(ALFA_URL, params={"page": page, "limit": 100}, headers=UA, timeout=30)
        r.raise_for_status()
        j = r.json()
        for d in j["data"]:
            if d.get("reservation_status") != "available":
                continue
            tier = d["tier"]["name"]
            if tier.lower() != "regular" or d.get("prefix") == "03":
                out[d["phone_number"]] = f"Alfa ({tier})"
                PRICES[d["phone_number"]] = d.get("price")
        p = j["pagination"]
        if page * p["limit"] >= p["count"] or not j["data"]:
            break
        page += 1
    return out


def collect():
    """يرجع (الأرقام، الأخطاء، المصادر التي نجح جلبها)."""
    res, errs, ok = {}, [], []
    with ThreadPoolExecutor(len(TOUCH_CATEGORIES) + 1) as ex:
        alfa = ex.submit(fetch_alfa)
        for n, e, o in ex.map(lambda c: fetch_touch([c]), TOUCH_CATEGORIES):
            res.update(n)
            errs += e
            ok += o
        try:
            res.update(alfa.result())
            ok.append("Alfa")
        except Exception as e:
            errs.append(f"Alfa: {safe(e)}")
    return res, errs, ok


# ---------- تلغرام ----------
def safe(e):
    """نص الخطأ بدون التوكن."""
    s = str(e)
    return s.replace(TOKEN, "***") if TOKEN else s


def split_text(text, limit=3800):
    """يقسم الرسالة عند نهاية سطر حتى لا ينقطع رقم بالنص."""
    parts, cur = [], ""
    for line in text.split("\n"):
        while len(line) > limit:
            if cur:
                parts.append(cur)
                cur = ""
            parts.append(line[:limit])
            line = line[limit:]
        if cur and len(cur) + 1 + len(line) > limit:
            parts.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    return parts + [cur] if cur else parts


def send(chat, text):
    """يرسل الرسالة ويرمي خطأ إذا لم يقبلها تلغرام."""
    for part in split_text(text):
        for attempt in range(3):
            j = requests.post(f"{API}/sendMessage", data={"chat_id": chat, "text": part}, timeout=30).json()
            if j.get("ok"):
                break
            wait = (j.get("parameters") or {}).get("retry_after")
            if wait is None or wait > 60 or attempt == 2:
                raise RuntimeError(f"Telegram: {j.get('description', 'send failed')}")
            time.sleep(wait + 1)


TIER_ORDER = ["diamond a", "diamond b", "diamond", "golden", "gold", "silver", "bronze", "chrome"]
TIER_ICON = {"diamond": "💎", "golden": "🥇", "gold": "🥇", "silver": "🥈", "bronze": "🥉", "chrome": "🔘"}


def split_src(src):
    op, _, rest = src.partition(" (")
    return op, rest.rstrip(")")


def tier_key(t):
    t = t.lower()
    for i, k in enumerate(TIER_ORDER):
        if t.startswith(k):
            return i
    return 99


def tier_icon(t):
    t = t.lower()
    return next((v for k, v in TIER_ICON.items() if t.startswith(k)), "✨")


def source_of(src):
    """'Touch (Golden)' -> 'Touch:golden' ، 'Alfa (...)' -> 'Alfa'"""
    op, tier = split_src(src)
    if op == "Alfa":
        return "Alfa"
    return "Touch:" + next((k for k, v in TOUCH_LABEL.items() if v == tier), tier)


def mark_seen(st, nums):
    st["seen"] = list(set(st["seen"]) | set(nums))
    save_state(st)


def baseline(st, nums, ok):
    """أول جلب ناجح لأي مصدر يُحفظ بدون إشعار، حتى لا تصل كل أرقامه كأنها جديدة."""
    first = set(ok) - set(st["ready"])
    if not first:
        return 0
    old = [n for n, src in nums.items() if source_of(src) in first]
    st["ready"] = sorted(set(st["ready"]) | first)
    mark_seen(st, old)
    return len(old)


GONE_CHECKS = 3  # يُعتبر الرقم محجوزًا بعد غيابه هذا العدد من الفحوصات المتتالية


def track_returned(st, nums, errs):
    """يرجع الأرقام القديمة التي اختفت ثم عادت متوفرة، ويحدّث سجل الأرقام الغائبة."""
    gone = st.setdefault("gone", {})
    before = dict(gone)
    returned = {n for n in nums if gone.pop(n, 0) >= GONE_CHECKS}
    # مصدر كبير رجع فارغًا فجأة = عطل عندهم على الأغلب، فلا نعتبر أرقامه محجوزة. الفئات الصغيرة قد تنفد فعلًا.
    srcs = [source_of(src) for src in nums.values()]
    now = set(srcs)
    had = set(st.get("had", []))
    if not errs and had <= now:
        for n in set(st["seen"]) - set(nums):
            gone[n] = min(gone.get(n, 0) + 1, GONE_CHECKS)
    st["had"] = sorted(had | {s for s in now if srcs.count(s) >= 20})
    if gone != before or set(st["had"]) != had:
        save_state(st)
    return returned


def queue_new(st, nums, returned=()):
    """يضع كل رقم جديد كرسالة مستقلة في صندوق كل حساب مفعّل."""
    if not nums:
        return
    for n in sorted(nums, key=lambda n: (tier_key(split_src(nums[n])[1]), n)):
        op, tier = split_src(nums[n])
        price = PRICES.get(n)
        title = "🔄 رقم رجع متوفر" if n in returned else "🔔 رقم جديد"
        text = f"{title}\n{tier_icon(tier)} {op} — {tier}\n{pretty(n)}" + (f"   ${price}" if price else "")
        for chat, active in st["chats"].items():
            if active:
                st["outbox"].setdefault(chat, []).append(text)
    mark_seen(st, nums)


def flush_outbox(st):
    """تُحذف الرسالة من الصندوق فقط بعد أن يقبلها تلغرام. فشل حساب لا يؤثر على الآخر."""
    for chat, box in list(st["outbox"].items()):
        while box and st["chats"].get(chat):
            try:
                send(chat, box[0])
            except Exception as e:
                print(f"send failed ({len(box)} pending):", safe(e))
                if "Forbidden" in str(e) or "chat not found" in str(e):
                    st["chats"].pop(chat, None)
                    st["outbox"].pop(chat, None)
                    save_state(st)
                break
            box.pop(0)
            save_state(st)
            time.sleep(1)


def check_and_notify(st):
    nums, errs, ok = collect()
    if errs:
        print("errors:", errs)
    baseline(st, nums, ok)
    seen = set(st["seen"])
    returned = track_returned(st, nums, errs)
    queue_new(st, {n: s for n, s in nums.items() if n not in seen or n in returned}, returned)
    remote_sync(st)  # قبل الإرسال: إذا انقطع البوت تبقى الرسائل المعلّقة محفوظة
    flush_outbox(st)
    remote_sync(st)


def single_instance():
    """يمنع تشغيل نسختين معًا، لأنهما تتنازعان على الرسائل وملف الحالة."""
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", 47653))
        s.listen(1)
    except OSError:
        raise SystemExit("البوت شغّال أصلًا في نافذة أخرى. لا حاجة لتشغيله مرة ثانية.")
    return s


def main():
    if not TOKEN:
        raise SystemExit("ضع BOT_TOKEN في ملف .env")
    lock = single_instance()
    threading.Thread(target=start_web_server, daemon=True).start()
    st = restore_state()
    if "ready" not in st:
        st["ready"] = [f"Touch:{c}" for c in TOUCH_CATEGORIES] + ["Alfa"] if st["seen"] else []
    if "chats" not in st:
        st["chats"] = {str(st["chat_id"]): st["active"]} if st["chat_id"] else {}
    st.setdefault("outbox", {})
    offset, last = None, 0
    save_state(st)  # يكشف فورًا إذا كان المجلد غير قابل للكتابة
    print(f"Bot running... state={STATE_FILE} seen={len(st['seen'])} chats={len(st['chats'])} telegram_backup={'on' if REMOTE['on'] else 'off'}", flush=True)
    while True:
        try:
            r = requests.get(f"{API}/getUpdates", params={"timeout": 20, "offset": offset}, timeout=40).json()
            if not r.get("ok"):
                raise RuntimeError(f"Telegram: {r.get('description')} - check BOT_TOKEN in .env")
            for u in r.get("result", []):
                offset = u["update_id"] + 1
                m = u.get("message") or {}
                text, chat = m.get("text", ""), (m.get("chat") or {}).get("id")
                if not chat:
                    continue
                chat = str(chat)
                cmd = text.split()[0].split("@")[0].lower() if text.startswith("/") else ""
                if cmd == "/start":
                    st["chat_id"] = st["chat_id"] or chat
                    st["chats"][chat] = True
                    save_state(st)
                    if not st["ready"]:
                        nums, errs, ok = collect()
                        count = baseline(st, nums, ok)
                        msg = f"تم حفظ {count} رقم مميز موجود حاليًا. أي رقم مميز جديد بيوصلك إشعار فيه عند الفحص التالي."
                        if errs:
                            msg += "\n⚠️ تعذّر جلب بعض المصادر وسأعيد المحاولة:\n" + "\n".join(errs)
                        send(chat, msg)
                    send(chat, f"البوت شغّال. بفحص تلقائيًا كل {CHECK_MIN} دقيقة وببعتلك كل رقم مميز جديد لحاله.")
                elif cmd == "/stop" and chat in st["chats"]:
                    st["chats"][chat] = False
                    st["outbox"].pop(chat, None)
                    save_state(st)
                    send(chat, "تم إيقاف التنبيهات. /start لتشغيلها.")
            remote_sync(st)
            if any(st["chats"].values()) and time.time() - last > CHECK_MIN * 60:
                last = time.time()
                check_and_notify(st)
        except Exception as e:
            print("error:", safe(e))
            time.sleep(5)


if __name__ == "__main__":
    main()
