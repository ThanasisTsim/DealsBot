import os
import re
import sys
import json
import time
import logging
import unicodedata
import xml.etree.ElementTree as ET
from html import escape
from dataclasses import dataclass
from typing import Optional, List, Tuple, Dict, Any
from datetime import datetime, timezone, timedelta

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from bs4 import BeautifulSoup
from dotenv import load_dotenv

try:
    from zoneinfo import ZoneInfo
    ATHENS_TZ = ZoneInfo("Europe/Athens")
except Exception:
    ATHENS_TZ = timezone(timedelta(hours=2))

load_dotenv()

# ==============================================================================
# 1. ΡΥΘΜΙΣΕΙΣ BOT & ΑΥΣΤΗΡΟ ΟΡΙΟ ΚΕΦΑΛΑΙΟΥ
# ==============================================================================
BOT_TOKEN = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
CHAT_ID = (os.getenv("TELEGRAM_CHAT_ID") or "").strip()

STATE_FILE = "seen_deals.json"
MAX_SEEN_ITEMS = 3000          # Πόσα παλιά links κρατάει στη μνήμη
MAX_ALERTS_FIRST_RUN = 3       # Όριο ειδοποιήσεων στο πρώτο τρέξιμο (anti-spam)

# Αυστηρό όριο αγοράς σε ευρώ.
# Αν θέλεις να χωράνε ΚΑΙ τα ~3€ BOX NOW μέσα στα 10€, άλλαξέ το σε 7.0.
MAX_BUDGET_EUR = 10.0

# Καθημερινό μήνυμα επιβεβαίωσης ότι το bot τρέχει στο cloud (09:00+ ώρα Ελλάδας)
ENABLE_DAILY_HEARTBEAT = True
HEARTBEAT_HOUR_ATHENS = 9

# Ενεργές πηγές RSS / Atom (μπορείς να προσθέσεις όσες θέλεις στην ίδια μορφή)
RSS_FEEDS: List[Tuple[str, str]] = [
    (
        "Insomnia Προσφορές",
        "https://www.insomnia.gr/forums/forum/56-%CF%80%CF%81%CE%BF%CF%83%CF%86%CE%BF%CF%81%CE%AD%CF%82.xml/",
    ),
]

# Λέξεις που αποκλείουν αυτόματα μια αγγελία (αγνοεί τόνους & κεφαλαία)
BLACKLIST_WORDS = [
    "σπασμενο", "χαλασμενο", "ανταλλακτικα", "δεν αναβει", "δεν δουλευει",
    "προβλημα", "ελαττωμα", "broken", "damaged", "for parts", "box only",
    "μονο κουτι", "κενο κουτι", "ζητειται", "αγοραζω", "ανταλλαγη",
    "θηκη", "καλωδιο", "τζαμακι", "αυτοκολλητο", "καλυμμα", "ανταπτορας",
    "case", "cover", "screen protector", "skin", "grip", "sticker", "cable",
    "tempered glass", "φορτιστης σκετος"
]

# Watchlist κατηγοριών με ρεαλιστικές τιμές μεταπώλησης & έτοιμη στρατηγική πώλησης
WATCHLIST: List[Dict[str, Any]] = [
    {
        "name": "Παιχνίδια PS4 / PS5 / Switch",
        "keywords": [
            "ps5", "ps4", "nintendo switch", "switch", "dualsense",
            "ea fc", "fifa", "zelda", "mario", "pokemon", "god of war",
            "spider-man", "spiderman", "gta", "elden ring", "gran turismo",
            "cyberpunk", "last of us", "hogwarts"
        ],
        "est_resale_eur": 22.0,
        "fees_and_ship_eur": 3.0,
        "min_net_profit_eur": 7.0,
        "min_price_eur": 2.0,
        "sell_channel": "Vendora (BOX NOW Μικρό Δέμα) + Insomnia",
        "sell_tip": "Βάλε τιμή 2€ κάτω από τον φθηνότερο ανταγωνιστή για πώληση εντός 24–48 ωρών."
    },
    {
        "name": "Συλλεκτικές Κάρτες (TCG)",
        "keywords": [
            "yu-gi-oh", "yugioh", "pokemon", "booster", "tin", "panini",
            "topps", "magic the gathering", "one piece tcg", "καρτες"
        ],
        "est_resale_eur": 20.0,
        "fees_and_ship_eur": 2.0,
        "min_net_profit_eur": 6.0,
        "min_price_eur": 2.0,
        "sell_channel": "Vendora (Συλλεκτικά) ή Cardmarket",
        "sell_tip": "Φωτογράφισε καθαρά μπροστά-πίσω σε λευκό φόντο και στείλε σε sleeve με BOX NOW."
    },
    {
        "name": "Smart Home & Μικρά Tech",
        "keywords": [
            "tapo", "smart plug", "xiaomi", "powerbank", "power bank",
            "microsd", "sd card", "ssd", "nvme", "ποντικι", "logitech",
            "razer", "hyperx", "earbuds", "ακουστικα", "govee"
        ],
        "est_resale_eur": 18.0,
        "fees_and_ship_eur": 3.0,
        "min_net_profit_eur": 5.0,
        "min_price_eur": 2.0,
        "sell_channel": "Insomnia Αγγελίες + Facebook Marketplace",
        "sell_tip": "Αν είναι σφραγισμένο στο κουτί του, γράψε «Σφραγισμένο - Καινούργιο» στην αρχή του τίτλου."
    },
    {
        "name": "Manga / Comics / Συλλεκτικά",
        "keywords": [
            "manga", "comic", "κομικ", "funko", "lego", "βιβλιο"
        ],
        "est_resale_eur": 15.0,
        "fees_and_ship_eur": 2.5,
        "min_net_profit_eur": 5.0,
        "min_price_eur": 1.0,
        "sell_channel": "Vendora (Βιβλία / Κόμικς / Συλλεκτικά)",
        "sell_tip": "Ενεργοποίησε Vendora Wallet + BOX NOW — φεύγουν γρήγορα χωρίς παζάρια."
    },
]

# Radar για γενικές δυνατές εκπτώσεις / λάθη τιμής εντός budget
HOT_DEAL_KEYWORDS = [
    "-50%", "-60%", "-70%", "-80%", "-40%",
    "λαθος τιμης", "price error", "cyber monday", "black friday", "δωρεαν"
]

# ==============================================================================
# 2. LOGGING & HTTP SESSION (ΜΕ ΑΥΤΟΜΑΤΑ RETRIES)
# ==============================================================================
logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("DealsBot")


def create_http_session() -> requests.Session:
    session = requests.Session()
    retry = Retry(
        total=3,
        backoff_factor=1.5,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET", "POST"],
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) DealsWatcher/4.0",
        "Accept": "application/rss+xml, application/xml, text/xml, */*",
    })
    return session


# ==============================================================================
# 3. ΚΑΝΟΝΙΚΟΠΟΙΗΣΗ ΕΛΛΗΝΙΚΩΝ & ΕΞΥΠΝΗ ΕΞΑΓΩΓΗ ΤΙΜΩΝ
# ==============================================================================
def normalize_text(text: str) -> str:
    """Αφαιρεί τόνους/διαλυτικά, μετατρέπει σε πεζά και ενοποιεί το τελικό 'ς'."""
    if not text:
        return ""
    decomposed = unicodedata.normalize("NFD", text.lower())
    without_accents = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return without_accents.replace("ς", "σ")


def keyword_in_text(norm_text: str, keyword: str) -> bool:
    """Έλεγχος λέξης-κλειδιού με όρια λέξης (π.χ. το 'tin' δεν πιάνει το 'testing')."""
    kw_norm = normalize_text(keyword)
    if kw_norm.startswith("-"):  # π.χ. "-50%"
        return kw_norm in norm_text
    return bool(re.search(rf"(?<!\w){re.escape(kw_norm)}(?!\w)", norm_text))


NOISE_BEFORE_RE = re.compile(
    r"(?:μεταφορικ\w*|εξοδα\s+αποστολ\w*|αποστολ\w*|box\s*now|κουπον\w*|εκπτωσ\w*|δωροεπιταγ\w*|cashback|shipping|delivery)\s*(?:μονο|απο|[:\-])?\s*$"
)
NOISE_AFTER_RE = re.compile(
    r"^\s*(?:σε\s+|για\s+)?(?:μεταφορικ\w*|εξοδα\s+αποστολ\w*|αποστολ\w*|box\s*now|εκπτωσ\w*|δωροεπιταγ\w*|cashback|shipping|delivery)"
)
NUM_PATTERN = r"(?:\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?|\d+(?:[.,]\d{1,2})?)"
PRICE_PATTERNS = [
    re.compile(rf"(?P<prefix>(?:απο|αντι|αρχικη|τιμη\s+skroutz|skroutz)\s*)?(?P<num>{NUM_PATTERN})\s*(?:€|eur\b|ευρω\b)"),
    re.compile(rf"(?P<prefix>(?:απο|αντι|αρχικη)\s*)?(?:€|eur\b)\s*(?P<num>{NUM_PATTERN})(?!\d)"),
]


def extract_prices_eur(text: str) -> Tuple[Optional[float], Optional[float]]:
    """
    Επιστρέφει (τρέχουσα_τιμή, αρχική_τιμή_ή_Skroutz).
    - Διαβάζει σωστά χιλιάδες (1.200€ -> 1200.0, ΟΧΙ 1.20€).
    - Αγνοεί τιμές μεταφορικών & κουπονιών (π.χ. '+ 3€ μεταφορικά', 'κουπόνι 5€').
    - Διαχωρίζει 'από 29,90€ μόνο 8,50€' -> (8.5, 29.9).
    """
    norm = normalize_text(text)
    found: List[Tuple[float, bool, bool]] = []
    seen_spans: List[Tuple[int, int]] = []

    for pattern in PRICE_PATTERNS:
        for match in pattern.finditer(norm):
            if any(not (match.end() <= s or match.start() >= e) for s, e in seen_spans):
                continue
            seen_spans.append((match.start(), match.end()))

            raw_num = match.group("num")
            if re.fullmatch(r"\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?", raw_num):
                val = float(raw_num.replace(".", "").replace(",", "."))
            else:
                val = float(raw_num.replace(",", "."))

            if val <= 0:
                continue

            before_slice = norm[max(0, match.start() - 35):match.start()]
            after_slice = norm[match.end():min(len(norm), match.end() + 35)]
            is_noise = bool(NOISE_BEFORE_RE.search(before_slice) or NOISE_AFTER_RE.search(after_slice))
            is_original = bool(match.group("prefix"))
            found.append((val, is_original, is_noise))

    clean = [x for x in found if not x[2]]
    if not clean:
        return None, None

    original_prices = [v for v, is_orig, _ in clean if is_orig]
    deal_candidates = [v for v, is_orig, _ in clean if not is_orig]

    if deal_candidates:
        current_price = min(deal_candidates)
        higher_candidates = [v for v in deal_candidates if v > current_price]
        orig_price = max(original_prices + higher_candidates) if (original_prices or higher_candidates) else None
    else:
        current_price = min(original_prices)
        orig_price = max(original_prices) if len(original_prices) > 1 else None

    return current_price, orig_price


def clean_product_title(raw_title: str) -> str:
    """Καθαρίζει τον τίτλο από τιμές, εκπτώσεις και περιττά σύμβολα για έτοιμη αγγελία."""
    cleaned = re.sub(r"\[.*?\]|\(.*?\)", "", raw_title)
    cleaned = re.sub(r"\d+(?:[.,]\d{1,2})?\s*(?:€|eur|ευρω|ευρώ|%)", "", cleaned, flags=re.IGNORECASE)
    noise_words = [
        "προσφορα", "προσφορά", "εκπτωση", "έκπτωση", "λαθος τιμης", "λάθος τιμής",
        "δωρεαν", "δωρεάν", "απο", "από", "μονο", "μόνο", "τρεξτε", "τρέξτε", "hot",
        "box now", "μεταφορικα", "μεταφορικά"
    ]
    for word in noise_words:
        cleaned = re.sub(rf"(?<!\w){re.escape(word)}(?!\w)", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" -–|:;,./!+")
    return cleaned if len(cleaned) >= 4 else raw_title.strip()


# ==============================================================================
# 4. ΑΞΙΟΛΟΓΗΣΗ ΕΥΚΑΙΡΙΑΣ & ΥΠΟΛΟΓΙΣΜΟΣ ΜΕΤΑΠΩΛΗΣΗΣ
# ==============================================================================
@dataclass
class DealAlert:
    alert_type: str             # "ARBITRAGE" | "HOT_DEAL"
    category: str
    title: str
    clean_title: str
    buy_price: Optional[float]
    original_price: Optional[float]
    quick_resale: Optional[float]
    net_profit: Optional[float]
    roi_pct: Optional[float]
    sell_channel: str
    sell_tip: str
    link: str
    source: str


def evaluate_listing(
    title: str,
    description: str,
    link: str,
    source_name: str,
) -> Optional[DealAlert]:
    full_raw = f"{title} {description}"
    norm_full = normalize_text(full_raw)

    # 1. Αποκλεισμός παγίδων (χαλασμένα, θήκες, ζητήσεις)
    if any(keyword_in_text(norm_full, bad) for bad in BLACKLIST_WORDS):
        return None

    # 2. Εξαγωγή τιμής (πρώτα από τίτλο, αν δεν βρεθεί, από τίτλο + αρχή περιγραφής)
    buy_price, orig_price = extract_prices_eur(title)
    if buy_price is None:
        buy_price, orig_price = extract_prices_eur(f"{title} {description[:300]}")

    # Σκληρό φίλτρο κεφαλαίου
    if buy_price is not None and buy_price > MAX_BUDGET_EUR:
        return None

    clean_title = clean_product_title(title)

    # 3. Έλεγχος Watchlist (με δυναμικό υπολογισμό ρεαλιστικής μεταπώλησης)
    for item in WATCHLIST:
        if any(keyword_in_text(norm_full, kw) for kw in item["keywords"]):
            if buy_price is not None and buy_price >= item["min_price_eur"]:
                est_resale = float(item["est_resale_eur"])
                if orig_price is not None and orig_price > buy_price:
                    dynamic_resale = round(orig_price * 0.75)
                    est_resale = max(buy_price + item["fees_and_ship_eur"], min(est_resale, dynamic_resale))

                net_profit = est_resale - buy_price - float(item["fees_and_ship_eur"])
                roi_pct = (net_profit / buy_price) * 100.0

                if net_profit >= float(item["min_net_profit_eur"]):
                    return DealAlert(
                        alert_type="ARBITRAGE",
                        category=item["name"],
                        title=title,
                        clean_title=clean_title,
                        buy_price=buy_price,
                        original_price=orig_price,
                        quick_resale=est_resale,
                        net_profit=net_profit,
                        roi_pct=roi_pct,
                        sell_channel=item["sell_channel"],
                        sell_tip=item["sell_tip"],
                        link=link,
                        source=source_name,
                    )

    # 4. Έλεγχος Radar (δυνατές εκπτώσεις / λάθη τιμής / δωρεάν εντός budget)
    is_free = keyword_in_text(norm_full, "δωρεαν")
    if any(keyword_in_text(norm_full, hot) for hot in HOT_DEAL_KEYWORDS):
        if is_free or (buy_price is not None and buy_price <= MAX_BUDGET_EUR):
            suggested_resale = None
            if orig_price and (buy_price is None or orig_price > buy_price):
                suggested_resale = float(round(orig_price * 0.70))
            return DealAlert(
                alert_type="HOT_DEAL",
                category="Γενική Ευκαιρία / Έκπτωση",
                title=title,
                clean_title=clean_title,
                buy_price=0.0 if (is_free and buy_price is None) else buy_price,
                original_price=orig_price,
                quick_resale=suggested_resale,
                net_profit=None,
                roi_pct=None,
                sell_channel="Vendora (BOX NOW) ή Insomnia Αγγελίες",
                sell_tip="Έλεγξε την κατώτερη τιμή Skroutz πριν αγοράσεις και βάλε 15–20% χαμηλότερα.",
                link=link,
                source=source_name,
            )

    return None


# ==============================================================================
# 5. ΜΟΡΦΟΠΟΙΗΣΗ & ΑΠΟΣΤΟΛΗ TELEGRAM (1-TAP RESALE KIT)
# ==============================================================================
def format_telegram_alert(deal: DealAlert) -> str:
    safe_title = escape(deal.title)
    safe_clean = escape(deal.clean_title)
    safe_channel = escape(deal.sell_channel)
    safe_tip = escape(deal.sell_tip)

    if deal.alert_type == "ARBITRAGE":
        resale_int = int(round(deal.quick_resale or 0))
        orig_line = f" (Αρχική: ~{deal.original_price:.2f}€)" if deal.original_price else ""
        ad_body = escape(
            f"{deal.clean_title}\n"
            f"Σε άριστη κατάσταση. Τιμή: {resale_int}€.\n"
            f"Άμεση αποστολή πανελλαδικά με BOX NOW ή συνάντηση."
        )
        return (
            f"🔥 <b>ΕΥΚΑΙΡΙΑ ARBITRAGE ({escape(deal.category)})</b>\n\n"
            f"📌 <b>Αγγελία:</b> {safe_title}\n"
            f"💵 <b>Αγορά:</b> {deal.buy_price:.2f}€{orig_line}\n"
            f"🏷️ <b>Τιμή Γρήγορης Πώλησης:</b> {resale_int}€\n"
            f"💰 <b>Εκτ. Καθαρό Κέρδος:</b> +{deal.net_profit:.2f}€ ({deal.roi_pct:.0f}% ROI)\n\n"
            f"🚀 <b>ΜΕΘΟΔΟΣ ΑΜΕΣΗΣ ΠΩΛΗΣΗΣ:</b>\n"
            f"• <b>Κανάλι:</b> {safe_channel}\n"
            f"• <b>Στρατηγική:</b> {safe_tip}\n\n"
            f"📋 <i>Πάτησε για αντιγραφή Τίτλου:</i>\n"
            f"<code>{safe_clean}</code>\n\n"
            f"📝 <i>Πάτησε για αντιγραφή Περιγραφής:</i>\n"
            f"<code>{ad_body}</code>"
        )

    price_txt = (
        "Δωρεάν (0€)"
        if deal.buy_price == 0.0
        else (f"{deal.buy_price:.2f}€" if deal.buy_price is not None else "Δες το link")
    )
    resale_hint = f"\n🏷️ <b>Προτεινόμενη Πώληση:</b> ~{int(deal.quick_resale)}€" if deal.quick_resale else ""
    ad_body = escape(
        f"{deal.clean_title}\n"
        f"Καινούργιο / Άριστη κατάσταση. Άμεση αποστολή με BOX NOW."
    )
    return (
        f"⚡ <b>HOT DEAL ≤ {int(MAX_BUDGET_EUR)}€</b>\n\n"
        f"📌 {safe_title}\n"
        f"💵 <b>Τιμή:</b> {price_txt}{resale_hint}\n"
        f"🚀 <b>Κανάλι Πώλησης:</b> {safe_channel}\n"
        f"💡 <i>{safe_tip}</i>\n\n"
        f"📋 <i>Έτοιμο κείμενο αγγελίας (πάτα για αντιγραφή):</i>\n"
        f"<code>{ad_body}</code>"
    )


def send_telegram(session: requests.Session, message: str, buy_url: Optional[str] = None) -> bool:
    if not BOT_TOKEN or not CHAT_ID:
        logger.error("Λείπει το TELEGRAM_BOT_TOKEN ή το TELEGRAM_CHAT_ID.")
        return False

    api_url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    payload: Dict[str, Any] = {
        "chat_id": CHAT_ID,
        "text": message[:4000],  # Προστασία ορίου Telegram (4096 chars)
        "parse_mode": "HTML",
        "disable_web_page_preview": False,
    }
    if buy_url:
        payload["reply_markup"] = {
            "inline_keyboard": [
                [{"text": "🛒 1. Αγορά Προσφοράς Τώρα", "url": buy_url}],
                [
                    {"text": "🏷️ 2. Πώληση Vendora", "url": "https://vendora.gr"},
                    {"text": "📢 3. Πώληση Insomnia", "url": "https://www.insomnia.gr/classifieds/"},
                ],
            ]
        }

    resp = session.post(api_url, json=payload, timeout=15)
    resp.raise_for_status()
    data = resp.json()
    if not data.get("ok"):
        raise RuntimeError(f"Telegram API error: {data}")
    return True


# ==============================================================================
# 6. ΑΠΟΘΗΚΕΥΣΗ ΜΝΗΜΗΣ (seen_deals.json) & ΠΑΡΑΣΚΗΝΙΑΚΟΣ ΕΛΕΓΧΟΣ (HEARTBEAT)
# ==============================================================================
def load_state() -> Dict[str, Any]:
    default_state = {
        "seen": [],
        "last_heartbeat_date": "",
        "total_runs": 0,
        "total_alerts": 0,
    }
    if not os.path.exists(STATE_FILE):
        return default_state

    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
        # Συμβατότητα με την παλιά μορφή (απλή λίστα links)
        if isinstance(raw, list):
            default_state["seen"] = raw
            return default_state
        if isinstance(raw, dict):
            default_state.update(raw)
            return default_state
    except Exception as exc:
        logger.warning("Αδυναμία ανάγνωσης %s (%s). Ξεκινάω με καθαρή μνήμη.", STATE_FILE, exc)
    return default_state


def save_state(state: Dict[str, Any]) -> None:
    state["seen"] = state["seen"][-MAX_SEEN_ITEMS:]
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)


def parse_feed_entries(xml_bytes: bytes) -> List[Tuple[str, str, str]]:
    """Υποστηρίζει τόσο RSS (<item>) όσο και Atom (<entry>) feeds."""
    root = ET.fromstring(xml_bytes)
    entries: List[Tuple[str, str, str]] = []

    # RSS 2.0
    for item in root.findall(".//item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        raw_desc = item.findtext("description") or ""
        desc = BeautifulSoup(raw_desc, "html.parser").get_text(" ", strip=True)
        if link:
            entries.append((title, desc, link))

    # Atom fallback
    if not entries:
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        for entry in root.findall(".//atom:entry", ns):
            title = (entry.findtext("atom:title", default="", namespaces=ns) or "").strip()
            link_el = entry.find("atom:link", ns)
            link = (link_el.attrib.get("href", "") if link_el is not None else "").strip()
            raw_desc = (
                entry.findtext("atom:summary", default="", namespaces=ns)
                or entry.findtext("atom:content", default="", namespaces=ns)
            )
            desc = BeautifulSoup(raw_desc, "html.parser").get_text(" ", strip=True)
            if link:
                entries.append((title, desc, link))

    return entries


# ==============================================================================
# 7. ΚΥΡΙΑ ΕΚΤΕΛΕΣΗ (1 SCAN ΑΝΑ GITHUB ACTION)
# ==============================================================================
def run_once() -> None:
    session = create_http_session()
    state = load_state()
    seen_list: List[str] = state["seen"]
    seen_set = set(seen_list)
    is_first_run = len(seen_set) == 0

    new_alerts = 0
    total_checked = 0

    logger.info("Εκκίνηση ελέγχου (Όριο κεφαλαίου: %.2f€)...", MAX_BUDGET_EUR)

    for source_name, feed_url in RSS_FEEDS:
        try:
            resp = session.get(feed_url, timeout=20)
            resp.raise_for_status()
            entries = parse_feed_entries(resp.content)
            logger.info("Πηγή '%s': βρέθηκαν %d δημοσιεύσεις.", source_name, len(entries))

            for title, desc, link in entries:
                if link in seen_set:
                    continue

                seen_set.add(link)
                seen_list.append(link)
                total_checked += 1

                if is_first_run and new_alerts >= MAX_ALERTS_FIRST_RUN:
                    continue

                deal = evaluate_listing(title, desc, link, source_name)
                if deal:
                    send_telegram(session, format_telegram_alert(deal), buy_url=deal.link)
                    new_alerts += 1
                    logger.info("[ALERT] %s | %s", deal.alert_type, deal.title)
                    time.sleep(1.0)

        except Exception as exc:
            logger.error("Σφάλμα στην πηγή '%s': %s", source_name, exc)

    state["seen"] = seen_list
    state["total_runs"] = int(state.get("total_runs", 0)) + 1
    state["total_alerts"] = int(state.get("total_alerts", 0)) + new_alerts

    # Καθημερινό Heartbeat στις 09:00+ ώρα Ελλάδας (1 φορά την ημέρα)
    if ENABLE_DAILY_HEARTBEAT:
        now_athens = datetime.now(ATHENS_TZ)
        today_str = now_athens.strftime("%Y-%m-%d")
        if now_athens.hour >= HEARTBEAT_HOUR_ATHENS and state.get("last_heartbeat_date") != today_str:
            hb_msg = (
                f"✅ <b>Deals Bot — Καθημερινή Αναφορά ({today_str})</b>\n\n"
                f"• <b>Κατάσταση:</b> Ενεργό 24/7 στο Cloud\n"
                f"• <b>Όριο Αγοράς:</b> ≤ {MAX_BUDGET_EUR:.0f}€\n"
                f"• <b>Συνολικοί Έλεγχοι:</b> {state['total_runs']}\n"
                f"• <b>Συνολικές Ευκαιρίες:</b> {state['total_alerts']}\n"
                f"• <b>Νέες αγγελίες τώρα:</b> {total_checked}"
            )
            try:
                send_telegram(session, hb_msg)
                state["last_heartbeat_date"] = today_str
                logger.info("Στάλθηκε το καθημερινό Heartbeat.")
            except Exception as exc:
                logger.error("Αποτυχία αποστολής Heartbeat: %s", exc)

    save_state(state)
    logger.info("Ολοκληρώθηκε. Ελέγχθηκαν %d νέες δημοσιεύσεις | Ειδοποιήσεις: %d.", total_checked, new_alerts)


def run_test_mode() -> None:
    """Στέλνει ένα ρεαλιστικό δοκιμαστικό alert στο Telegram χωρίς να πειράξει το seen_deals.json."""
    session = create_http_session()
    sample = evaluate_listing(
        title="Παιχνίδι PS5 God of War Ragnarok από 29,90€ μόνο 8,50€ + 2€ Box Now",
        description="Σφραγισμένο σε άριστη κατάσταση, περιορισμένα τεμάχια.",
        link="https://www.insomnia.gr/forums/forum/56-%CF%80%CF%81%CE%BF%CF%83%CF%86%CE%BF%CF%81%CE%AD%CF%82/",
        source_name="TEST_MODE",
    )
    if sample:
        send_telegram(session, format_telegram_alert(sample), buy_url=sample.link)
        logger.info("Στάλθηκε δοκιμαστικό 1-Tap Resale Kit στο Telegram!")
    else:
        logger.warning("Η δοκιμαστική αγγελία δεν πέρασε τα φίλτρα.")


if __name__ == "__main__":
    if "--test" in sys.argv:
        run_test_mode()
    else:
        run_once()
