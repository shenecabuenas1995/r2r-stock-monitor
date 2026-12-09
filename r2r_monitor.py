#!/usr/bin/env python3
"""R2R Fulfilment stock monitor.

Checks every product on https://shop.r2rfulfilment.com/ and emails a summary when:
  * a new pair is added to the site
  * a pair that was fully sold out comes back in stock (restock)
  * a sold-out size becomes available again
  * the stock quantity of a size goes up

Usage:
  r2r_monitor.py              run one check (first run only saves a baseline)
  r2r_monitor.py --dry-run    run a check, write the email to last_email.html, send nothing
  r2r_monitor.py --test-email send a test email to confirm the email setup works
"""
import html
import json
import os
import re
import smtplib
import subprocess
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

BASE = "https://shop.r2rfulfilment.com"  # moved from r2rfulfilment.com in Dec 2026
HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(HERE, "config.json")
STATE_PATH = os.path.join(HERE, "state.json")
STATUS_PATH = os.path.join(HERE, "status.json")  # remembers if the site is blocking us
LOG_PATH = os.path.join(HERE, "monitor.log")
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126 Safari/537.36"
DELAY = float(os.environ.get("R2R_DELAY", "0.3"))  # pause before each product page request
WORKERS = int(os.environ.get("R2R_WORKERS", "4"))  # product pages fetched at the same time


def log(msg):
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}"
    print(line)
    with open(LOG_PATH, "a") as f:
        f.write(line + "\n")


class Blocked(RuntimeError):
    """The site answered with a bot check or keeps rate-limiting us."""


def fetch(url, tries=3):
    last_code = None
    for attempt in range(tries):
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en-GB"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            last_code = e.code
            if e.code == 404:
                return None
            if e.code == 403 and e.headers.get("cf-mitigated") == "challenge":
                # Bot check ("Verifying your connection"). Retrying won't help, so stop here.
                raise Blocked(f"bot check on {url}")
            wait = 15 * (attempt + 1) if e.code == 429 else 5 * (attempt + 1)
        except Exception:
            last_code = None
            wait = 5 * (attempt + 1)
        if attempt < tries - 1:
            time.sleep(wait)
    if last_code == 429:
        raise Blocked(f"rate-limited on {url}")
    raise RuntimeError(f"Failed to fetch {url}")


def load_status():
    try:
        return json.load(open(STATUS_PATH))
    except (OSError, ValueError):
        return {}


def handle_blocked(reason):
    """The site is blocking automated checks. Email once when it starts, then stay quiet (job stays green)."""
    status = load_status()
    log(f"BLOCKED {reason} - skipping this check")
    if not status.get("blocked_since"):
        status["blocked_since"] = f"{datetime.now():%d %b %Y, %H:%M}"
        try:
            send_email(
                "R2R Stock Monitor: paused - site is blocking automated checks",
                f"<p>R2R Fulfilment is showing a bot check ({html.escape(reason)}), so stock can't be read right now.</p>"
                "<p>The monitor keeps trying every run and will email you once when checks work again. "
                "You won't get a failure email every run.</p>",
                f"R2R is blocking automated checks ({reason}). The monitor keeps trying and will email once it works again.",
            )
        except Exception as e:
            log(f"WARN could not send blocked notice: {e}")
    json.dump(status, open(STATUS_PATH, "w"))


def clear_blocked():
    status = load_status()
    if status.get("blocked_since"):
        try:
            send_email("R2R Stock Monitor: back to normal",
                       f"<p>Stock checks are working again (they were blocked since {html.escape(status['blocked_since'])}).</p>",
                       f"Stock checks are working again (blocked since {status['blocked_since']}).")
        except Exception as e:
            log(f"WARN could not send recovery notice: {e}")
    json.dump({}, open(STATUS_PATH, "w"))


def list_product_handles():
    handles = set()
    index = fetch(f"{BASE}/sitemap.xml") or ""
    for sm in re.findall(r"<loc>([^<]*sitemap_products[^<]*)</loc>", index):
        xml = fetch(html.unescape(sm)) or ""
        handles.update(re.findall(r"<loc>https://(?:shop\.)?r2rfulfilment\.com/products/([^<?#/]+)</loc>", xml))
    # Also walk the "all" collection, in case the sitemap lags behind a brand-new product.
    for page in range(1, 31):
        s = fetch(f"{BASE}/collections/all?page={page}") or ""
        handles |= set(re.findall(r'href="/(?:collections/[^/"]+/)?products/([^"#?/]+)', s))
        if f"page={page + 1}" not in s:
            break
        time.sleep(DELAY)
    return sorted(handles)


def parse_product(handle, s):
    m = re.search(r"var meta = (\{.*?\});\s*\n", s)
    if not m:
        return None
    meta = json.loads(m.group(1)).get("product") or {}
    stock = {int(k): int(v) for k, v in re.findall(r"variantStock\[(\d+)\]\s*=\s*(-?\d+)", s)}
    tm = re.search(r'<meta property="og:title" content="([^"]*)"', s)
    title = html.unescape(tm.group(1)) if tm else handle
    sizes = {}
    for v in meta.get("variants", []):
        size = v.get("public_title") or v.get("name", "").split(" - ")[-1]
        sizes[size] = max(0, stock.get(v["id"], 0))
    return {
        "title": title,
        "brand": meta.get("vendor") or "",
        "url": f"{BASE}/products/{handle}",
        "sizes": sizes,
    }


def size_key(s):
    m = re.search(r"(\d+(?:\.\d+)?)", s)
    return (float(m.group(1)) if m else 999, s)


def detect_changes(old, new):
    events = []  # (kind, product, details)
    for h, p in new.items():
        prev = old.get(h)
        if prev is None:
            if sum(p["sizes"].values()) > 0:
                events.append(("NEW PAIR", p, "Newly added to the site"))
            continue
        old_total = sum(prev["sizes"].values())
        new_total = sum(p["sizes"].values())
        lines = []
        for size, qty in p["sizes"].items():
            before = prev["sizes"].get(size, 0)
            if qty > before:
                if before == 0:
                    lines.append(f"{size}: back in stock ({qty})")
                else:
                    lines.append(f"{size}: {before} → {qty} (+{qty - before})")
        if not lines:
            continue
        if old_total == 0 and new_total > 0:
            kind = "RESTOCK"
        elif any("back in stock" in l for l in lines):
            kind = "SIZES BACK"
        else:
            kind = "STOCK INCREASE"
        events.append((kind, p, lines))
    order = {"NEW PAIR": 0, "RESTOCK": 1, "SIZES BACK": 2, "STOCK INCREASE": 3}
    events.sort(key=lambda e: (order[e[0]], e[1]["title"]))
    return events


def stock_table(p):
    rows = []
    for size in sorted(p["sizes"], key=size_key):
        qty = p["sizes"][size]
        if qty > 0:
            rows.append(f"<tr><td style='padding:2px 12px 2px 0'>{html.escape(size)}</td><td>{qty}</td></tr>")
    return "<table style='border-collapse:collapse;font-size:14px'>" + "".join(rows) + "</table>"


def build_email(events):
    counts = {}
    for k, _, _ in events:
        counts[k] = counts.get(k, 0) + 1
    summary = ", ".join(f"{v} {k.lower()}" for k, v in counts.items())
    subject = f"R2R stock alert: {summary}"
    colours = {"NEW PAIR": "#1a7f37", "RESTOCK": "#0b5cad", "SIZES BACK": "#8250df", "STOCK INCREASE": "#9a6700"}
    parts = [f"<h2 style='margin:0 0 4px'>R2R Fulfilment stock changes</h2>"
             f"<p style='color:#555;margin:0 0 16px'>Detected {datetime.now():%d %b %Y, %H:%M}. {summary}.</p>"]
    text = [f"R2R Fulfilment stock changes, {datetime.now():%d %b %Y %H:%M}", ""]
    for kind, p, details in events:
        total = sum(p["sizes"].values())
        detail_list = [details] if isinstance(details, str) else details
        parts.append(
            f"<div style='border:1px solid #ddd;border-radius:8px;padding:12px 14px;margin:0 0 12px'>"
            f"<div style='font-size:12px;font-weight:bold;color:{colours[kind]}'>{kind}</div>"
            f"<div style='font-size:16px;font-weight:bold;margin:2px 0'><a href='{p['url']}'>{html.escape(p['title'])}</a></div>"
            f"<div style='color:#555;margin-bottom:6px'>Brand: {html.escape(p['brand'])} · Total in stock: {total}</div>"
            f"<div style='margin-bottom:6px'>{'<br>'.join(html.escape(d) for d in detail_list)}</div>"
            f"<div style='font-size:12px;color:#555'>Available UK sizes (qty):</div>{stock_table(p)}</div>"
        )
        avail = ", ".join(f"{s} ({q})" for s, q in sorted(p["sizes"].items(), key=lambda x: size_key(x[0])) if q > 0)
        text += [f"[{kind}] {p['title']} | Brand: {p['brand']} | Total: {total}",
                 *[f"  - {d}" for d in detail_list], f"  Sizes: {avail}", f"  {p['url']}", ""]
    return subject, "".join(parts), "\n".join(text)


def load_config():
    # In the cloud (GitHub Actions) settings come from encrypted secrets; on a Mac from config.json + Keychain.
    if os.environ.get("SMTP_USER"):
        return {
            "smtp_user": os.environ["SMTP_USER"],
            "recipients": [r.strip() for r in os.environ.get("RECIPIENTS", os.environ["SMTP_USER"]).split(",") if r.strip()],
            "password": os.environ.get("SMTP_PASSWORD", "").replace(" ", ""),
        }
    cfg = json.load(open(CONFIG_PATH))
    cfg["password"] = subprocess.run(
        ["security", "find-generic-password", "-s", cfg["keychain_service"], "-a", cfg["smtp_user"], "-w"],
        capture_output=True, text=True,
    ).stdout.strip().replace(" ", "")
    return cfg


def send_email(subject, html_body, text_body):
    cfg = load_config()
    pw = cfg["password"]
    if not pw:
        raise RuntimeError("Gmail app password not found (Keychain or SMTP_PASSWORD secret)")
    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = f"R2R Stock Monitor <{cfg['smtp_user']}>"
    msg["To"] = ", ".join(cfg["recipients"])
    msg.attach(MIMEText(text_body, "plain", "utf-8"))
    msg.attach(MIMEText(f"<div style='font-family:Arial,sans-serif'>{html_body}</div>", "html", "utf-8"))
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as s:
        s.login(cfg["smtp_user"], pw)
        s.sendmail(cfg["smtp_user"], cfg["recipients"], msg.as_string())


def main():
    dry = "--dry-run" in sys.argv
    if "--test-email" in sys.argv:
        send_email("R2R Stock Monitor: test email",
                   "<p>Your R2R stock monitor can send email. You'll get alerts here when new pairs or restocks appear.</p>",
                   "Your R2R stock monitor can send email.")
        log("Test email sent")
        return

    old = json.load(open(STATE_PATH)) if os.path.exists(STATE_PATH) else None
    try:
        handles = list_product_handles()
    except Blocked as e:
        handle_blocked(str(e))
        return
    new = {}
    failed = 0
    blocked = None

    def read_one(h):
        time.sleep(DELAY)
        s = fetch(f"{BASE}/products/{h}")
        return h, (parse_product(h, s) if s else None)

    # A few pages at once keeps each check short (GitHub bills per minute).
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futures = [pool.submit(read_one, h) for h in handles]
        for fut in futures:
            try:
                h, p = fut.result()
                if p:
                    new[h] = p
            except Blocked as e:
                if blocked is None:  # stop asking for more pages once the site pushes back
                    blocked = str(e)
                    for f in futures:
                        f.cancel()
            except Exception as e:  # includes cancelled futures
                failed += 1
                if blocked is None:
                    log(f"WARN {e}")

    if blocked and not new:
        handle_blocked(blocked)
        return
    if blocked:
        log(f"WARN {blocked} - only {len(new)} of {len(handles)} products read")
    elif not dry:
        clear_blocked()

    if not new:
        log("ERROR no products read - site down or layout changed; state left unchanged")
        sys.exit(1)

    if old is None:
        json.dump(new, open(STATE_PATH, "w"), indent=1)
        log(f"Baseline saved: {len(new)} products. Alerts start from the next check.")
        return

    events = detect_changes(old, new)
    # Keep products we couldn't read this time (or that vanished) as sold out,
    # so if they reappear later it counts as a restock rather than a new pair.
    merged = {h: {**p, "sizes": {k: 0 for k in p["sizes"]}} for h, p in old.items() if h not in new}
    if failed:  # don't zero out products that only failed to load this run
        merged.update({h: old[h] for h in old if h not in new and h in handles})
    merged.update(new)

    if events:
        subject, body, text = build_email(events)
        if dry:
            open(os.path.join(HERE, "last_email.html"), "w").write(f"<h3>{html.escape(subject)}</h3>{body}")
            log(f"DRY RUN: {subject} (written to last_email.html)")
        else:
            send_email(subject, body, text)
            log(f"Email sent: {subject}")
    else:
        log(f"No changes ({len(new)} products checked)")
    if not dry:
        json.dump(merged, open(STATE_PATH, "w"), indent=1)


if __name__ == "__main__":
    main()
