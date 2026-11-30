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
from urllib.parse import quote_plus
from concurrent.futures import ThreadPoolExecutor, as_completed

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


def get_env_float(name: str, default: float) -> float:
    raw = (os.getenv(name) or "").strip().replace(",", ".")
    try:
        return float(raw) if raw else default
    except ValueError:
        return default


def get_env_int(name: str, default: int) -> int:
    raw = (os.getenv(name) or "").strip()
    try:
        return int(raw) if raw else default
    except ValueError:
        return default


# ==============================================================================
# 1. ΔΥΝΑΜΙΚΕΣ ΡΥΘΜΙΣΕΙΣ (ΑΠΟ GITHUB SECRETS & REPOSITORY VARIABLES)
# ==============================================================================
BOT_TOKEN = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
CHAT_ID = (os.getenv("TELEGRAM_CHAT_ID") or "").strip()

# Προαιρετικό δωρεάν Gemini API Key (από aistudio.google.com) για AI φιλτράρισμα
GEMINI_API_KEY = (os.getenv("GEMINI_API_KEY") or "").strip()
GEMINI_MODEL = (os.getenv("GEMINI_MODEL") or "gemini-3.5-flash-lite").strip()
AI_MIN_SCORE = get_env_int("AI_MIN_SCORE", 7)  # Ειδοποίηση μόνο αν AI score >= 7/10

# Δυναμικό όριο κεφαλαίου (αλλάζει εύκολα από GitHub Variables χωρίς edit κώδικα)
MAX_BUDGET_EUR = get_env_float("MAX_BUDGET_EUR", 10.0)

STATE_FILE = "seen_deals.json"
MAX_SEEN_ITEMS = 4000
MAX_ALERTS_FIRST_RUN = 3
MAX_WORKERS = 4  # Παράλληλο scan feeds

ENABLE_DAILY_HEARTBEAT = True
HEARTBEAT_HOUR_ATHENS = 9

# Ενεργές ελληνικές πηγές RSS / Atom (σκανάρονται ΠΑΡΑΛΛΗΛΑ με ETag caching)
RSS_FEEDS: List[Tuple[str, str]] = [
    (
        "Insomnia Προσφορές",
        "https://www.insomnia.gr/forums/forum/56-%CF%80%CF%81%CE%BF%CF%83%CF%86%CE%BF%CF%81%CE%AD%CF%82.xml/",
    ),
    (
        "Lagonika Προσφορές",
        "https://www.lagonika.gr/feed/",
    ),
]

# Αποκλείει σπασμένα, θήκες, αλλά και μη-μεταπωλήσιμα (τρόφιμα, ψηφιακά κλειδιά, συνδρομές)
BLACKLIST_WORDS = [
    # Κατάσταση / Παγίδες
    "σπασμενο", "χαλασμενο", "ανταλλακτικα", "δεν αναβει", "δεν δουλευει",
    "προβλημα", "ελαττωμα", "broken", "damaged", "for parts", "box only",
    "μονο κουτι", "κενο κουτι", "ζητειται", "αγοραζω", "ανταλλαγη",
    # Φθηνά αξεσουάρ
    "θηκη", "καλωδιο", "τζαμακι", "αυτοκολλητο", "καλυμμα", "ανταπτορας",
    "case", "cover", "screen protector", "skin", "grip", "sticker", "cable",
    "tempered glass", "φορτιστης σκετος",
    # Μη-μεταπωλήσιμα (τρόφιμα, ψηφιακά, υπηρεσίες)
    "epic games", "free pc game", "free pc games", "steam key", "dlc",
    "antivirus", "vpn", "domain", "hosting", "συνδρομη", "εισιτηρια", "σινεμα",
    "ζυμαρικα", "μακαρονια", "καφες", "καφεδες", "σουπερ μαρκετ", "super market",
    "αβ βασιλοπουλος", "my market", "σκλαβενιτης", "wolt", "efood"
]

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
        "sell_tip": "Φωτογράφισε καθαρά μπροστά-πίσω σε σκούρο φόντο και στείλε σε sleeve με BOX NOW."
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

HOT_DEAL_KEYWORDS = [
    "-50%", "-60%", "-70%", "-80%", "-40%",
    "λαθος τιμης", "price error", "cyber monday", "black friday"
]

# ==============================================================================
# 2. LOGGING & HTTP SESSION (ΜΕ RETRIES)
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
        backoff_factor=1.2,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET", "POST"],
    )
    adapter = HTTPAdapter(max_retries=retry, pool_connections=10, pool_maxsize=10)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) DealsWatcher/5.0",
        "Accept": "application/rss+xml, application/xml, text/xml, */*",
    })
    return session


# ==============================================================================
# 3. ΚΑΝΟΝΙΚΟΠΟΙΗΣΗ ΕΛΛΗΝΙΚΩΝ & ΕΞΑΓΩΓΗ ΤΙΜΩΝ
# ==============================================================================
def normalize_text(text: str) -> str:
    if not text:
        return ""
    decomposed = unicodedata.normalize("NFD", text.lower())
    without_accents = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return without_accents.replace("ς", "σ")


def keyword_in_text(norm_text: str, keyword: str) -> bool:
    kw_norm = normalize_text(keyword)
    if kw_norm.startswith("-"):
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
    cleaned = re.sub(r"\[.*?\]|\(.*?\)", "", raw_title)
    cleaned = re.sub(r"\d+(?:[.,]\d{1,2})?\s*(?:€|eur|ευρω|ευρώ|%)", "", cleaned, flags=re.IGNORECASE)
    noise_words = [
        "προσφορα", "προσφορά", "εκπτωση", "έκπτωση", "λαθος τιμης", "λάθος τιμής",
        "δωρεαν", "δωρεάν", "απο", "από", "μονο", "μόνο", "τρεξτε", "τρέξτε", "hot",
        "box now", "μεταφορικα", "μεταφορικά"
    ]
    for word in noise_words:
        cleaned = re.sub(rf"(?<!\w){re.escape(word)}(?!\w)", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" -–|:;,./!+@")
    return cleaned if len(cleaned) >= 4 else raw_title.strip()


# ==============================================================================
# 4. ΜΟΝΤΕΛΟ ΕΥΚΑΙΡΙΑΣ & ΥΒΡΙΔΙΚΟ AI ΦΙΛΤΡΟ (GEMINI REST API)
# ==============================================================================
@dataclass
class DealAlert:
    alert_type: str
    category: str
    title: str
    clean_title: str
    description: str
    buy_price: Optional[float]
    original_price: Optional[float]
    quick_resale: Optional[float]
    fees_and_ship: float
    net_profit: Optional[float]
    roi_pct: Optional[float]
    sell_channel: str
    sell_tip: str
    link: str
    source: str
    # AI εμπλουτισμός
    ai_score: Optional[int] = None
    ai_reason: Optional[str] = None
    ai_ad_title: Optional[str] = None
    ai_ad_desc: Optional[str] = None


def evaluate_listing(
    title: str,
    description: str,
    link: str,
    source_name: str,
) -> Optional[DealAlert]:
    full_raw = f"{title} {description}"
    norm_full = normalize_text(full_raw)

    if any(keyword_in_text(norm_full, bad) for bad in BLACKLIST_WORDS):
        return None

    buy_price, orig_price = extract_prices_eur(title)
    if buy_price is None:
        buy_price, orig_price = extract_prices_eur(f"{title} {description[:300]}")

    if buy_price is None or buy_price > MAX_BUDGET_EUR:
        return None

    clean_title = clean_product_title(title)

    # 1. Watchlist Match
    for item in WATCHLIST:
        if any(keyword_in_text(norm_full, kw) for kw in item["keywords"]):
            if buy_price >= item["min_price_eur"]:
                est_resale = float(item["est_resale_eur"])
                fees = float(item["fees_and_ship_eur"])
                if orig_price is not None and orig_price > buy_price:
                    dynamic_resale = round(orig_price * 0.75)
                    est_resale = max(buy_price + fees, min(est_resale, dynamic_resale))

                net_profit = est_resale - buy_price - fees
                roi_pct = (net_profit / buy_price) * 100.0

                if net_profit >= float(item["min_net_profit_eur"]):
                    return DealAlert(
                        alert_type="ARBITRAGE",
                        category=item["name"],
                        title=title,
                        clean_title=clean_title,
                        description=description[:500],
                        buy_price=buy_price,
                        original_price=orig_price,
                        quick_resale=est_resale,
                        fees_and_ship=fees,
                        net_profit=net_profit,
                        roi_pct=roi_pct,
                        sell_channel=item["sell_channel"],
                        sell_tip=item["sell_tip"],
                        link=link,
                        source=source_name,
                    )

    # 2. Hot Deal Radar (μόνο με υπαρκτή τιμή <= MAX_BUDGET_EUR)
    if any(keyword_in_text(norm_full, hot) for hot in HOT_DEAL_KEYWORDS):
        suggested_resale = float(round(orig_price * 0.70)) if (orig_price and orig_price > buy_price) else None
        return DealAlert(
            alert_type="HOT_DEAL",
            category="Γενική Ευκαιρία / Έκπτωση",
            title=title,
            clean_title=clean_title,
            description=description[:500],
            buy_price=buy_price,
            original_price=orig_price,
            quick_resale=suggested_resale,
            fees_and_ship=3.0,
            net_profit=None,
            roi_pct=None,
            sell_channel="Vendora (BOX NOW) ή Insomnia Αγγελίες",
            sell_tip="Έλεγξε πρώτα το κουμπί Skroutz/eBay και βάλε 15–20% χαμηλότερα.",
            link=link,
            source=source_name,
        )

    return None


def analyze_deal_with_gemini(session: requests.Session, deal: DealAlert) -> Tuple[bool, DealAlert]:
    """
    Υβριδικό AI Φίλτρο (Gemini REST API - 0 έξτρα βιβλιοθήκες).
    Επιστρέφει (should_send, updated_deal).
    Αν δεν υπάρχει GEMINI_API_KEY ή αποτύχει η κλήση, επιστρέφει (True, deal) ως ασφαλές fallback.
    """
    if not GEMINI_API_KEY:
        return True, deal

    prompt = (
        "Είσαι αυστηρός ειδικός arbitrage/μεταπώλησης φυσικών προϊόντων στην Ελλάδα (Vendora, Insomnia, BOX NOW).\n"
        "Αξιολόγησε αν η παρακάτω προσφορά αξίζει να αγοραστεί για γρήγορη μεταπώληση με κέρδος.\n"
        "ΑΠΟΡΡΙΨΕ (is_valid_physical_flip=false, score<=3) αν είναι: ψηφιακό κλειδί/παιχνίδι PC, DLC, κουπόνι, τρόφιμο, "
        "συνδρομή, υπηρεσία, άδειο κουτί, φθηνό αξεσουάρ/θήκη, ή πολύ παλιό/μη εμπορικό προϊόν.\n\n"
        f"Τίτλος: {deal.title}\n"
        f"Περιγραφή: {deal.description}\n"
        f"Τιμή Αγοράς: {deal.buy_price:.2f}€\n"
        f"Αρχική Τιμή (αν υπάρχει): {deal.original_price if deal.original_price else 'Άγνωστη'}\n\n"
        "Απάντησε ΜΟΝΟ σε έγκυρο JSON με ακριβώς αυτά τα κλειδιά:\n"
        "{\n"
        '  "is_valid_physical_flip": true/false,\n'
        '  "score": 1-10,\n'
        '  "est_resale_eur": αριθμός (ρεαλιστική τιμή γρήγορης πώλησης σε € στην Ελλάδα),\n'
        '  "reason": "1 σύντομη πρόταση στα ελληνικά γιατί αξίζει ή όχι",\n'
        '  "custom_ad_title": "Καθαρός εμπορικός τίτλος αγγελίας (χωρίς τιμές/προσφορές)",\n'
        '  "custom_ad_desc": "Σύντομη ελκυστική περιγραφή 2-3 γραμμών για Vendora/Insomnia με BOX NOW"\n'
        "}"
    )

    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
        },
    }

    models_to_try = [GEMINI_MODEL]
    if GEMINI_MODEL != "gemini-3.8-flash":
        models_to_try.append("gemini-3.8-flash")

    for model_name in models_to_try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"
        try:
            resp = session.post(
                url,
                headers={"Content-Type": "application/json", "x-goog-api-key": GEMINI_API_KEY},
                json=payload,
                timeout=20,
            )
            if resp.status_code == 404:
                logger.warning("Το μοντέλο %s δεν βρέθηκε (404). Δοκιμάζω εναλλακτικό...", model_name)
                continue
            resp.raise_for_status()
            data = resp.json()
            raw_text = data["candidates"][0]["content"]["parts"][0]["text"].strip()
            raw_text = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_text, flags=re.IGNORECASE).strip()
            ai = json.loads(raw_text)

            is_valid = bool(ai.get("is_valid_physical_flip", False))
            score = int(ai.get("score", 0))
            reason = str(ai.get("reason", "")).strip()
            ai_resale = float(ai.get("est_resale_eur", 0) or 0)

            deal.ai_score = score
            deal.ai_reason = reason
            deal.ai_ad_title = str(ai.get("custom_ad_title", "")).strip() or deal.clean_title
            deal.ai_ad_desc = str(ai.get("custom_ad_desc", "")).strip()

            if ai_resale > 0 and deal.buy_price is not None:
                deal.quick_resale = ai_resale
                deal.net_profit = ai_resale - deal.buy_price - deal.fees_and_ship
                deal.roi_pct = (deal.net_profit / deal.buy_price) * 100.0 if deal.buy_price > 0 else 0.0

            if not is_valid or score < AI_MIN_SCORE:
                logger.info("[AI REJECT] Score=%d/10 | %s | Λόγος: %s", score, deal.title, reason)
                return False, deal

            if deal.net_profit is not None and deal.net_profit < 4.0:
                logger.info("[AI LOW PROFIT] Net=%.2f€ | %s", deal.net_profit, deal.title)
                return False, deal

            return True, deal

        except Exception as exc:
            logger.warning("AI Filter σφάλμα (%s): %s — συνεχίζω με fallback.", model_name, exc)
            return True, deal

    return True, deal


# ==============================================================================
# 5. ΜΟΡΦΟΠΟΙΗΣΗ & 1-TAP PRICE CHECK + RESALE KIT (TELEGRAM)
# ==============================================================================
def build_price_check_urls(query: str) -> Dict[str, str]:
    q = quote_plus(query[:70])
    return {
        "skroutz": f"https://www.skroutz.gr/search?keyphrase={q}",
        "ebay_sold": f"https://www.ebay.de/sch/i.html?_nkw={q}&LH_Sold=1&LH_Complete=1",
    }


def format_telegram_alert(deal: DealAlert) -> str:
    ad_title = deal.ai_ad_title or deal.clean_title
    resale_int = int(round(deal.quick_resale)) if deal.quick_resale else None

    if deal.ai_ad_desc:
        ad_body = deal.ai_ad_desc
    else:
        price_part = f" Τιμή: {resale_int}€." if resale_int else ""
        ad_body = (
            f"{ad_title}\n"
            f"Σε άριστη κατάσταση.{price_part}\n"
            f"Άμεση αποστολή πανελλαδικά με BOX NOW ή συνάντηση."
        )

    ai_block = ""
    if deal.ai_score is not None:
        ai_block = f"🤖 <b>AI Βαθμολογία:</b> {deal.ai_score}/10 — <i>{escape(deal.ai_reason or '')}</i>\n"

    orig_line = f" (Αρχική: ~{deal.original_price:.2f}€)" if deal.original_price else ""
    header = (
        f"🔥 <b>ΕΥΚΑΙΡΙΑ ARBITRAGE ({escape(deal.category)})</b>"
        if deal.alert_type == "ARBITRAGE"
        else f"⚡ <b>HOT DEAL ≤ {MAX_BUDGET_EUR:g}€ ({escape(deal.source)})</b>"
    )

    profit_lines = ""
    if resale_int is not None and deal.net_profit is not None and deal.roi_pct is not None:
        profit_lines = (
            f"🏷️ <b>Τιμή Γρήγορης Πώλησης:</b> {resale_int}€\n"
            f"💰 <b>Εκτ. Καθαρό Κέρδος:</b> +{deal.net_profit:.2f}€ ({deal.roi_pct:.0f}% ROI)\n"
        )
    elif resale_int is not None:
        profit_lines = f"🏷️ <b>Εκτ. Τιμή Πώλησης:</b> ~{resale_int}€\n"

    return (
        f"{header}\n\n"
        f"📌 <b>Αγγελία:</b> {escape(deal.title)}\n"
        f"💵 <b>Αγορά:</b> {deal.buy_price:.2f}€{orig_line}\n"
        f"{profit_lines}"
        f"{ai_block}"
        f"🌐 <b>Πηγή:</b> {escape(deal.source)}\n\n"
        f"🚀 <b>ΜΕΘΟΔΟΣ ΑΜΕΣΗΣ ΠΩΛΗΣΗΣ:</b>\n"
        f"• <b>Κανάλι:</b> {escape(deal.sell_channel)}\n"
        f"• <b>Στρατηγική:</b> {escape(deal.sell_tip)}\n\n"
        f"📋 <i>Πάτησε για αντιγραφή Τίτλου:</i>\n"
        f"<code>{escape(ad_title)}</code>\n\n"
        f"📝 <i>Πάτησε για αντιγραφή Περιγραφής:</i>\n"
        f"<code>{escape(ad_body)}</code>"
    )


def send_telegram(
    session: requests.Session,
    message: str,
    buy_url: Optional[str] = None,
    search_query: Optional[str] = None,
) -> bool:
    if not BOT_TOKEN or not CHAT_ID:
        logger.error("Λείπει το TELEGRAM_BOT_TOKEN ή το TELEGRAM_CHAT_ID.")
        return False

    api_url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    payload: Dict[str, Any] = {
        "chat_id": CHAT_ID,
        "text": message[:4000],
        "parse_mode": "HTML",
        "disable_web_page_preview": False,
    }

    if buy_url:
        keyboard = [
            [{"text": "🛒 1. Αγορά Προσφοράς Τώρα", "url": buy_url}],
        ]
        if search_query:
            urls = build_price_check_urls(search_query)
            keyboard.append([
                {"text": "🔍 Skroutz Τιμές", "url": urls["skroutz"]},
                {"text": "📊 eBay Sold (€)", "url": urls["ebay_sold"]},
            ])
        keyboard.append([
            {"text": "🏷️ Πώληση Vendora", "url": "https://vendora.gr"},
            {"text": "📢 Πώληση Insomnia", "url": "https://www.insomnia.gr/classifieds/"},
        ])
        payload["reply_markup"] = {"inline_keyboard": keyboard}

    resp = session.post(api_url, json=payload, timeout=15)
    resp.raise_for_status()
    data = resp.json()
    if not data.get("ok"):
        raise RuntimeError(f"Telegram API error: {data}")
    return True


# ==============================================================================
# 6. STATE, ETag CACHING & ΠΑΡΑΛΛΗΛΟ RSS SCANNING
# ==============================================================================
def load_state() -> Dict[str, Any]:
    default_state = {
        "seen": [],
        "feed_cache": {},
        "last_heartbeat_date": "",
        "total_runs": 0,
        "total_alerts": 0,
        "ai_rejected": 0,
    }
    if not os.path.exists(STATE_FILE):
        return default_state

    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, list):
            default_state["seen"] = raw
            return default_state
        if isinstance(raw, dict):
            default_state.update(raw)
            if not isinstance(default_state.get("feed_cache"), dict):
                default_state["feed_cache"] = {}
            return default_state
    except Exception as exc:
        logger.warning("Αδυναμία ανάγνωσης %s (%s). Ξεκινάω με καθαρή μνήμη.", STATE_FILE, exc)
    return default_state


def save_state(state: Dict[str, Any]) -> None:
    state["seen"] = state["seen"][-MAX_SEEN_ITEMS:]
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)


def parse_feed_entries(xml_bytes: bytes) -> List[Tuple[str, str, str]]:
    root = ET.fromstring(xml_bytes)
    entries: List[Tuple[str, str, str]] = []

    for item in root.findall(".//item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        raw_desc = item.findtext("description") or ""
        desc = BeautifulSoup(raw_desc, "html.parser").get_text(" ", strip=True)
        if link:
            entries.append((title, desc, link))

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


def fetch_feed_worker(
    session: requests.Session,
    source_name: str,
    feed_url: str,
    cached_meta: Dict[str, str],
) -> Dict[str, Any]:
    """Κατεβάζει 1 feed χρησιμοποιώντας ETag / If-Modified-Since για 304 fast-path."""
    req_headers: Dict[str, str] = {}
    if cached_meta.get("etag"):
        req_headers["If-None-Match"] = cached_meta["etag"]
    if cached_meta.get("last_modified"):
        req_headers["If-Modified-Since"] = cached_meta["last_modified"]

    try:
        resp = session.get(feed_url, headers=req_headers, timeout=20)
        if resp.status_code == 304:
            return {
                "source": source_name,
                "url": feed_url,
                "status": "NOT_MODIFIED",
                "entries": [],
                "meta": cached_meta,
            }

        resp.raise_for_status()
        entries = parse_feed_entries(resp.content)
        new_meta = {
            "etag": resp.headers.get("ETag", cached_meta.get("etag", "")),
            "last_modified": resp.headers.get("Last-Modified", cached_meta.get("last_modified", "")),
        }
        return {
            "source": source_name,
            "url": feed_url,
            "status": "OK",
            "entries": entries,
            "meta": new_meta,
        }
    except Exception as exc:
        return {
            "source": source_name,
            "url": feed_url,
            "status": f"ERROR: {exc}",
            "entries": [],
            "meta": cached_meta,
        }


# ==============================================================================
# 7. ΚΥΡΙΑ ΕΚΤΕΛΕΣΗ (PARALLEL SCAN + AI FILTER + HEARTBEAT)
# ==============================================================================
def run_once() -> None:
    session = create_http_session()
    state = load_state()
    seen_list: List[str] = state["seen"]
    seen_set = set(seen_list)
    feed_cache: Dict[str, Dict[str, str]] = state["feed_cache"]
    is_first_run = len(seen_set) == 0

    ai_status = f"Ενεργό ({GEMINI_MODEL}, score ≥ {AI_MIN_SCORE})" if GEMINI_API_KEY else "Ανενεργό (μόνο κανόνες)"
    logger.info("Εκκίνηση v5.0 | Budget ≤ %.2f€ | Πηγές: %d | AI: %s", MAX_BUDGET_EUR, len(RSS_FEEDS), ai_status)

    # 1. Παράλληλο κατέβασμα όλων των RSS feeds
    results = []
    with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, max(1, len(RSS_FEEDS)))) as executor:
        futures = [
            executor.submit(fetch_feed_worker, session, name, url, feed_cache.get(url, {}))
            for name, url in RSS_FEEDS
        ]
        for future in as_completed(futures):
            results.append(future.result())

    new_alerts = 0
    total_checked = 0
    ai_rejected_now = 0

    # 2. Αξιολόγηση νέων δημοσιεύσεων
    for res in results:
        source_name = res["source"]
        feed_url = res["url"]
        status = res["status"]

        if status == "NOT_MODIFIED":
            logger.info("Πηγή '%s': 304 Not Modified (καμία νέα αγγελία, ETag hit).", source_name)
            continue
        if status.startswith("ERROR"):
            logger.error("Πηγή '%s': %s", source_name, status)
            continue

        feed_cache[feed_url] = res["meta"]
        entries = res["entries"]
        logger.info("Πηγή '%s': %d δημοσιεύσεις.", source_name, len(entries))

        for title, desc, link in entries:
            if link in seen_set:
                continue

            seen_set.add(link)
            seen_list.append(link)
            total_checked += 1

            if is_first_run and new_alerts >= MAX_ALERTS_FIRST_RUN:
                continue

            deal = evaluate_listing(title, desc, link, source_name)
            if not deal:
                continue

            should_send, enriched_deal = analyze_deal_with_gemini(session, deal)
            if not should_send:
                ai_rejected_now += 1
                continue

            search_q = enriched_deal.ai_ad_title or enriched_deal.clean_title
            send_telegram(
                session,
                format_telegram_alert(enriched_deal),
                buy_url=enriched_deal.link,
                search_query=search_q,
            )
            new_alerts += 1
            logger.info("[ALERT] %s | %s", enriched_deal.alert_type, enriched_deal.title)
            time.sleep(1.0)

    state["seen"] = seen_list
    state["feed_cache"] = feed_cache
    state["total_runs"] = int(state.get("total_runs", 0)) + 1
    state["total_alerts"] = int(state.get("total_alerts", 0)) + new_alerts
    state["ai_rejected"] = int(state.get("ai_rejected", 0)) + ai_rejected_now

    # 3. Καθημερινό Heartbeat
    if ENABLE_DAILY_HEARTBEAT:
        now_athens = datetime.now(ATHENS_TZ)
        today_str = now_athens.strftime("%Y-%m-%d")
        if now_athens.hour >= HEARTBEAT_HOUR_ATHENS and state.get("last_heartbeat_date") != today_str:
            hb_msg = (
                f"✅ <b>Deals Bot v5.0 — Καθημερινή Αναφορά ({today_str})</b>\n\n"
                f"• <b>Πηγές (Παράλληλα + ETag):</b> {len(RSS_FEEDS)}\n"
                f"• <b>Όριο Αγοράς:</b> ≤ {MAX_BUDGET_EUR:g}€\n"
                f"• <b>AI Φίλτρο:</b> {'Ενεργό' if GEMINI_API_KEY else 'Ανενεργό'}\n"
                f"• <b>Συνολικοί Έλεγχοι:</b> {state['total_runs']}\n"
                f"• <b>Συνολικές Ευκαιρίες:</b> {state['total_alerts']} (AI απορρίψεις: {state['ai_rejected']})"
            )
            try:
                send_telegram(session, hb_msg)
                state["last_heartbeat_date"] = today_str
                logger.info("Στάλθηκε το καθημερινό Heartbeat.")
            except Exception as exc:
                logger.error("Αποτυχία αποστολής Heartbeat: %s", exc)

    save_state(state)
    logger.info(
        "Ολοκληρώθηκε. Νέες αγγελίες: %d | Ειδοποιήσεις: %d | AI Απορρίψεις: %d.",
        total_checked, new_alerts, ai_rejected_now
    )


def run_test_mode() -> None:
    session = create_http_session()
    sample = evaluate_listing(
        title="Παιχνίδι PS5 God of War Ragnarok από 29,90€ μόνο 8,50€ + 2€ Box Now",
        description="Σφραγισμένο σε άριστη κατάσταση, περιορισμένα τεμάχια.",
        link="https://www.insomnia.gr/forums/forum/56-%CF%80%CF%81%CE%BF%CF%83%CF%86%CE%BF%CF%81%CE%AD%CF%82/",
        source_name="TEST_MODE",
    )
    if sample:
        should_send, enriched = analyze_deal_with_gemini(session, sample)
        if should_send:
            send_telegram(
                session,
                format_telegram_alert(enriched),
                buy_url=enriched.link,
                search_query=enriched.ai_ad_title or enriched.clean_title,
            )
            logger.info("Στάλθηκε δοκιμαστικό alert v5.0 με κουμπιά 1-Tap Price Check!")
        else:
            logger.info("Η δοκιμαστική αγγελία απορρίφθηκε από το AI.")
    else:
        logger.warning("Η δοκιμαστική αγγελία δεν πέρασε τα φίλτρα.")


if __name__ == "__main__":
    if "--test" in sys.argv:
        run_test_mode()
    else:
        run_once()
