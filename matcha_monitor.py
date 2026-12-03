"""Matcha stock monitor for Marukyu Koyamaen with LINE push notifications.

How it works:
  1. Fetch the matcha catalog page to get the product list.
  2. Fetch each product page and read the stock state of every size
     (variation). Marukyu Koyamaen only shows stock to logged-in members, so
     the cookie of your logged-in browser session is needed (MARUKYU_COOKIE).
  3. Push a LINE message (Messaging API) when a size goes from
     not-in-stock to in-stock.

Only the Python standard library is used.

Environment variables:
    LINE_CHANNEL_ACCESS_TOKEN  Messaging API channel access token (long-lived)
    LINE_TO                    Your LINE user ID (Uxxxxxxxx...). Not needed with
                               --broadcast (sends to every friend of the account)
    MARUKYU_COOKIE             "Cookie" header copied from your logged-in browser

Examples:
    python matcha_monitor.py --once --dry-run                 # check once, print only
    python matcha_monitor.py --keyword Wako --keyword Kinrin  # only watch these
    python matcha_monitor.py --interval 300                   # check every 5 minutes
    python matcha_monitor.py --product https://.../products/1141020c1  # watch one page
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin

DEFAULT_URL = "https://www.marukyu-koyamaen.co.jp/english/shop/products/catalog/matcha"
LINE_PUSH_URL = "https://api.line.me/v2/bot/message/push"
LINE_BROADCAST_URL = "https://api.line.me/v2/bot/message/broadcast"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

IN_STOCK = "in_stock"
OUT_OF_STOCK = "out_of_stock"
UNKNOWN = "unknown"

OUT_OF_STOCK_MARKERS = (
    "out of stock", "out-of-stock", "outofstock", "sold out", "soldout",
    "在庫切れ", "品切れ", "売り切れ", "unavailable",
)
IN_STOCK_MARKERS = (
    "add_to_cart", "add-to-cart", "add to cart", 'name="quantity"',
    "in stock", "in-stock", "instock", "カートに入れる",
)
LOGIN_REQUIRED_MARKER = "register and login</a> to shop"

# Chinese names shown next to the English product name (key: English name, lower case).
CHINESE_NAMES = {
    "unkaku": "雲鶴",
    "wako": "和光",
    "yugen": "又玄",
    "isuzu": "五十嵐",
    "aoarashi": "青嵐",
}
COUNTRY_NAMES = {"TW": "台灣"}


class BlockedError(RuntimeError):
    """The site returned a bot-protection page instead of real content."""


class ParseError(RuntimeError):
    """The page was fetched but the expected content could not be found."""


class LoginRequiredError(RuntimeError):
    """Product page is shown as a guest; stock is only visible when logged in."""


@dataclass(frozen=True)
class Product:
    name: str
    url: str


@dataclass(frozen=True)
class Variation:
    product: str
    url: str
    sku: str
    size: str
    status: str  # IN_STOCK / OUT_OF_STOCK / UNKNOWN

    @property
    def label(self) -> str:
        zh = CHINESE_NAMES.get(self.product.lower())
        name = f"{zh} {self.product}" if zh else self.product
        return f"{name} {self.size}".strip()


# --------------------------------------------------------------------------
# Catalog page: product list
# --------------------------------------------------------------------------

class _CatalogParser(HTMLParser):
    """Collects <li class="product ..."> cards: first link + heading text."""

    def __init__(self, base_url: str):
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.products: list[Product] = []
        self._depth = 0  # <li> nesting depth inside the current card
        self._href: str | None = None
        self._title_attr: str | None = None
        self._heading: list[str] = []
        self._in_heading = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if self._depth == 0:
            if tag == "li" and "product" in (attrs.get("class") or "").split():
                self._depth = 1
                self._href, self._title_attr, self._heading = None, None, []
            return
        if tag == "li":
            self._depth += 1
        elif tag == "a" and self._href is None and attrs.get("href"):
            self._href = urljoin(self.base_url, attrs["href"])
            self._title_attr = attrs.get("title")
        elif tag in ("h2", "h3", "h4"):
            self._in_heading = True

    def handle_endtag(self, tag):
        if self._depth == 0:
            return
        if tag in ("h2", "h3", "h4"):
            self._in_heading = False
        elif tag == "li":
            self._depth -= 1
            if self._depth == 0:
                name = " ".join(" ".join(self._heading).split()) or (self._title_attr or "").strip()
                if name and self._href:
                    self.products.append(Product(name=name, url=self._href))

    def handle_data(self, data):
        if self._depth and self._in_heading and data.strip():
            self._heading.append(data.strip())


def _check_blocked(html: str) -> None:
    head = html[:5000].lower()
    if "<title>just a moment" in head or "challenges.cloudflare.com" in head:
        raise BlockedError(
            "Cloudflare bot check page received. Run this from your own computer / "
            "home network, and try a longer --interval."
        )


def parse_catalog(html: str, base_url: str = DEFAULT_URL) -> list[Product]:
    _check_blocked(html)
    parser = _CatalogParser(base_url)
    parser.feed(html)
    parser.close()
    seen, products = set(), []
    for p in parser.products:
        if p.url not in seen:
            seen.add(p.url)
            products.append(p)
    if not products:
        raise ParseError("No products found on the catalog page; the site layout may have changed.")
    return products


# --------------------------------------------------------------------------
# Product page: per-size stock
# --------------------------------------------------------------------------

_ROW_START = re.compile(r'<div class="product-form-row[^"]*"[^>]*data-variation_id="(\d+)"')
_ROW_END = re.compile(r'</form>|<input type="hidden"|<label class="woocs_auto_switcher|<div class="product-labelings')
# Logged-in markup (confirmed Dec 2026): <p class="stock in-stock"> / <p class="stock out-of-stock">
_STOCK_CLASS = re.compile(r'class="stock (in-stock|out-of-stock|available-on-backorder)"')
_SKU = re.compile(r'pa-sku"><dt>[^<]*</dt><dd>([^<]+)</dd>')
_SIZE = re.compile(r'pa-size"><dt>[^<]*</dt><dd>([^<]+)</dd>')
_PRICE_SPAN = re.compile(r'<span class="woocs_price_code.*?</span></span>', re.S)


_TITLE = re.compile(r"<title>(.*?)</title>", re.S | re.I)
_SHIP_SELECT = re.compile(r'<select[^>]*name="calc_shipping_country"[^>]*>(.*?)</select>', re.S)
_OPTION = re.compile(r'<option value="([^"]*)"[^>]*>([^<]*)</option>')
# Extra name matches, in case the option's code isn't the usual ISO code.
COUNTRY_NAME_HINTS = {"TW": ("taiwan",)}


def ships_to(countries: dict[str, str], country: str) -> bool:
    """True if the dropdown offers this country, by code or (for TW) by name."""
    if country in countries:
        return True
    hints = COUNTRY_NAME_HINTS.get(country, ())
    return any(h in name.lower() for name in countries.values() for h in hints)


def parse_ship_countries(html: str) -> dict[str, str] | None:
    """Countries in the 'Calculate Shipping & Handling Fee' dropdown ({code: name}).

    The shop opens and closes destinations over time, so this tells whether it
    currently ships to e.g. Taiwan (TW). None when the dropdown isn't on the page.
    """
    m = _SHIP_SELECT.search(html)
    if not m:
        return None
    return {code: unescape(name).strip() for code, name in _OPTION.findall(m.group(1))
            if code != "default"}


def page_title(html: str) -> str:
    """Product name from a page title like 'Unkaku | Matcha | Marukyu Koyamaen Online Shop'."""
    m = _TITLE.search(html)
    return unescape(m.group(1)).split("|")[0].strip() if m else ""


def detect_stock(fragment: str) -> str:
    """Classify an HTML fragment of one size row."""
    explicit = _STOCK_CLASS.search(fragment)
    if explicit:
        return IN_STOCK if explicit.group(1) == "in-stock" else OUT_OF_STOCK
    text = _PRICE_SPAN.sub("", fragment).lower()
    if any(m in text for m in OUT_OF_STOCK_MARKERS):
        return OUT_OF_STOCK
    if re.search(r"<button[^>]*\bdisabled\b", text):
        return OUT_OF_STOCK
    if any(m in text for m in IN_STOCK_MARKERS):
        return IN_STOCK
    return UNKNOWN


def parse_product_page(html: str, product: Product) -> list[Variation]:
    _check_blocked(html)
    if LOGIN_REQUIRED_MARKER in html:
        raise LoginRequiredError(
            "Product page shows 'You must register and login to shop' -> stock is hidden. "
            "Set MARUKYU_COOKIE to the cookie of your logged-in browser (it may have expired)."
        )

    starts = list(_ROW_START.finditer(html))
    if not starts:
        # Simple (non-variable) product: treat the whole page as one row.
        sku = product.url.rstrip("/").rsplit("/", 1)[-1]
        return [Variation(product.name, product.url, sku, "", detect_stock(html))]

    end_match = _ROW_END.search(html, starts[-1].end())
    page_end = end_match.start() if end_match else len(html)
    variations = []
    for i, m in enumerate(starts):
        seg_end = starts[i + 1].start() if i + 1 < len(starts) else page_end
        seg = html[m.start():seg_end]
        sku = _SKU.search(seg)
        size = _SIZE.search(seg)
        variations.append(Variation(
            product=product.name,
            url=product.url,
            sku=unescape(sku.group(1)).strip() if sku else m.group(1),
            size=unescape(size.group(1)).strip() if size else "",
            status=detect_stock(seg),
        ))
    return variations


# --------------------------------------------------------------------------
# Fetching, state, notifications
# --------------------------------------------------------------------------

def fetch(url: str, cookie: str | None = None, timeout: int = 30) -> str:
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Language": "en-US,en;q=0.9",
    }
    if cookie:
        headers["Cookie"] = cookie
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            charset = resp.headers.get_content_charset() or "utf-8"
            return resp.read().decode(charset, errors="replace")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        if exc.code in (403, 429, 503) and "just a moment" in body.lower():
            raise BlockedError(
                f"HTTP {exc.code}: blocked by Cloudflare bot check. Run this from your own "
                "computer / home network, and try a longer --interval."
            ) from exc
        raise


def load_state(path: Path) -> dict[str, str]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_state(path: Path, variations: list[Variation], previous: dict[str, str],
               extra: dict[str, str] | None = None) -> None:
    data = dict(previous)  # keep entries for products not checked this round
    data.update({v.sku: v.status for v in variations})
    data.update(extra or {})
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def find_restocked(
    variations: list[Variation], previous: dict[str, str], notify_first_run: bool = True
) -> list[Variation]:
    """Sizes in stock now that were not in stock last time."""
    if not previous and not notify_first_run:
        return []
    return [v for v in variations if v.status == IN_STOCK and previous.get(v.sku) != IN_STOCK]


def filter_products(products: list[Product], keywords: list[str]) -> list[Product]:
    if not keywords:
        return products
    kws = [k.lower() for k in keywords]
    return [p for p in products if any(k in p.name.lower() for k in kws)]


def ship_line(country: str, ships: bool | None) -> str:
    name = COUNTRY_NAMES.get(country, country)
    if ships is None:
        return f"🚚 寄送{name}：無法確認"
    return f"🚚 寄送{name}：{'✅ 目前可以寄送' if ships else '❌ 目前不開放'}"


def _item_lines(items: list[Variation]) -> list[str]:
    lines, last_url = [], None
    for v in items:
        lines.append(f"・{v.label}")
        if v.url != last_url:
            lines.append(f"  {v.url}")
            last_url = v.url
    return lines


def build_message(restocked: list[Variation], country: str | None = None,
                  ships: bool | None = None, ship_opened: bool = False,
                  in_stock: list[Variation] | None = None) -> str:
    if ship_opened:
        # Shipping just opened: everything in stock right now is buyable.
        name = COUNTRY_NAMES.get(country or "", country)
        lines = [f"🚚 丸久小山園現在開放寄送{name}了！", "🍵 目前有貨，快去購買："]
        lines.extend(_item_lines(in_stock or restocked))
    else:
        lines = ["🍵 抹茶到貨通知！快去購買："]
        lines.extend(_item_lines(restocked))
        if country:
            lines.append(ship_line(country, ships))
    return "\n".join(lines)[:4900]  # LINE text message limit is 5000 chars


def decide_notification(restocked: list[Variation], in_stock: list[Variation],
                        ships: bool | None, ship_opened: bool,
                        require_shipping: bool) -> tuple[bool, str]:
    """Whether to send a LINE message this round, and why (for the log).

    With require_shipping, alerts only go out when the items can actually be
    shipped: a restock while shipping is closed stays silent, and is announced
    once shipping opens (the in-stock list is sent then). If the dropdown can't
    be read (ships is None) restocks are still sent, so nothing is missed.
    """
    if ship_opened:
        if in_stock:
            return True, "shipping opened with items in stock"
        return False, "shipping opened, but nothing is in stock"
    if not restocked:
        return False, ""
    if require_shipping and ships is False:
        return False, "restock found, but shipping is closed -> waiting for it to open"
    return True, "restock"


def send_line_push(token: str, to: str | None, text: str, timeout: int = 15) -> None:
    """Push to one user, or broadcast to every friend of the account when to is None."""
    body: dict = {"messages": [{"type": "text", "text": text}]}
    if to:
        body["to"] = to
    payload = json.dumps(body).encode()
    req = urllib.request.Request(
        LINE_PUSH_URL if to else LINE_BROADCAST_URL,
        data=payload,
        method="POST",
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"LINE push failed: HTTP {exc.code} {detail}") from exc


# --------------------------------------------------------------------------
# Main loop
# --------------------------------------------------------------------------

STATUS_LABEL = {IN_STOCK: "✅ 有貨", OUT_OF_STOCK: "❌ 缺貨", UNKNOWN: "❔ 未知"}


def log(msg: str) -> None:
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


def check_once(args, token: str | None, to: str | None, cookie: str | None,
               sleep=time.sleep) -> list[Variation]:
    product_urls = getattr(args, "product", None) or []
    if product_urls:
        # Watch the given product pages directly; names come from each page's <title>.
        products = [Product(name="", url=u) for u in product_urls]
    else:
        products = filter_products(parse_catalog(fetch(args.url, cookie), args.url), args.keyword)
    log(f"{len(products)} product(s) to check")

    country = (getattr(args, "country", "TW") or "").upper() or None
    ship_countries: dict[str, str] | None = None
    variations: list[Variation] = []
    for i, product in enumerate(products):
        if i:
            sleep(args.delay)  # be polite: one product page every few seconds
        html = fetch(product.url, cookie)
        if not product.name:
            product = Product(name=page_title(html) or product.url, url=product.url)
        variations.extend(parse_product_page(html, product))
        if ship_countries is None:
            ship_countries = parse_ship_countries(html)

    for v in variations:
        log(f"  {STATUS_LABEL[v.status]}  {v.label}  ({v.sku})")
    ships = None if ship_countries is None or not country else ships_to(ship_countries, country)
    if country:
        log("  " + ship_line(country, ships))
    if variations and all(v.status == UNKNOWN for v in variations):
        log("WARNING: no stock markers recognised on any product page; "
            "the site layout may differ from what this script expects.")

    state_path = Path(args.state)
    previous = load_state(state_path)
    restocked = find_restocked(variations, previous, notify_first_run=not args.quiet_first_run)
    ship_key = f"__ships_to_{country}" if country else None
    ship_opened = bool(
        ships and ship_key and previous.get(ship_key) != "yes"
        and (previous or not args.quiet_first_run)
    )
    in_stock = [v for v in variations if v.status == IN_STOCK]
    notify, reason = decide_notification(
        restocked, in_stock, ships, ship_opened,
        require_shipping=bool(country) and not getattr(args, "notify_without_shipping", False),
    )
    if reason and not notify:
        log(f"No LINE message: {reason}")
    if notify:
        message = build_message(restocked, country, ships, ship_opened, in_stock)
        if args.dry_run or not (token and (to or args.broadcast)):
            log("Would notify:\n" + message)
        else:
            send_line_push(token, None if args.broadcast else to, message)
            target = "all friends" if args.broadcast else "you"
            log(f"LINE notification sent to {target}")
    extra = {ship_key: "yes" if ships else "no"} if ship_key and ships is not None else None
    save_state(state_path, variations, previous, extra)
    return variations


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Marukyu Koyamaen matcha stock monitor")
    ap.add_argument("--url", default=DEFAULT_URL, help="catalog page to watch")
    ap.add_argument("--interval", type=int, default=300, help="seconds between checks (default 300)")
    ap.add_argument("--delay", type=float, default=3.0, help="seconds between product pages (default 3)")
    ap.add_argument("--once", action="store_true", help="check once and exit")
    ap.add_argument("--product", action="append", default=[], metavar="URL",
                    help="watch this product page directly (repeatable); skips the catalog")
    ap.add_argument("--keyword", action="append", default=[],
                    help="only watch products whose name contains this (repeatable)")
    ap.add_argument("--state", default="matcha_state.json", help="file that remembers last stock status")
    ap.add_argument("--dry-run", action="store_true", help="print instead of sending LINE messages")
    ap.add_argument("--broadcast", action="store_true",
                    help="send restock alerts to every friend of the LINE official account")
    ap.add_argument("--country", default="TW",
                    help="2-letter code of your shipping country to watch in the shipping "
                         "dropdown (default TW = Taiwan); '' to disable")
    ap.add_argument("--notify-without-shipping", action="store_true",
                    help="also send restock alerts while the shop doesn't ship to --country")
    ap.add_argument("--quiet-first-run", action="store_true",
                    help="don't notify for items already in stock on the first run")
    args = ap.parse_args(argv)

    token = os.environ.get("LINE_CHANNEL_ACCESS_TOKEN")
    to = os.environ.get("LINE_TO")
    cookie = os.environ.get("MARUKYU_COOKIE")
    if not args.dry_run and not (token and (to or args.broadcast)):
        log("LINE_CHANNEL_ACCESS_TOKEN / LINE_TO not set -> running in dry-run mode")
    if args.broadcast:
        log("Broadcast mode: alerts go to every friend (each friend counts toward the monthly quota)")
    if not cookie:
        log("MARUKYU_COOKIE not set -> stock is hidden for guests, checks will fail")
    if args.interval < 120:
        log("Interval below 120s is not allowed (be polite to the shop); using 120s")
        args.interval = 120

    login_warned = False
    while True:
        try:
            check_once(args, token, to, cookie)
        except LoginRequiredError as exc:
            log(f"WARNING: {exc}")
            # Only the owner (LINE_TO) is told about an expired login, never all friends.
            if not login_warned and token and to and not args.dry_run:
                send_line_push(token, to, "⚠️ 抹茶監控：丸久小山園登入已失效，請更新 MARUKYU_COOKIE")
                login_warned = True
        except (BlockedError, ParseError) as exc:
            log(f"WARNING: {exc}")
        except Exception as exc:  # keep the monitor alive on network errors
            log(f"ERROR: {type(exc).__name__}: {exc}")
        if args.once:
            return 0
        time.sleep(args.interval + random.randint(0, 60))


if __name__ == "__main__":
    sys.exit(main())
