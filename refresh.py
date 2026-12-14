"""Refresh company releases once. Run from an interactive Windows desktop."""
import html
import json
import logging
import os
import re
import sqlite3
import sys
import time
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from xml.etree import ElementTree as ET

from curl_cffi import requests

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "news"
OUT.mkdir(exist_ok=True)
CONFIG_PATH = ROOT / "news" / "settings.json"
try:
    CONFIG = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
except (OSError, json.JSONDecodeError):
    CONFIG = {}
PROXY = os.getenv("RSS_PROXY") or CONFIG.get("proxy", "socks5://127.0.0.1:10808")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s",
    handlers=[RotatingFileHandler(OUT / "refresh.log", maxBytes=500000, backupCount=2,
                                 encoding="utf-8"), logging.StreamHandler()])
DC = "{http://dublincore.org/documents/dcmi-namespace/}"
EVENT_TYPES = [
    ("Registered Direct Offering", r"registered direct offering|registered direct financing"),
    ("Public Offering", r"public offering|underwritten offering|follow-on offering|follow on offering"),
    ("ATM / Equity Distribution", r"at-the-market offering|\batm offering\b|equity distribution agreement|sales agreement.{0,30}common stock"),
    ("PIPE / Private Placement", r"pipe financing|private investment in public equity|private placement of (?:common )?shares|private offering of (?:common )?shares"),
    ("Warrant / Convertible Financing", r"convertible note offering|convertible preferred offering|offering.{0,60}(?:warrants?|pre-funded warrants?)|warrants?.{0,60}(?:offering|financing)"),
    ("Equity Offering / Dilution", r"(?:prices?|priced|launches?|announces?|enters into|entered into|closes?|closed).{0,55}(?:equity offering|securities offering|share offering)|offering of (?:common )?(?:shares|stock)|sale of [\d,]+ (?:common )?shares"),
    ("CRL / FDA Refusal", r"(?:fda|company).{0,45}(?:complete response letter|\bcrl\b)|complete response letter"),
    ("Clinical Hold", r"(?:fda|company).{0,45}(?:imposes?|placed?|places?).{0,15}(?:clinical )?hold|clinical hold"),
    ("Clinical Failure", r"(?:failed|fails|did not|does not).{0,35}(?:meet|achieve).{0,25}(?:primary|co-primary|endpoint)|(?:trial|study).{0,30}(?:stopped|terminated|discontinued).{0,25}futility"),
    ("FDA Approval", r"\bfda (?:has )?approves?\b|\bfda (?:has )?approved\b|\bfda grants? approval\b|receives? fda approval|approved by the fda"),
    ("AdCom", r"(?:fda advisory committee|advisory committee meeting|adcom).{0,80}(?:vote|recommend|meeting|convene)|(?:vote|recommendation).{0,50}(?:fda )?advisory committee"),
    ("PDUFA / FDA Decision", r"pdufa (?:target )?(?:date|action date)|(?:nda|bla).{0,40}accepted for filing.{0,50}(?:pdufa|action date)|fda action date"),
    ("NDA / BLA Filing", r"(?:submits?|submitted|files?|filed|completes? submission of).{0,35}\b(?:nda|bla)\b|\b(?:nda|bla)\b.{0,30}(?:submission|filed with the fda)"),
    ("Offering / Financing", r"(?:prices?|priced|launches?|announces?|enters into).{0,45}(?:public offering|registered direct offering|private placement|\batm offering\b|equity offering)|(?:public offering|registered direct offering|private placement).{0,45}(?:shares|common stock|\$\d)"),
    ("M&A / Licensing", r"(?:enters into|entered into|signs?|signed|announces?).{0,55}(?:definitive )?(?:merger|acquisition|license|licensing|collaboration) agreement|(?:to acquire|will acquire|acquires?) [\w ,&.-]{2,70}(?:inc\.?|corp\.?|therapeutics|biopharma|biosciences|company)|acquisition of [\w ,&.-]{2,70}(?:inc\.?|corp\.?|therapeutics|biopharma|biosciences)"),
    ("Designation / Review", r"(?:fda|granted|receives?|received|awarded).{0,40}(?:fast track|breakthrough therapy|priority review|orphan drug designation|accelerated approval)"),
    ("Clinical Data", r"(?:phase [123]|clinical trial|clinical study).{0,90}(?:data|results|endpoint|response rate|overall survival|progression-free|topline|top-line)|(?:data|results).{0,70}(?:phase [123]|clinical trial|clinical study)|(?:met|achieved|missed).{0,40}(?:primary|co-primary) endpoint"),
    ("Preclinical Data", r"preclinical.{0,60}(?:data|results|study)|(?:data|results).{0,50}preclinical"),
    ("Trading Halt", r"(?:trading|stock|shares).{0,30}(?:halted|halt)|halted for news|resumption of trading"),
]
LOW_SIGNAL = re.compile(r"\b(?:equipment|instrument|uv/?vis|spectrometer|capabilit(?:y|ies)|laboratory|lab equipment|facility expansion|expands? (?:its )?(?:capabilities|capacity)|appoints?|appointment|names? .* chief|conference attendance|to participate in|showcases?|exhibits?|award|opens? new office|new office|manufacturing (?:equipment|process|capabilit\w*)|analytical method|research service)\b", re.I)
TICKER_RE = re.compile(r"(?:NASDAQ|NYSE|NYSE AMERICAN|OTCQX|OTC)\s*[:(]\s*([A-Z]{1,5})\b|\(([A-Z]{1,5})\)\s*(?:common stock|shares|nasdaq|nyse)", re.I)
COMPANY_TICKERS = {"crisp r therapeutics": "CRSP", "crispr therapeutics": "CRSP", "climb bio": "CLYM", "kura oncology": "KURA", "nurix therapeutics": "NRIX", "disc medicine": "IRON", "viking therapeutics": "VKTX", "beam therapeutics": "BEAM", "moderna": "MRNA", "bristol myers squibb": "BMY", "beone medicines": "ONC", "legend biotech": "LEGN", "ascentage pharma": "AAPG", "4d molecular therapeutics": "FDMT", "cullinan therapeutics": "CGEM", "korro bio": "KRRO", "oruka therapeutics": "ORKA", "monopar therapeutics": "MNPR", "regeneron": "REGN", "ascendis pharma": "ASND"}
SEC_DIRECTORY = OUT / "ticker_directory.json"
LEGAL_SUFFIXES = {"inc", "incorporated", "corp", "corporation", "company", "co", "limited", "ltd", "plc", "llc", "lp", "holdings", "holding", "class", "common", "stock"}

def normalize_name(value):
    return " ".join(re.findall(r"[a-z0-9]+", (value or "").lower()))

def ticker_aliases():
    """Build issuer aliases from the cached SEC company-ticker directory."""
    aliases = {}
    try:
        records = json.loads(SEC_DIRECTORY.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        records = []
    for record in records:
        ticker, legal_name = record.get("ticker", "").upper(), record.get("name", "")
        words = normalize_name(legal_name).split()
        variants = [" ".join(words)]
        shortened = list(words)
        while shortened and shortened[-1] in LEGAL_SUFFIXES:
            shortened.pop()
            if len(shortened) >= 2:
                variants.append(" ".join(shortened))
        for alias in variants:
            if len(alias) >= 7:
                aliases.setdefault(alias, set()).add(ticker)
    for alias, ticker in COMPANY_TICKERS.items():
        aliases.setdefault(normalize_name(alias), set()).add(ticker)
    return sorted(((alias, tuple(tickers)) for alias, tickers in aliases.items()),
                  key=lambda item: len(item[0].split()), reverse=True)

SEC_ALIASES = ticker_aliases()

def extract_tickers(title, summary, rss_stocks=""):
    # Exchange-tagged RSS categories and explicit ticker notation are strongest.
    explicit = []
    for value in (rss_stocks or "").split(","):
        match = re.search(r"(?:Nasdaq|NYSE|NYSE American|NYSE Arca|OTC(?:QX|QB)?|AMEX)\s*:\s*([A-Z][A-Z0-9.-]{0,5})", value, re.I)
        if match:
            ticker = match.group(1).upper()
            if ticker not in explicit: explicit.append(ticker)
    text = (title or "") + " " + (summary or "")[:1200]
    for match in re.finditer(r"\b(?:NASDAQ|NYSE(?:\s+AMERICAN)?|OTCQX|OTCQB|AMEX)\s*[:(]\s*([A-Z][A-Z0-9.-]{0,5})\b|\$([A-Z]{1,5})\b", text, re.I):
        ticker = next((g for g in match.groups() if g), "").upper()
        if ticker and ticker not in explicit: explicit.append(ticker)
    if explicit:
        return ", ".join(explicit[:5])

    # Search the headline first. Summary matching is limited to its company lead.
    for segment in (title or "", (summary or "")[:500]):
        normalized = " " + normalize_name(segment) + " "
        found = []
        longest = 0
        for alias, tickers in SEC_ALIASES:
            needle = " " + alias + " "
            if needle in normalized:
                length = len(alias.split())
                if length < longest: break
                longest = length
                for ticker in tickers:
                    if ticker not in found: found.append(ticker)
        if found:
            return ", ".join(found[:5])
    return ""

def classify(title, summary):
    text = (title + " " + summary).lower()
    critical = r"complete response letter|clinical hold|failed to meet (?:the )?(?:primary|co-primary)(?: endpoint)?|did not meet (?:the )?(?:primary|co-primary)(?: endpoint)?|study stopped for futility|trial terminated for futility|trading halt"
    if re.search(critical, text): return "CRITICAL"
    # Announced/priced equity issuance is a direct dilution and supply catalyst.
    equity_offering = r"(?:announces?|announced|prices?|priced|launches?|launched|enters into|entered into|closes?|closed|completes?|completed).{0,90}(?:registered direct offering|public offering|underwritten offering|follow-on offering|follow on offering|private placement|pipe financing|at-the-market offering|\batm offering\b|equity offering|securities offering)|(?:registered direct offering|public offering|underwritten offering|follow-on offering|follow on offering|private placement|pipe financing|at-the-market offering|\batm offering\b).{0,90}(?:shares|common stock|warrants|securities|\$\s?[\d,.]+)"
    if re.search(equity_offering, text): return "CRITICAL"
    # HIGH requires an explicit action or a positive pivotal study result.
    if re.search(r"\bfda (?:has )?approves?\b|\bfda (?:has )?approved\b|fda grants approval|approved by the fda|receives fda approval", text): return "HIGH"
    human_clinical = re.search(r"\b(?:patients?|participants?|subjects?|people with|clinical trial|clinical study|phase 3 trial)\b", text)
    if human_clinical and re.search(r"phase 3.{0,100}(?:met|achieved|primary endpoint)|(?:met|achieved).{0,50}(?:phase 3 )?(?:primary|co-primary) endpoint|positive topline results? from (?:the )?(?:phase 3|pivotal)|phase 3 trial met its primary endpoint|phase 3.{0,100}(?:reduced|improved|significant(?:ly)? better)|(?:reduced|improved).{0,70}(?:risk|survival|progression).{0,50}phase 3", text) and not LOW_SIGNAL.search(text): return "HIGH"
    if re.search(r"(?:prices?|priced|launches?|announces?|enters into|entered into).{0,55}(?:public offering|registered direct offering|private placement|\batm offering\b)|(?:entered into|enters into|signed|signs|announced).{0,55}(?:definitive )?merger agreement", text): return "HIGH"
    if re.search(r"pdufa (?:target )?(?:date|action date)|advisory committee.{0,50}(?:meeting|vote)|fda advisory committee|fast track designation|breakthrough therapy designation|priority review|orphan drug designation", text): return "MEDIUM"
    clinical_event = re.search(r"(?:phase [123]|clinical trial|clinical study).{0,100}(?:reports?|announces?|presents?|showed|demonstrated|results?|data|reduced|improved|response|survival)|(?:reports?|announces?|presents?).{0,80}(?:phase [123]|clinical data|topline results?)|(?:reduced|improved|demonstrated|achieved).{0,80}(?:risk|survival|progression|response rate|endpoint)", text)
    if clinical_event and not LOW_SIGNAL.search(text) and not re.search(r"preclinical|nonclinical|first patient (?:is )?dosed|patient enrollment|site activation|protocol amendment", text): return "MEDIUM"
    if re.search(r"(?:nda|bla).{0,35}(?:accepted for filing|submission|submitted|filed with)|(?:submits?|submitted|files?|filed).{0,35}\b(?:nda|bla)\b", text): return "MEDIUM"
    if re.search(r"(?:license|licensing|collaboration) agreement", text) and re.search(r"(?:announces?|entered into|signs?|signed|grants?|receives?)", text): return "MEDIUM"
    if LOW_SIGNAL.search(text): return "NORMAL"
    return "NORMAL"

def classify_type(title, summary):
    text = (title + " " + summary).lower()
    for label, pattern in EVENT_TYPES:
        if re.search(pattern, text):
            if label in ("Clinical Data", "Preclinical Data") and LOW_SIGNAL.search(text) and not re.search(r"(?:reports?|announces?|presents?).{0,50}(?:results?|data)|(?:met|missed|achieved).{0,40}endpoint", text):
                continue
            return label
    return "公司/行业动态"


def write_file(name, data):
    tmp = OUT / (name + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(OUT / name)


NASDAQ_NS = "{http://www.nasdaqtrader.com/}"
NASDAQ_SECTOR_CACHE = OUT / "nasdaq_industries.json"
NASDAQ_HALT_INFO = {
    "T1": ("News Pending", 2),
    "T2": ("News Released", 2),
    "T3": ("News Disseminated / Resumption Times", 1),
    "T5": ("Single-Stock Trading Pause", 1),
    "T12": ("Additional Information Requested", 2),
}

def load_nasdaq_sector_cache():
    try:
        return json.loads(NASDAQ_SECTOR_CACHE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}

def is_biopharma_industry(industry):
    value = (industry or "").lower()
    return any(term in value for term in (
        "biotechnology", "pharmaceutical", "biopharma", "biological products",
        "biological product", "drug manufacturers", "drug manufacturer",
        "medicinal chemicals", "in-vitro and in-vivo diagnostic substances",
    ))

def classify_nasdaq_ticker(ticker, cache):
    ticker = (ticker or "").strip().upper()
    if not ticker:
        return False
    if ticker in cache and not cache[ticker].get("classification_error"):
        return bool(cache[ticker].get("biopharma"))
    try:
        response = requests.get(
            f"https://api.nasdaq.com/api/company/{ticker}/company-profile",
            impersonate="chrome",
            proxies={"http": PROXY, "https": PROXY} if PROXY else None,
            headers={"Accept": "application/json, text/plain, */*",
                     "Origin": "https://www.nasdaq.com", "Referer": "https://www.nasdaq.com/"},
            timeout=12,
        )
        if response.status_code != 200:
            raise RuntimeError(f"Nasdaq profile HTTP {response.status_code}")
        data = response.json().get("data") or {}
        def field(name):
            value = data.get(name)
            return value.get("value") if isinstance(value, dict) else value
        industry, sector = field("Industry"), field("Sector")
        result = {"industry": industry, "sector": sector,
                  "biopharma": is_biopharma_industry(industry)}
        cache[ticker] = result
        return result["biopharma"]
    except Exception as exc:
        logging.warning("Nasdaq issuer classification failed for %s: %s", ticker, exc)
        # Fail closed so unrelated or unclassified symbols do not leak into this feed.
        cache[ticker] = {"industry": None, "sector": None, "biopharma": False,
                         "classification_error": str(exc)[:200]}
        return False

def eastern_wall_time(value):
    """Convert Nasdaq's ET wall-clock timestamp, including current US DST rules."""
    local = datetime.strptime(value, "%m/%d/%Y %H:%M:%S")
    march_first = datetime(local.year, 3, 1)
    second_sunday_march = 1 + (6 - march_first.weekday()) % 7 + 7
    nov_first = datetime(local.year, 11, 1)
    first_sunday_nov = 1 + (6 - nov_first.weekday()) % 7
    dst_start = datetime(local.year, 3, second_sunday_march, 2)
    dst_end = datetime(local.year, 11, first_sunday_nov, 2)
    offset = -4 if dst_start <= local < dst_end else -5
    return local.replace(tzinfo=timezone(timedelta(hours=offset), "EDT" if offset == -4 else "EST"))

def parse(data, globe, nasdaq=False):
    items = ET.fromstring(data).findall("channel/item")
    if not items:
        raise ValueError("Empty or invalid RSS")
    for item in items:
        if nasdaq:
            symbol = (item.findtext(NASDAQ_NS + "IssueSymbol") or item.findtext("title") or "").strip().upper()
            reason = (item.findtext(NASDAQ_NS + "ReasonCode") or "").strip().upper()
            halt_date = (item.findtext(NASDAQ_NS + "HaltDate") or "").strip()
            halt_time = (item.findtext(NASDAQ_NS + "HaltTime") or "").strip()
            issue = (item.findtext(NASDAQ_NS + "IssueName") or "").strip()
            label, priority = NASDAQ_HALT_INFO.get(reason, ("Trading Halt", 1))
            stamp_text = f"{halt_date} {halt_time.split('.')[0]}"
            try:
                stamp = eastern_wall_time(stamp_text)
            except ValueError:
                stamp = parsedate_to_datetime(item.findtext("pubDate"))
            code_names = {"T1": "News Pending", "T2": "News Released", "T3": "News Disseminated / Resumption Times"}
            title = f"Nasdaq {reason or 'Halt'} — {symbol}: {code_names.get(reason, label)}"
            summary_parts = [f"Symbol: {symbol}", f"Issuer: {issue}" if issue else "",
                             f"Reason code: {reason}", f"Halt time (ET): {halt_date} {halt_time}"]
            for key, label_text in (("ResumptionDate", "Resumption date"),
                                    ("ResumptionQuoteTime", "Quotes resume"),
                                    ("ResumptionTradeTime", "Trading resumes")):
                value = item.findtext(NASDAQ_NS + key)
                if value: summary_parts.append(f"{label_text}: {value}")
            summary = " · ".join(x for x in summary_parts if x)
            key = f"nasdaq:{halt_date}:{halt_time}:{symbol}:{reason}"
            link = "https://www.nasdaqtrader.com/Trader.aspx?id=TradeHalts"
            event_type = reason or "HALT"
            event_category = f"Nasdaq {reason} · {label}" if reason else "Nasdaq Trading Halt"
            yield (key, int(stamp.timestamp()), "en", symbol, title, link, summary,
                   event_type, priority, event_category)
            continue
        link = item.findtext("link", "").strip()
        title = item.findtext("title", "").strip()
        if not title or not link.startswith(("https://", "http://")):
            raise ValueError("Missing title or invalid article link")
        key = item.findtext(DC + "identifier") if globe else None
        key = "gnw:" + key if key else link
        lang = item.findtext(DC + "language", "en")
        stocks = ", ".join(c.text for c in item.findall("category")
                           if c.get("domain", "").endswith("/stock") and c.text)
        summary = re.sub(r"<[^>]+>", " ", item.findtext("description", ""))
        summary = re.sub(r"\s+", " ", html.unescape(summary)).strip()
        stocks = extract_tickers(title, summary, stocks)
        event = classify(title, summary)
        event_type = classify_type(title, summary)
        priority = {"NORMAL": 0, "MEDIUM": 1, "HIGH": 2, "CRITICAL": 3}[event]
        stamp = parsedate_to_datetime(item.findtext("pubDate"))
        if not stamp.tzinfo:
            stamp = stamp.replace(tzinfo=timezone.utc)
        yield key, int(stamp.timestamp()), lang, stocks, title, link, summary, event, priority, event_type


def refresh(db, feed):
    name = feed.get("text")
    globe = name.startswith("GlobeNewswire")
    for attempt in range(3):
        try:
            response = requests.get(
                feed.get("xmlUrl"),
                impersonate="chrome",
                proxies={"http": PROXY, "https": PROXY} if PROXY else None,
                timeout=25,
            )
            if response.status_code != 200:
                raise RuntimeError(f"HTTP {response.status_code}")
            data = response.content
            break
        except Exception:
            if attempt == 2:
                raise
            time.sleep(attempt + 1)
    is_nasdaq = name == "Nasdaq Trader Halts"
    rows = list(parse(data, globe, is_nasdaq))
    filtered = 0
    if is_nasdaq:
        sector_cache = load_nasdaq_sector_cache()
        accepted = []
        for row in rows:
            if classify_nasdaq_ticker(row[3], sector_cache):
                accepted.append(row)
            else:
                filtered += 1
        rows = accepted
        write_file(NASDAQ_SECTOR_CACHE.name,
                   json.dumps(sector_cache, ensure_ascii=False, indent=2).encode("utf-8"))
        # Remove previously stored rows that are now known to be outside the
        # biopharma universe, including rows from before this filter existed.
        bio_tickers = [symbol for symbol, details in sector_cache.items()
                       if details.get("biopharma")]
        if bio_tickers:
            placeholders = ",".join("?" for _ in bio_tickers)
            with db:
                db.execute(f"DELETE FROM articles WHERE source=? AND stocks NOT IN ({placeholders})",
                           [name, *bio_tickers])
        else:
            with db:
                db.execute("DELETE FROM articles WHERE source=?", (name,))
    before = db.execute("SELECT count(*) FROM articles").fetchone()[0]
    source_label = (name.split(" Biotechnology")[0].split(" Pharmaceuticals")[0]
                    if name.startswith(("GlobeNewswire", "PR Newswire")) else name)
    with db:
        db.executemany("""INSERT INTO articles(id,published,lang,stocks,title,link,source,summary,event_type,priority,event_category) VALUES(?,?,?,?,?,?,?,?,?,?,?)
          ON CONFLICT(id) DO UPDATE SET published=excluded.published,
          lang=excluded.lang, stocks=excluded.stocks, title=excluded.title, link=excluded.link,
          summary=excluded.summary, event_type=excluded.event_type, priority=excluded.priority,event_category=excluded.event_category
          WHERE excluded.lang='en' OR articles.lang!='en'""",
          [(*row[:6], source_label, *row[6:]) for row in rows])
    added = db.execute("SELECT count(*) FROM articles").fetchone()[0] - before
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-")
    write_file(safe_name + ".xml", data)
    result = f"HTTP 200 / {len(rows)} items / {added} new"
    if is_nasdaq:
        result += f" / {filtered} non-biopharma halts filtered"
    return result


def render(db, status):
    lines = ['<!doctype html><meta charset="utf-8"><meta http-equiv="refresh" content="60">',
             '<title>Biopharma News</title><style>body{background:#101722;color:#ccd6df;font:16px system-ui;max-width:1100px;margin:auto;padding:2em}a{color:#80d8ff;text-decoration:none}a:hover{text-decoration:underline}p{border-top:1px solid #344050;padding-top:12px}small{color:#a5b6c9}</style>',
             '<h2>Biopharma News</h2>', 'Last run (local): ' + str(datetime.now().astimezone().isoformat(timespec="seconds"))]
    for name, result in status.items():
        lines.append("<br>" + html.escape(name + " - " + result))
    for stamp, source, stocks, title, link in db.execute(
            "SELECT published, source, stocks, title, link FROM articles ORDER BY published DESC, id DESC LIMIT 500"):
        local = datetime.fromtimestamp(stamp).strftime("%Y-%m-%d %H:%M")
        lines.append(f'<p><small>{local} &nbsp; {html.escape(source)} &nbsp; {html.escape(stocks)}</small><br>'
                     f'<a target="_blank" rel="noopener" href="{html.escape(link)}">{html.escape(title)}</a></p>')
    write_file("index.html", "\n".join(lines).encode())


def main():
    opml = ET.parse(ROOT / "biotech.opml")
    feeds = (opml.findall("./body/outline[@text='Company releases']/outline[@xmlUrl]") +
             opml.findall("./body/outline[@text='Trading']/outline[@xmlUrl]"))
    db = sqlite3.connect(OUT / "news.sqlite3")
    db.execute("""CREATE TABLE IF NOT EXISTS articles(id TEXT PRIMARY KEY,published INTEGER,
                  lang TEXT,stocks TEXT,title TEXT,link TEXT,source TEXT,summary TEXT DEFAULT '',
                  is_read INTEGER DEFAULT 0, is_starred INTEGER DEFAULT 0,event_type TEXT DEFAULT 'NORMAL',priority INTEGER DEFAULT 0,event_category TEXT DEFAULT '公司/行业动态')""")
    cols = {r[1] for r in db.execute("PRAGMA table_info(articles)")}
    for name, declaration in (("summary", "TEXT DEFAULT ''"),
                              ("is_read", "INTEGER DEFAULT 0"),
                              ("is_starred", "INTEGER DEFAULT 0"), ("event_type", "TEXT DEFAULT 'NORMAL'"), ("priority", "INTEGER DEFAULT 0"), ("event_category", "TEXT DEFAULT '公司/行业动态'")):
        if name not in cols:
            db.execute(f"ALTER TABLE articles ADD COLUMN {name} {declaration}")
    status = {}
    for feed in feeds:
        name = feed.get("text")
        try:
            status[name] = refresh(db, feed)
        except Exception as exc:
            status[name] = "ERROR " + str(exc).splitlines()[0]
        logging.info("%s %s", name, status[name])
    render(db, status)
    db.close()
    return int(not feeds or any(s.startswith("ERROR") for s in status.values()))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        logging.exception("Refresh failed")
        sys.exit(1)
