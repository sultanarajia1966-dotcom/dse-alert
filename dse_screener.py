"""DSE ইন্ট্রাডে স্ক্রিনার: আজকের VALUE >= আগের ৫ ট্রেডিং দিনের গড়ের ২.৩ গুণ হলে ntfy অ্যালার্ট।

ইনস্টল:  pip install requests pandas lxml tzdata
চালানো:  GitHub Actions (dse.yml)
"""
import io
import json
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import requests

NTFY_TOPIC = "dse-alert-662f1e91d51a6e5a"  # ntfy অ্যাপে এই নামটি Subscribe করুন

MULTIPLIER = 2.3        # গড়ের কত গুণ
DAYS = 5                # আগের কত ট্রেডিং দিন
METRIC = "VALUE"        # "VALUE" (লেনদেন, মিলিয়ন টাকা) অথবা "VOLUME" (শেয়ার সংখ্যা)
MIN_VALUE_MN = 0        # খুব ছোট লেনদেন বাদ দিতে চাইলে যেমন 5 দিন
EVERY_SECONDS = 300     # প্রতি ৫ মিনিটে স্ক্যান

BASE = "https://www.dsebd.org"
TZ = ZoneInfo("Asia/Dhaka")
STATE = Path("sent_alerts.json")


def fetch(url):
    r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=60)
    r.raise_for_status()
    return r.text


def parse(html):
    """পেজের সব টেবিল থেকে শেয়ারের সারিগুলো বের করে।"""
    frames = []
    for t in pd.read_html(io.StringIO(html)):
        t.columns = [str(c).upper().strip() for c in t.columns]
        code = next((c for c in t.columns if "TRADING CODE" in c), None)
        metric = next((c for c in t.columns if c.startswith(METRIC)), None)
        value = next((c for c in t.columns if c.startswith("VALUE")), None)
        if not (code and metric and value):
            continue
        date = next((c for c in t.columns if c == "DATE"), None)
        num = lambda s: pd.to_numeric(s.astype(str).str.replace(",", ""), errors="coerce")
        frames.append(pd.DataFrame({
            "code": t[code].astype(str).str.strip(),
            "date": t[date].astype(str) if date else "",
            "metric": num(t[metric]),
            "value_mn": num(t[value]),
        }))
    if not frames:
        raise ValueError("DSE পেজে টেবিল পাওয়া যায়নি (পেজের গঠন বদলাতে পারে)")
    return pd.concat(frames).dropna(subset=["metric"]).drop_duplicates(["code", "date"])


def averages(today):
    start, end = today - timedelta(days=30), today - timedelta(days=1)
    df = parse(fetch(f"{BASE}/day_end_archive.php?startDate={start}&endDate={end}"
                     "&inst=All%20Instrument&archive=data"))
    last = sorted(df["date"].unique())[-DAYS:]
    if len(last) < DAYS:
        raise ValueError("পর্যাপ্ত পুরনো ডেটা পাওয়া যায়নি")
    df = df[df["date"].isin(last)]
    g = df.groupby("code")["metric"].agg(["mean", "count"])
    print("গড় হিসাবের দিন:", ", ".join(last))
    return g[(g["count"] == DAYS) & (g["mean"] > 0)]["mean"].to_dict()


def notify(text):
    r = requests.post(f"https://ntfy.sh/{NTFY_TOPIC}", data=text.encode("utf-8"), timeout=30)
    r.raise_for_status()


def scan(avg, now):
    html = fetch(f"{BASE}/latest_share_price_scroll_l.php")
    # ছুটির দিনে পেজে আগের দিনের ডেটা থাকে, তাই তারিখ মিলিয়ে নেওয়া হচ্ছে
    if f"{now:%b} {now.day:02d}, {now.year}" not in html:
        print("আজকের ডেটা এখনো আসেনি / আজ বাজার বন্ধ")
        return

    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    sent = set(state.get(str(now.date()), []))
    hits = []
    for row in parse(html).itertuples():
        base = avg.get(row.code)
        if base and row.code not in sent and row.value_mn >= MIN_VALUE_MN:
            ratio = row.metric / base
            if ratio >= MULTIPLIER:
                hits.append((ratio, row.code, row.metric, base))

    hits.sort(reverse=True)
    for i in range(0, len(hits), 30):
        chunk = hits[i:i + 30]
        lines = [f"{c}: {r:.1f} গুণ (আজ {m:,.2f}, গড় {b:,.2f})" for r, c, m, b in chunk]
        notify(f"DSE {METRIC} অ্যালার্ট {now:%H:%M}\n" + "\n".join(lines))
        sent.update(c for _, c, _, _ in chunk)
        STATE.write_text(json.dumps({str(now.date()): sorted(sent)}))
    print(f"{now:%H:%M} — নতুন অ্যালার্ট: {len(hits)}")


def main():
    now = datetime.now(TZ)
    # শুরুতেই DSE থেকে ডেটা এনে পরীক্ষা করা হয়
    try:
        avg = averages(now.date())
        notify(f"DSE স্ক্রিনার চালু ✅ {len(avg)}টি শেয়ারের গড় পাওয়া গেছে")
    except Exception as e:
        notify(f"DSE থেকে ডেটা আনা যায়নি ❌ {type(e).__name__}: {str(e)[:300]}")
        raise
    warned = False
    while f"{datetime.now(TZ):%H:%M}" <= "14:40":
        now = datetime.now(TZ)
        if f"{now:%H:%M}" >= "10:00":
            try:
                scan(avg, now)
            except Exception as e:
                print("সমস্যা:", type(e).__name__)
                if not warned:
                    notify(f"স্ক্যানে সমস্যা ({type(e).__name__}), আবার চেষ্টা চলবে")
                    warned = True
        time.sleep(EVERY_SECONDS)


if __name__ == "__main__":
    main()
