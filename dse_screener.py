import io
import json
import ssl
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import certifi
import pandas as pd
import requests

NTFY_TOPIC = "dse-alert-662f1e91d51a6e5a"
PRICE_ALERTS = {"MONNOFABR": 24}
MULTIPLIER = 2.3
DAYS = 5
METRIC = "VALUE"
MIN_VALUE_MN = 0
EVERY_SECONDS = 300

BASE = "https://old.dsebd.org"
TZ = ZoneInfo("Asia/Dhaka")
STATE = Path("sent_alerts.json")
CA_URL = "http://crt.sectigo.com/SectigoPublicServerAuthenticationCADVR36.crt"
_bundle = None


def ca_bundle():
    global _bundle
    if _bundle is None:
        try:
            der = requests.get(CA_URL, timeout=30).content
            pem = ssl.DER_cert_to_PEM_cert(der)
            Path("inter.pem").write_text(pem)
            subprocess.run(["openssl", "verify", "-CAfile", certifi.where(), "inter.pem"],
                           check=True, capture_output=True)
            Path("ca.pem").write_text(Path(certifi.where()).read_text() + "\n" + pem)
            _bundle = "ca.pem"
        except Exception as e:
            print("certificate problem:", e)
            return certifi.where()
    return _bundle


def fetch(url):
    r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=90, verify=ca_bundle())
    r.raise_for_status()
    return r.text


def parse(html):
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
        raise ValueError("DSE পেজে টেবিল পাওয়া যায়নি")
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
    print("days:", ", ".join(last))
    return g[(g["count"] == DAYS) & (g["mean"] > 0)]["mean"].to_dict()


def notify(text):
    r = requests.post(f"https://ntfy.sh/{NTFY_TOPIC}", data=text.encode("utf-8"), timeout=30)
    r.raise_for_status()


def price_scan(html, sent, now):
    for t in pd.read_html(io.StringIO(html)):
        t.columns = [str(c).upper().strip() for c in t.columns]
        code = next((c for c in t.columns if "TRADING CODE" in c), None)
        ltp = next((c for c in t.columns if c.startswith("LTP")), None)
        if not (code and ltp):
            continue
        for name, price in zip(t[code].astype(str).str.strip(), t[ltp]):
            target = PRICE_ALERTS.get(name)
            price = pd.to_numeric(str(price).replace(",", ""), errors="coerce")
            key = "PRICE:" + name
            if target and key not in sent and price >= target:
                notify(f"দাম অ্যালার্ট {now:%H:%M}\n{name}: {price:,.2f} টাকা (লক্ষ্য {target})")
                sent.add(key)


def scan(avg, now):
    html = fetch(f"{BASE}/latest_share_price_scroll_l.php")
    if f"{now:%b} {now.day:02d}, {now.year}" not in html:
        print("no data for today yet")
        return
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    sent = set(state.get(str(now.date()), []))
    price_scan(html, sent, now)
    STATE.write_text(json.dumps({str(now.date()): sorted(sent)}))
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
    print(f"{now:%H:%M} new alerts: {len(hits)}")


def main():
    now = datetime.now(TZ)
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
                print("problem:", type(e).__name__)
                if not warned:
                    notify(f"স্ক্যানে সমস্যা ({type(e).__name__}), আবার চেষ্টা চলবে")
                    warned = True
        time.sleep(EVERY_SECONDS)


if __name__ == "__main__":
    main()
