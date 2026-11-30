import os
import re
import json
import time
import xml.etree.ElementTree as ET
from html import escape
from datetime import datetime
import requests
from bs4 import BeautifulSoup
from dotenv import load_dotenv

load_dotenv()

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")
SEEN_FILE = "seen_deals.json"
MAX_BUDGET_EUR = 10.0

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) DealsWatcher/2.0"
}

RSS_FEEDS = [
    ("Insomnia Προσφορές", "https://www.insomnia.gr/forums/forum/56-%CF%80%CF%81%CE%BF%CF%83%CF%86%CE%BF%CF%81%CE%AD%CF%82.xml/"),
]

# Αποκλείει σπασμένα, ζητήσεις, αλλά και φθηνά αξεσουάρ (θήκες, καλώδια κ.λπ.)
BLACKLIST_WORDS = [
    "σπασμενο", "σπασμένο", "χαλασμενο", "χαλασμένο", "ανταλλακτικα", "ανταλλακτικά",
    "δεν αναβει", "δεν ανάβει", "broken", "damaged", "for parts", "box only", "μονο κουτι",
    "ζητειται", "ζητείται", "αγοραζω", "αγοράζω", "ανταλλαγη", "ανταλλαγή",
    "θηκη", "θήκη", "καλωδιο", "καλώδιο", "τζαμακι", "τζαμάκι", "αυτοκολλητο", "αυτοκόλλητο",
    "case", "cover", "screen protector", "skin", "grip", "καλυμμα", "κάλυμμα"
]

WATCHLIST = [
    {
        "name": "Παιχνίδια PS4 / PS5 / Switch",
        "keywords": ["ps5", "ps4", "switch", "ea fc", "fifa", "zelda", "mario", "pokemon", "god of war", "spider-man", "gta"],
        "est_resale_eur": 22.0,
        "fees_and_ship_eur": 3.0,
        "min_net_profit_eur": 7.0,
        "min_price_eur": 2.0
    },
    {
        "name": "Συλλεκτικές Κάρτες (TCG)",
        "keywords": ["yu-gi-oh", "yugioh", "pokemon", "booster", "tin", "panini", "κάρτες", "καρτες"],
        "est_resale_eur": 20.0,
        "fees_and_ship_eur": 2.0,
        "min_net_profit_eur": 6.0,
        "min_price_eur": 2.0
    },
    {
        "name": "Smart Home & Μικρά Tech",
        "keywords": ["tapo", "smart plug", "xiaomi", "powerbank", "sd card", "microsd", "ποντικι", "ποντίκι", "earbuds", "ακουστικα", "ακουστικά"],
        "est_resale_eur": 18.0,
        "fees_and_ship_eur": 3.0,
        "min_net_profit_eur": 5.0,
        "min_price_eur": 2.0
    },
    {
        "name": "Manga / Comics / Βιβλία",
        "keywords": ["manga", "comic", "κόμικ", "βιβλίο", "βιβλιο", "funko"],
        "est_resale_eur": 15.0,
        "fees_and_ship_eur": 2.5,
        "min_net_profit_eur": 5.0,
        "min_price_eur": 1.0
    },
]

HOT_DEAL_KEYWORDS = [
    "-50%", "-60%", "-70%", "-40%", "50%", "60%",
    "λαθος τιμης", "λάθος τιμής", "price error",
    "cyber monday", "black friday", "δωρεαν", "δωρεάν"
]


def load_seen():
    if os.path.exists(SEEN_FILE):
        with open(SEEN_FILE, "r", encoding="utf-8") as f:
            return set(json.load(f))
    return set()


def save_seen(seen_set):
    with open(SEEN_FILE, "w", encoding="utf-8") as f:
        json.dump(sorted(list(seen_set))[-3000:], f, indent=2)


def send_telegram(message, url_button=None):
    if not BOT_TOKEN or not CHAT_ID:
        print("[ΠΡΟΣΟΧΗ] Λείπει το TELEGRAM_BOT_TOKEN ή το TELEGRAM_CHAT_ID.")
        return False

    api_url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": CHAT_ID,
        "text": message,
        "parse_mode": "HTML",
        "disable_web_page_preview": False
    }
    if url_button:
        payload["reply_markup"] = {
            "inline_keyboard": [
                [{"text": "🛒 Άνοιγμα Προσφοράς (Γρήγορη Αγορά)", "url": url_button}]
            ]
        }

    resp = requests.post(api_url, json=payload, timeout=15)
    resp.raise_for_status()
    return True


def extract_price_eur(text):
    patterns = [
        r"(\d+(?:[.,]\d{1,2})?)\s*(?:€|eur|ευρω|ευρώ)",
        r"(?:€|eur)\s*(\d+(?:[.,]\d{1,2})?)"
    ]
    for pat in patterns:
        match = re.search(pat, text.lower())
        if match:
            return float(match.group(1).replace(",", "."))
    return None


def evaluate_listing(title, description, price_eur, link, source_name):
    full_text = f"{title} {description}".lower()

    if any(bad in full_text for bad in BLACKLIST_WORDS):
        return None

    if price_eur is not None and price_eur > MAX_BUDGET_EUR:
        return None

    for item in WATCHLIST:
        if any(kw in full_text for kw in item["keywords"]):
            if price_eur is not None and price_eur >= item["min_price_eur"]:
                net_profit = item["est_resale_eur"] - price_eur - item["fees_and_ship_eur"]
                roi_pct = (net_profit / price_eur) * 100
                if net_profit >= item["min_net_profit_eur"]:
                    return {
                        "type": "ARBITRAGE",
                        "target": item["name"],
                        "title": title,
                        "buy_price": price_eur,
                        "est_resale": item["est_resale_eur"],
                        "net_profit": net_profit,
                        "roi_pct": roi_pct,
                        "link": link,
                        "source": source_name
                    }

    if any(hot in full_text for hot in HOT_DEAL_KEYWORDS):
        if (price_eur is not None and price_eur <= MAX_BUDGET_EUR) or ("δωρεαν" in full_text or "δωρεάν" in full_text):
            return {
                "type": "HOT_DEAL",
                "title": title,
                "buy_price": price_eur,
                "link": link,
                "source": source_name
            }

    return None


def format_alert(deal):
    safe_title = escape(deal["title"])
    safe_source = escape(deal["source"])

    if deal["type"] == "ARBITRAGE":
        resale_price = int(deal["est_resale"])
        resale_copy = escape(
            f"{deal['title']} — Σε άριστη κατάσταση. Τιμή: {resale_price}€. Άμεση αποστολή με BOX NOW."
        )
        return (
            f"🔥 <b>ΕΥΚΑΙΡΙΑ ARBITRAGE ({escape(deal['target'])})</b>\n\n"
            f"📌 <b>Τίτλος:</b> {safe_title}\n"
            f"💵 <b>Τιμή Αγοράς:</b> {deal['buy_price']:.2f}€\n"
            f"🏷️ <b>Στόχος Μεταπώλησης:</b> ~{resale_price}€\n"
            f"💰 <b>Εκτ. Καθαρό Κέρδος:</b> +{deal['net_profit']:.2f}€ ({deal['roi_pct']:.0f}% ROI)\n"
            f"🌐 <b>Πηγή:</b> {safe_source}\n\n"
            f"📋 <i>Πάτησε για αντιγραφή αγγελίας μεταπώλησης:</i>\n"
            f"<code>{resale_copy}</code>"
        )
    else:
        price_txt = f"{deal['buy_price']:.2f}€" if deal["buy_price"] is not None else "Δωρεάν / Δες link"
        return (
            f"⚡ <b>HOT DEAL ≤ {int(MAX_BUDGET_EUR)}€</b>\n\n"
            f"📌 {safe_title}\n"
            f"💵 <b>Τιμή:</b> {price_txt}\n"
            f"🌐 <b>Πηγή:</b> {safe_source}"
        )


def run_once():
    seen = load_seen()
    is_first_run = (len(seen) == 0)
    new_alerts = 0

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{now}] Εκκίνηση ελέγχου RSS feeds...")

    for source_name, feed_url in RSS_FEEDS:
        try:
            resp = requests.get(feed_url, headers=HEADERS, timeout=20)
            resp.raise_for_status()
            root = ET.fromstring(resp.content)
            entries = root.findall(".//item")
            print(f"  -> {source_name}: {len(entries)} δημοσιεύσεις.")

            for entry in entries:
                link = (entry.findtext("link") or "").strip()
                if not link or link in seen:
                    continue

                title = (entry.findtext("title") or "").strip()
                raw_desc = entry.findtext("description") or ""
                desc = BeautifulSoup(raw_desc, "html.parser").get_text(" ", strip=True)
                price = extract_price_eur(f"{title} {desc[:250]}")

                seen.add(link)

                if is_first_run and new_alerts >= 3:
                    continue

                deal = evaluate_listing(title, desc[:300], price, link, source_name)
                if deal:
                    send_telegram(format_alert(deal), url_button=link)
                    new_alerts += 1
                    print(f"  [ALERT] {deal['type']} | {title}")
                    time.sleep(1)

        except Exception as e:
            print(f"  [ΣΦΑΛΜΑ] {source_name}: {e}")

    save_seen(seen)
    print(f"Ολοκληρώθηκε. Νέες ειδοποιήσεις: {new_alerts}")


if __name__ == "__main__":
    run_once()