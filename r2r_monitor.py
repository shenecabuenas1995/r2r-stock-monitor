#!/usr/bin/env python3
"""R2R Fulfilment stock monitor.

Checks every product on https://shop.r2rfulfilment.com/ and emails a summary when:
  * a new pair is added to the site
  * a pair that was fully sold out comes back in stock (restock)
  * a sold-out size becomes available again
  * the stock quantity of a size goes up

Since 10 Dec 2026 R2R only shows stock to logged-in trade customers. While that is the case the
monitor does not try to get around it: it only compares R2R's public sitemap to spot new pairs,
keeps the last real stock numbers untouched, and goes back to full checks if stock is public again.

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
from concurrent.futures import CancelledError, ThreadPoolExecutor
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
DELAY = float(os.environ.get("R2R_DELAY", "1"))  # pause before each product page request
WORKERS = int(os.environ.get("R2R_WORKERS", "2"))  # product pages fetched at the same time
BLOCK_NOTICE_AFTER = 3600  # only email about blocking once it has lasted this many seconds


def log(msg):
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}"
    print(line)
    with open(LOG_PATH, "a") as f:
        f.write(line + "\n")


class Blocked(RuntimeError):
    """The site answered with a bot check or keeps rate-limiting us."""


class StockHidden(RuntimeError):
    """The product page loaded but shows no stock numbers (login needed, or the layout changed)."""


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
            wait = 5 * (attempt + 1)
            if e.code == 429:  # wait as long as the site asks us to
                retry_after = e.headers.get("retry-after") or ""
                wait = min(int(retry_after), 120) + 5 if retry_after.isdigit() else 65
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


def save_status(status):
    json.dump(status, open(STATUS_PATH, "w"))


def handle_blocked(reason):
    """The site is limiting us. Short blocks clear up by themselves, so only email if it lasts."""
    status = load_status()
    log(f"BLOCKED {reason} - skipping this check")
    status.setdefault("blocked_at", time.time())
    if time.time() - status["blocked_at"] >= BLOCK_NOTICE_AFTER and not status.get("blocked_notice"):
        send_email(
            "R2R Stock Monitor: paused - R2R is limiting checks",
            f"<p>R2R has been refusing checks for over an hour ({html.escape(reason)}).</p>"
            "<p>The monitor keeps trying and will email you once when checks work again.</p>",
            f"R2R has been refusing checks for over an hour ({reason}). You'll get one email when checks work again.",
        )
        status["blocked_notice"] = True
    save_status(status)


def clear_blocked():
    status = load_status()
    if status.get("blocked_notice"):
        send_email("R2R Stock Monitor: checks are getting through again",
                   "<p>R2R is answering checks again.</p>", "R2R is answering checks again.")
    status.pop("blocked_at", None)
    status.pop("blocked_notice", None)
    save_status(status)


def set_stock_hidden(hidden):
    """Email once when R2R hides its stock numbers and once when they are readable again."""
    status = load_status()
    if hidden and not status.get("stock_hidden"):
        send_email(
            "R2R Stock Monitor: R2R now hides stock behind a login",
            "<p>R2R only shows sizes and stock to logged-in trade customers now, so <b>restock, size and "
            "quantity alerts are off</b>.</p><p>You'll still get an email when a new pair is added to the "
            "site, without sizes or stock. Full alerts restart by themselves if the stock becomes readable again.</p>",
            "R2R only shows stock to logged-in trade customers now, so restock, size and quantity alerts are off. "
            "You'll still get an email when a new pair is added (without sizes or stock).",
        )
    elif not hidden and status.get("stock_hidden"):
        send_email("R2R Stock Monitor: full stock alerts are back",
                   "<p>R2R's stock numbers are readable again, so all alerts are back on.</p>",
                   "R2R's stock numbers are readable again, so all alerts are back on.")
    status["stock_hidden"] = hidden
    save_status(status)


def list_product_handles():
    """{handle: product name} from R2R's public sitemap."""
    handles = {}
    index = fetch(f"{BASE}/sitemap.xml") or ""
    for sm in re.findall(r"<loc>([^<]*sitemap_products[^<]*)</loc>", index):
        xml = fetch(html.unescape(sm)) or ""
        for entry in re.findall(r"<url>(.*?)</url>", xml, re.S):
            m = re.search(r"<loc>https://(?:shop\.)?r2rfulfilment\.com/products/([^<?#/]+)</loc>", entry)
            if m:
                t = re.search(r"<image:title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</image:title>", entry, re.S)
                handles[m.group(1)] = html.unescape(t.group(1)).strip() if t else m.group(1).replace("-", " ").title()
    return handles


def parse_product(handle, s):
    m = re.search(r"var meta = (\{.*?\});\s*\n", s)
    if not m:
        return None
    meta = json.loads(m.group(1)).get("product") or {}
    stock = {int(k): int(v) for k, v in re.findall(r"variantStock\[(\d+)\]\s*=\s*(-?\d+)", s)}
    if meta.get("variants") and not stock:
        raise StockHidden(handle)  # never treat "can't see the stock" as "sold out"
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


def alert_new_pairs(old, handles, dry):
    """Stock is hidden: report only pairs that are new in the public sitemap. Returns the state to save."""
    added = [h for h in sorted(handles) if h not in old]
    if added:
        subject = f"R2R stock alert: {len(added)} new pair{'s' if len(added) > 1 else ''} (stock hidden)"
        rows = "".join(f"<li><a href='{BASE}/products/{h}'>{html.escape(handles[h])}</a></li>" for h in added)
        text = "\n".join(f"- {handles[h]}: {BASE}/products/{h}" for h in added)
        note = "R2R only shows brand, sizes and stock after logging in, so please check those on the site."
        if not dry:
            send_email(subject, f"<h2>New on R2R</h2><ul>{rows}</ul><p>{note}</p>", f"New on R2R\n{text}\n\n{note}")
        log(f"{'DRY RUN' if dry else 'Email sent'}: {subject}")
    else:
        log(f"STOCK HIDDEN (login needed) - no new pairs ({len(handles)} products listed)")
    return {**old, **{h: {"title": handles[h], "brand": "", "url": f"{BASE}/products/{h}", "sizes": {}} for h in added}}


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
    new, hidden, blocked = {}, False, None

    def read_one(h):
        time.sleep(DELAY)
        s = fetch(f"{BASE}/products/{h}")
        return parse_product(h, s) if s else None

    try:
        handles = list_product_handles()
        if not handles:
            log("ERROR no products listed - site down or layout changed; state left unchanged")
            sys.exit(1)
        # Try a few pages first. If none shows stock, don't request the other ~100.
        for h in sorted(handles)[:3]:
            try:
                p = read_one(h)
            except StockHidden:
                hidden = True
                continue
            if p:
                new[h] = p
                hidden = False
                break
    except Blocked as e:
        if not dry:
            handle_blocked(str(e))
        return

    if hidden:
        if not dry:
            clear_blocked()
            set_stock_hidden(True)
        state = alert_new_pairs(old or {}, handles, dry)
        if not dry:
            json.dump(state, open(STATE_PATH, "w"), indent=1)
        return

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futures = {h: pool.submit(read_one, h) for h in handles if h not in new}
        for h, fut in futures.items():
            try:
                p = fut.result()
                if p:
                    new[h] = p
            except Blocked as e:  # stop asking for more pages once the site pushes back
                blocked = blocked or str(e)
                for f in futures.values():
                    f.cancel()
            except CancelledError:
                pass
            except Exception as e:
                log(f"WARN {h}: {e!r}")

    if not new:
        if blocked and not dry:
            handle_blocked(blocked)
            return
        log("ERROR no products read - site down or layout changed; state left unchanged")
        sys.exit(1)
    if blocked:
        log(f"WARN {blocked} - only {len(new)} of {len(handles)} products read")
    elif not dry:
        clear_blocked()
    if not dry:
        set_stock_hidden(False)

    if old is None:
        json.dump(new, open(STATE_PATH, "w"), indent=1)
        log(f"Baseline saved: {len(new)} products. Alerts start from the next check.")
        return

    events = detect_changes(old, new)
    # Listed but not read this time: keep the last known stock. No longer listed: treat as sold out,
    # so if it reappears later it counts as a restock rather than a new pair.
    merged = {h: p if h in handles else {**p, "sizes": {k: 0 for k in p["sizes"]}} for h, p in old.items()}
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
