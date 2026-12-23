"""Windows: py -m pip install -r requirements.txt
Put one URL or domain per line in input.txt beside this script.
Run: py website_scanner.py
"""

import csv
import unicodedata
import json
import http.client
import random
import re
import time
import os
import sqlite3
import sys
import tempfile
import shutil
from datetime import date
from decimal import Decimal, InvalidOperation
from threading import Lock
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from collections import Counter
from contextlib import closing
from itertools import islice
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, unquote, urljoin, urlsplit
from urllib.request import Request, urlopen

import dns.exception
import dns.resolver
from bs4 import BeautifulSoup
from langdetect import DetectorFactory, LangDetectException, detect_langs

import platform
import signal


DetectorFactory.seed = 0
BASE = Path(__file__).resolve().parent
RESULTS_DIR = BASE
PAGE_LIMIT = 10
THREADS = 10
BLOCKED_EMAILS = frozenset({"interested@domainmarket.com"})
SUPPLIER_EXCLUDED_DOMAINS = frozenset(
    {"23andme.org", "1vs1.academy", "4man.academy", "shinerlawgroup.com"}
)
LANGUAGE_LOCK = Lock()
# Domains explicitly rejected by the user. Add further domains here.
BLOCKED_DOMAINS = frozenset(
    "hg6555.com hg6543c1.com hg6588.com hg65hd.com hg660088.com hg66271.com hg66321.com hg66631.com hg66511.com hg66621.com hg6659.com hg66628.com hg66558.com hg6668a.com hg666a.com hg6677.com hg6668cc.com hg66880.com hg66881.com hg66882.com hg66883.com hg66884.com hg66885.com hg66886.com hg66887.com 0001.com".split()
)
EMAIL = re.compile(r"[\w.%+\-]+@[\w.\-]+\.[a-z]{2,63}\b", re.I)

CONTACT = r"contact|kontakt|contato|contatti|contacto|impressum|联系我们|お問い合わせ|اتصل بنا|контакт|iletişim"
CATALOG = r"products?|services?|catalog|shop|store|produits?|produits|productos?|produtos?|prodott[io]|produkt|leistungen|usługi|servicios?|serviços?|servizi|产品|服务|製品|サービス|продукт|услуг|ürün|منتجات|خدمات"
EVENT = r"\b(?:expo\w*|events?|trade[ -]?(?:shows?|fairs?|rooms?)|b2b meetings?|exhibitions?|fairs?|targi|wydarzeni\w*|messen?|veranstaltungen?|salons? professionnels?|foires?|événements?|ferias?|eventos?|feiras?|fiere?|выстав\w*|fuar\w*)\b|展会|博览会|展示会|معرض"
B2B_EVENT = (
    r"\b(?:summits?|expo(?:s|sition)?|trade[ -]?(?:shows?|fairs?|rooms?)|"
    r"business conferences?|industry conferences?|industrial exhibitions?|"
    r"b2b (?:events?|meetings?|conferences?)|congress(?:es)?|"
    r"targi|szczyt|kongres|fachmesse|messen?|gipfel|"
    r"salon professionnel|salons professionnels|sommet|"
    r"feria comercial|cumbre|feira comercial|fiera|выставка|саммит|fuar)\b"
    r"|博览会|展览会|展会|峰会|展示会|サミット|معرض|قمة"
)
EVENT_SERVICE = (
    r"\b(?:event|exhibition|summit|expo|trade show)[ -]?(?:temporary[ -])?(?:internet|wi[ -]?fi|"
    r"catering|staffing|photography|equipment hire|stand design|services|support)\b|"
    r"\b(?:services|solutions|internet|wi[ -]?fi) for (?:events|exhibitions|summits)\b"
)
EVENT_DATE = re.compile(
    r"\b20\d{2}-\d{2}-\d{2}\b|"
    r"\b\d{1,2}[./]\d{1,2}[./]20\d{2}\b|"
    r"\b(?:\d{1,2}(?:[-–]\d{1,2})?\s+)?"
    r"(?:January|February|March|April|May|June|July|August|September|October|November|December|"
    r"Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec|"
    r"stycznia|lutego|marca|kwietnia|maja|czerwca|lipca|sierpnia|września|października|listopada|grudnia|"
    r"Januar|Februar|März|Mai|Juni|Juli|Oktober|Dezember|"
    r"janvier|février|mars|avril|mai|juin|juillet|août|septembre|octobre|novembre|décembre)"
    r"\s+(?:\d{1,2}(?:[-–]\d{1,2})?[,]?\s+)?20\d{2}\b|"
    r"20\d{2}年\d{1,2}月\d{1,2}日",
    re.I,
)


EVENT_ORGANISER = (
    r"\b(?:we (?:organise|organize|host|produce|manage) (?:your |our |the |b2b |business )?"
    r"(?:events?|conferences?|exhibitions?|summits?|trade shows?)|"
    r"(?:let us|we can) manage your event|"
    r"our (?:industry leading |industry-leading |CPD certified |annual |international )?"
    r"(?:exhibitions|conferences|trade shows|summits)|"
    r"we are (?:an? |the )?(?:leading )?event (?:organiser|organizer|management company))\b|"
    r"\b(?:organizujemy (?:targi|konferencje)|nous organisons des (?:salons|conférences)|"
    r"wir organisieren (?:messen|konferenzen))\b|我们主办展会|我们举办会议"
)


def event_organiser_evidence(text):
    for sentence in re.split(r"(?<=[.!?。])\s+|[\r\n]+", text):
        sentence = clean(sentence)
        if matches(r"\b(?:we (?:do not|don't)|we are not)\b", sentence):
            continue
        if not matches(EVENT_SERVICE, sentence) and matches(EVENT_ORGANISER, sentence):
            return sentence[:600]
    return ""


def actual_event(name, context, start_date="", source=""):
    if not isinstance(name, str):
        return None
    name = clean(name)
    if not 5 <= len(name) <= 180:
        return None
    if matches(
        r"^(?:upcoming |past |our |all )?(?:events?|summits?|expos?|trade shows?|trade fairs?|conferences?)$",
        name,
    ):
        return None
    if matches(EVENT_SERVICE, name) or not matches(B2B_EVENT, name + " " + context):
        return None
    if start_date:
        try:
            date.fromisoformat(str(start_date)[:10])
        except ValueError:
            return None
        event_date = str(start_date)
    else:
        found = EVENT_DATE.search(context)
        if not found:
            return None
        event_date = found.group()
    return {
        "name": name,
        "date": event_date,
        "source": source,
        "evidence": clean(context)[:600],
    }


RULES = {
    "Casino / Gambling": (
        r"\b(?:casinos?|kasinos?|kasyno|kasyna|gambling|sportsbook|sports betting|"
        r"online slots|slot machines|bookmakers?|togel|judi online|slot gacor|bandar togel|situs slot|zakłady bukmacherskie|"
        r"glücksspiel|sportwetten|jeux d'argent|paris sportifs|"
        r"apuestas deportivas|juegos de azar|apostas esportivas|"
        r"jogos de azar|scommesse sportive|gioco d'azzardo|"
        r"казино|азартные игры|ставки на спорт|kumarhane|bahis)\b"
        r"|PG国际|PG國際|カジノ|オンライン賭博|카지노|온라인 도박|赌场|賭場|博彩|百家乐|百家樂|"
        r"真人娱乐|真人娛樂|体育投注|體育投注|كازينو|القمار"
    ),
    "Manufacturing": r"manufactur\w*|fabricant|fabricación|fabricação|fabbric\w*|hersteller|producent|производител\w*|制造|製造|üretici|تصنيع",
    "Production": r"production|produkcja|produktion|producción|produção|produzione|производство|生产|生産|üretim|إنتاج",
    "Wholesale": r"wholesal\w*|grossist\w*|großhandel|hurtown\w*|mayorista|atacad\w*|ingrosso|оптов\w*|批发|卸売|toptan|الجملة",
    "E-commerce": r"e[ -]?commerce|online shop|add to cart|sklep internetowy|do koszyka|warenkorb|boutique en ligne|tienda online|loja online|carrello|网上商店|カートに入れる|интернет-магазин|متجر إلكتروني",
    "Trading": r"trading|import[- ]export|importer|exporter|handel|comercio exterior|commerce international|贸易|貿易|торгов\w*|dış ticaret|تجارة",
    "Retail": r"retail|detailhandel|einzelhandel|sprzedaż detaliczna|minorista|varejo|零售|小売",
    "Distribution": r"distribut\w*|dystrybuc\w*|distribuci\w*|distribui\w*|经销",
    "Real estate": r"real estate|property management|commercial brokerage|nieruchomości|immobilier",
    "Telecommunications": r"telecoms?|telephony|business broadband|leased lines|structured cabling",
    "Installation services": r"we install|our installers|installation services|usługi montażowe",
    "Construction": r"construction|budownictwo|construcci\w*|construção|bauunternehmen|建筑|建設",
    "Logistics": r"logistics|logist\w*|freight|spedycja|物流",
    "Technology": r"software|saas|oprogramowanie|logiciel|informatique|软件|ソフトウェア",
    "Healthcare": r"healthcare|clinic\w*|klinika|salud|医院|医療",
    "Food and beverage": r"food and beverage|restaurant\w*|żywność|alimentos|食品",
    "Agriculture": r"agricultur\w*|rolnictwo|landwirtschaft|农业|農業",
    "Finance": r"banking|insurance|investment management|ubezpieczenia|assurance|金融",
    "Education": r"education|university|universit\w*|edukacja|培训|教育",
    "Professional services": r"consulting|consultoría|doradztwo|beratung|conseil|咨询",
}
FABRICATION_CLAIM = (
    r"\b(?:we|our (?:expert |skilled |in-house )?(?:team|installers|craftsmen))\s+"
    r"(?:(?:can|also)\s+)?(?:design(?:,| and)?\s+)?"
    r"(?:fabricate|custom[- ]make|manufacture)\b"
)
# Require self-descriptions, not mentions of customers, industries or suppliers.
SUPPLIER_RULES = {
    "Manufacturing": (
        r"\b(?:we\s+(?:also\s+)?(?:design and )?manufacture|"
        r"we are (?:a |an |the )?(?:leading |specialist |specialized |global )?manufacturer|"
        r"our company (?:manufactures|is a manufacturer))\b|"
        r"\b(?:wir produzieren|wir fertigen|nous fabriquons|somos fabricantes|"
        r"siamo produttori|jesteśmy producentem|produkujemy)\b|我们制造|本公司生产"
    ),
    "Factories": (
        r"\b(?:our (?:own )?(?:factory|factories|manufacturing plant)|"
        r"we (?:own|operate) (?:a |our |the )?(?:factory|factories|manufacturing plant))\b|"
        r"\b(?:nasza fabryka|naszej fabryce|notre usine|nos usines|unsere fabrik|"
        r"nuestra fábrica|nostra fabbrica)\b|我们的工厂|自有工厂"
    ),
    "Wholesalers": (
        r"\b(?:we are (?:a |the )?(?:leading |specialist )?wholesaler|"
        r"we wholesale|our wholesale (?:business|warehouse)|"
        r"we sell[^.!?]{0,100}\b(?:at wholesale|wholesale prices|wholesale pricing))\b|"
        r"\b(?:jesteśmy hurtownią|vente en gros|somos mayoristas|"
        r"siamo grossisti|wir sind großhändler)\b|我们批发|本公司批发"
    ),
    "Bulk sellers": r"\b(?:we (?:sell|supply)[^.!?]{0,80}in bulk|we accept bulk orders|our bulk sales)\b|sprzedajemy hurtowo|我们批量销售",
    "Producers": r"\b(?:we produce|we are (?:a |the )?(?:leading )?producer|our company produces)\b|\b(?:nous produisons|jesteśmy producentem|somos productores)\b|我们生产|本公司生产",
    "Small sellers": r"\b(?:we are (?:a |an )?(?:small|independent) (?:retailer|shop|seller)|our (?:small|independent) (?:shop|retail business))\b|jesteśmy małym sklepem",
}
SUPPLIER_RULES["Manufacturing"] += "|" + FABRICATION_CLAIM
SUPPLIER_RULES["Producers"] += "|" + FABRICATION_CLAIM
COUNTRIES = dict(
    pair.split(":", 1)
    for pair in (
        "pl:Poland,de:Germany,uk:United Kingdom,fr:France,es:Spain,it:Italy,pt:Portugal,"
        "br:Brazil,cn:China,jp:Japan,kr:South Korea,in:India,ca:Canada,us:United States,"
        "au:Australia,at:Austria,ch:Switzerland,nl:Netherlands,be:Belgium,cz:Czechia,"
        "sk:Slovakia,ua:Ukraine,tr:Türkiye,ae:United Arab Emirates,sa:Saudi Arabia,"
        "se:Sweden,no:Norway,dk:Denmark,fi:Finland,mx:Mexico,ru:Russia,za:South Africa"
    ).split(",")
)
FIELDS = (
    "website",
    "final_url",
    "company_name",
    "address",
    "company_source",
    "data_notes",
    "category_score",
    "emails",
    "contact_forms",
    "whatsapp",
    "telegram",
    "website_chat",
    "primary_category",
    "categories",
    "supplier_types",
    "supplier_evidence",
    "supplier_exclusion_reason",
    "products_services",
    "product_names",
    "service_names",
    "digital_product_names",
    "product_types",
    "product_details",
    "country",
    "country_source",
    "primary_language",
    "languages",
    "available_languages",
    "language_detection",
    "event_company",
    "event_company_evidence",
    "event_detected",
    "events",
    "event_details",
    "pages_scanned",
)
NOTWORKING_FIELDS = (
    "website",
    "scan_status",
    "scan_error",
    "final_url",
    "primary_language",
    "languages",
    "country",
    "pages_scanned",
)


LANGUAGE_NAMES = dict(
    pair.split(":", 1)
    for pair in (
        "en:English,pl:Polish,de:German,fr:French,es:Spanish,pt:Portuguese,it:Italian,"
        "zh:Chinese,ja:Japanese,ko:Korean,ru:Russian,uk:Ukrainian,ar:Arabic,"
        "tr:Turkish,vi:Vietnamese,id:Indonesian,ms:Malay,nl:Dutch,sv:Swedish,"
        "da:Danish,no:Norwegian,fi:Finnish,cs:Czech,sk:Slovak,hu:Hungarian,"
        "ro:Romanian,bg:Bulgarian,el:Greek,he:Hebrew,hi:Hindi,th:Thai,"
        "fa:Persian,ur:Urdu,bn:Bengali,ta:Tamil,te:Telugu,mr:Marathi,"
        "gu:Gujarati,kn:Kannada,ml:Malayalam,ne:Nepali,pa:Punjabi,"
        "af:Afrikaans,ca:Catalan,cy:Welsh,et:Estonian,hr:Croatian,"
        "lt:Lithuanian,lv:Latvian,mk:Macedonian,sl:Slovenian,"
        "so:Somali,sq:Albanian,sw:Swahili,tl:Filipino,sr:Serbian"
    ).split(",")
)


def language_code(value):
    code = str(value).strip().lower().replace("_", "-").split("-")[0]
    return code if re.fullmatch(r"[a-z]{2,3}", code) else ""


def language_label(code):
    return f"{LANGUAGE_NAMES.get(code, code)} ({code})" if code else "Unknown"


def page_language(text, declared, metadata_declared=""):
    best_candidate = ""
    if len(text) >= 80:
        try:
            with LANGUAGE_LOCK:
                candidates = detect_langs(text[:10000])
            if candidates:
                best_candidate = language_code(candidates[0].lang)
            # Prefer a strong text result, then explicit page metadata.
            # If metadata is absent, retain the detector's best guess rather
            # than discarding every result below an arbitrary cutoff.
            if candidates and candidates[0].prob >= 0.65:
                return language_code(candidates[0].lang), "Visible text"
        except LangDetectException:
            pass
    declared = language_code(declared)
    if declared:
        return declared, "HTML language declaration"
    metadata_declared = language_code(metadata_declared)
    if metadata_declared:
        return metadata_declared, "Page language metadata"
    if best_candidate:
        return best_candidate, "Visible text (low confidence)"
    return "", "Insufficient text or uncertain detection"


def matches(pattern, value):
    return re.search(pattern, value, re.I)


def clean(value):
    return " ".join(value.split())


def schema_nodes(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from schema_nodes(child)
    elif isinstance(value, list):
        for child in value:
            yield from schema_nodes(child)


def fetch(url):
    request = Request(
        url,
        headers={
            "User-Agent": "WebsiteBusinessScanner/1.0",
            "Accept": "text/html,application/xhtml+xml",
        },
    )
    with urlopen(request, timeout=12) as response:
        if response.headers.get_content_type() not in {
            "text/html",
            "application/xhtml+xml",
        }:
            raise ValueError("Response is not HTML")
        return response.geturl(), BeautifulSoup(
            response.read(2_000_000),
            "html.parser",
            from_encoding=response.headers.get_content_charset(),
        )


def blocked_reason(site):
    parsed = urlsplit(site if "://" in site else "https://" + site)
    host = (parsed.hostname or "").lower().rstrip(".")
    broker_domains = (
        "domainmarket.com",
        "sedo.com",
        "afternic.com",
        "hugedomains.com",
        "dan.com",
        "atom.com",
        "undeveloped.com",
    )
    if any(host == domain or host.endswith("." + domain) for domain in broker_domains):
        return f"Domain marketplace: {host}"
    parts = host.split(".")
    for index in range(len(parts)):
        domain = ".".join(parts[index:])
        if domain in BLOCKED_DOMAINS:
            return f"User exclusion list: {domain}"
    return ""


def whatsapp_contact(href, label=""):
    """Return a deduplicated direct-contact URL, excluding sharing and channels."""
    if matches(
        r"\b(?:share|sharing|compartir|compartilhar|partager|teilen|udostępnij|поделиться)\b|分享|共有",
        label,
    ):
        return ""
    try:
        parsed = urlsplit(href)
    except ValueError:
        return ""
    host = (parsed.hostname or "").lower().removeprefix("www.")
    path = unquote(parsed.path).rstrip("/")
    query = parse_qs(parsed.query)
    phone = ""
    if parsed.scheme.lower() == "whatsapp":
        if (parsed.netloc or path.strip("/")).lower() != "send":
            return ""
        phone = query.get("phone", [""])[0]
    elif parsed.scheme.lower() in {"http", "https"}:
        if host == "wa.me":
            # WhatsApp Business short links open a direct conversation.
            if re.fullmatch(r"/message/[A-Za-z0-9]+", path):
                return "https://wa.me" + path
            phone = path.lstrip("/")
        elif (
            host in {"api.whatsapp.com", "web.whatsapp.com", "whatsapp.com"}
            and path == "/send"
        ):
            phone = query.get("phone", [""])[0]
        else:
            return ""
    else:
        return ""
    phone = re.sub(r"[+\s().-]", "", phone)
    if not re.fullmatch(r"[1-9][0-9]{6,14}", phone):
        return ""
    return "https://wa.me/" + phone


def chat_integration(sources, inline_scripts, button_labels):
    provider_hosts = {
        "embed.tawk.to",
        "widget.intercom.io",
        "js.driftt.com",
        "code.tidio.co",
        "client.crisp.chat",
        "embed.livechatinc.com",
        "wchat.freshchat.com",
        "wchat.eu.freshchat.com",
        "v2.zopim.com",
        "salesiq.zoho.com",
        "widget.replain.cc",
        "chat.chatra.io",
    }
    for source in sources:
        try:
            parsed = urlsplit(
                source if not source.startswith("//") else "https:" + source
            )
        except ValueError:
            continue
        host = (parsed.hostname or "").lower()
        if host in provider_hosts:
            return True
        if host == "widgets.leadconnectorhq.com" and "chat" in parsed.path.lower():
            return True
    for script in inline_scripts:
        if matches(
            r"\b(?:Tawk_API|CRISP_WEBSITE_ID|intercomSettings|tidioChatApi|chatwootSettings)\b",
            script,
        ):
            return True
        if matches(
            r"\bfcWidget\.init\s*\(|\$chatwoot\.run\s*\(|\$zoho\.salesiq", script
        ):
            return True
    return any(
        matches(
            r"^(?:live chat|start (?:a )?chat|chat with us|open chat|chat now|czat na żywo|在线客服)$",
            clean(label),
        )
        for label in button_labels
    )


def supplier_claims(text, company_name=""):
    # Company-named declarations can be normalized to first-person declarations.
    if company_name:
        text = re.sub(
            re.escape(company_name) + r"\s+is\s+",
            "we are ",
            text,
            flags=re.I,
        )
    claims = {}
    for sentence in re.split(r"(?<=[.!?。])\s+|[\r\n]+", text):
        sentence = clean(sentence)
        if not sentence or len(sentence) > 1200:
            continue
        if matches(
            r"\b(?:we (?:do not|don't|never)|we are not|not a manufacturer)\b", sentence
        ):
            continue
        for role, pattern in SUPPLIER_RULES.items():
            if matches(pattern, sentence):
                claims.setdefault(role, sentence[:600])
        fabrication = r"(?:structural steel|steel|metal|glass|ornamental metal|miscellaneous metal) fabrication"
        own_fabrication = rf"\b(?:our|we (?:provide|offer|speciali[sz]e in))\s+(?:custom )?{fabrication}\b"
        named_fabrication = ""
        if company_name:
            named_fabrication = (
                rf"\b{fabrication}(?: and erection)?\s+(?:from|by)\s+{re.escape(company_name)}"
                rf"|{re.escape(company_name)}\s+(?:fabricates|manufactures)\b"
            )
        if matches(own_fabrication, sentence) or (
            named_fabrication and matches(named_fabrication, sentence)
        ):
            for role in ("Manufacturing", "Producers"):
                claims.setdefault(role, sentence[:600])
    return claims


def business_content(page):
    # Keep contact extraction on the original page and classify a cleaned copy.
    content = BeautifulSoup(
        str(
            page.find("main") or page.find(attrs={"role": "main"}) or page.body or page
        ),
        "html.parser",
    )
    for tag in content.select(
        "nav, header, footer, aside, form, script, style, blockquote, [role=navigation]"
    ):
        tag.decompose()
    for tag in content.find_all(
        attrs={"class": re.compile(r"testimonial|review|menu|cookie|breadcrumb", re.I)}
    ):
        tag.decompose()
    return content


PRODUCT_PATH = (
    r"/(?:products?|product-page|showproducts|produkt[ey]?|produits?|productos?)/[^/]+"
)
PURCHASE_ACTION = r"add to (?:cart|basket)|buy now|do koszyka|ajouter au panier|in den warenkorb|añadir al carrito|加入购物车|立即购买"
PRODUCT_ENQUIRY = (
    r"product (?:inquiry|enquiry|consultation)|request (?:a )?(?:quote|quotation)|"
    r"get (?:a )?quote|enquire now|inquire now|zapytaj o produkt|"
    r"demander un devis|angebot anfordern|solicitar presupuesto|产品咨询|询价"
)


def valid_listing_name(name):
    if not isinstance(name, str) or not 3 <= len(clean(name)) <= 180:
        return False
    return not matches(
        r"^(?:home|welcome|shop(?: now| with us now)?|our products|products?|services?|"
        r"catalog(?:ue)?|all products|featured products|related products|best sellers|"
        r"manufacturing|wholesale|retail|production|contact us|about us|"
        r"produkty|usługi|produits|productos|产品|服务)$",
        clean(name),
    )


def selected_listings(products, details):
    selected = []
    seen = set()
    for name, score in products.most_common():
        key = clean(name).casefold()
        if key in seen or not valid_listing_name(name):
            continue
        detail = details.get(name)
        if not detail:
            continue
        selected.append(detail)
        seen.add(key)
        if len(selected) == 10:
            break
    return selected


def catalogue_product(name, description, url, page_text):
    if not matches(PRODUCT_PATH, unquote(urlsplit(url).path)):
        return None
    if not valid_listing_name(name) or len(description) < 30:
        return None
    if matches(rf"^(?:{CATALOG})$|{CONTACT}|{EVENT}", name):
        return None
    enquiry = matches(PRODUCT_ENQUIRY, page_text)
    purchase = matches(PURCHASE_ACTION, page_text)
    if not enquiry and not purchase:
        return None
    return {
        "name": name,
        "description": description[:600],
        "source": url,
        "product_type": "Product",
        "sales_method": "Online checkout"
        if purchase
        else "Product enquiry / quotation",
        "sales_evidence": (purchase or enquiry).group(),
        "extraction": "Product-detail page",
    }


# Classify the offer itself, not industries mentioned as customers.
EDUCATION_OFFER = (
    r"\b(?:courses?|lessons?|tuition|exam[ -]?prep|question banks?|practice questions?|"
    r"coaching|e-learning|online learning|webinars?|masterclasses?|"
    r"training (?:programs?|programmes?|sessions?|lessons?)|"
    r"kurs(?:y|ow|e|en)?|szkoleni\w*|lekcj\w*|cours|formation en ligne|"
    r"cursos?|aulas?|lezioni|corsi|unterricht|schulung\w*|\w*mitgliedschaft|"
    r"membership|memberships)\b|"
    r"课程|課程|培训|培訓|美甲基礎班|創業系統|"
    r"دوره|آموزش|یادگیری|دورات|دورة|تعليم|تدريب|"
    r"\b(?:курсы|обучение|уроки|egitim|dersleri)\b"
)
EDUCATION_ORG = (
    r"\b(?:academy|academies|university|school|college|"
    r"training (?:centre|center|institute)|learning (?:centre|center|platform)|"
    r"e-learning|online learning|akademia|akademie|academie|academia|"
    r"universite|szkola)\b|学院|學院|培训中心|培訓中心|"
    r"اكاديمية|اكادمية|اكاييمية|اكاي مية|آموزشی|اموزشی"
)


def education_text(value):
    # Remove accents, Arabic vocalisation and decorative tatweel.
    value = unicodedata.normalize("NFKD", str(value)).casefold()
    return "".join(c for c in value if not unicodedata.combining(c) and c != "ـ")


def educational_offer(detail):
    title = education_text(detail.get("name", ""))
    description = education_text(detail.get("description", ""))
    return bool(
        re.search(EDUCATION_OFFER, title)
        or re.search(
            r"(?:access to|enrol in|enroll in|learn with|includes? (?:all )?) "
            r"(?:our )?(?:courses|lessons|training)|"
            r"education gift card|gift card.{0,60}courses|"
            r"دوره اموزشی|دوره آموزشی",
            description,
        )
    )


def offer_kind(detail):
    """Schema Product can describe services or digital access as well as goods."""
    declared = detail.get("product_type", "")
    name = clean(str(detail.get("name", "")))
    if matches(RULES["Casino / Gambling"], name):
        return "Gambling"
    if declared in {"Service", "SoftwareApplication"}:
        return declared
    if educational_offer(detail):
        return "Digital product"
    physical_item = matches(
        r"\b(?:machines?|equipment|devices?|tools?|kits?|sprays?|powders?|"
        r"detergents?|brushes|books?|printed guides?|workbooks?|manuals?)\b",
        name,
    )
    if not physical_item and matches(
        r"\b(?:exam[ -]?prep|question bank|practice questions?|online courses?|"
        r"digital downloads?|e-?books?|software subscriptions?|membership access)\b|"
        r"kurs online|pytania egzaminacyjne|在线课程|题库",
        name,
    ):
        return "Digital product"
    if not physical_item and matches(
        r"\b(?:(?:air[ -]?duct|ductwork|dryer[ -]?vent|carpet|house|office|window) cleaning|"
        r"cleaning (?:&|and) repairs?|personal training|strength training|"
        r"training lessons?|private lessons?|coaching sessions?|consultations?|"
        r"legal (?:advice|representation|services)|personal injury (?:claim|lawyer|attorney)|"
        r"repair services?|installation services?|service appointments?)\b|"
        r"usługi sprzątania|trening personalny|cours particuliers|清洁服务|私人教练",
        name,
    ):
        return "Service"
    return declared


def product_seller_evidence(product_details):
    """A priced product offer establishes a seller role, independent of industry."""
    for detail in product_details.values():
        if offer_kind(detail) not in {"Product", "ProductGroup"}:
            continue
        if not detail.get("name") or not detail.get("source"):
            continue
        if detail.get("sales_method") in {
            "Product enquiry / quotation",
            "Online checkout",
        } and detail.get("sales_evidence"):
            return {
                "text": f"Product offered: {detail['name']}; {detail['sales_evidence']}",
                "source": detail["source"],
                "basis": "Product-detail page with " + detail["sales_method"],
            }
        if not re.fullmatch(r"[A-Z]{3}", str(detail.get("priceCurrency", "")).upper()):
            continue
        try:
            price = Decimal(str(detail.get("price", "")))
        except InvalidOperation:
            continue
        if not price.is_finite() or price < 0:
            continue
        return {
            "text": f"Product offered: {detail['name']}; price {price} {detail['priceCurrency']}",
            "source": detail["source"],
            "basis": "Website product offer; seller size and manufacturing role unverified",
        }
    return None


def company_details(node, kinds):
    business_types = {
        "Organization",
        "Corporation",
        "LocalBusiness",
        "Store",
        "OnlineStore",
        "ProfessionalService",
        "MedicalBusiness",
        "FinancialService",
        "FoodEstablishment",
        "Restaurant",
        "Hotel",
        "LodgingBusiness",
        "AutoDealer",
        "AutomotiveBusiness",
        "HomeAndConstructionBusiness",
        "TravelAgency",
        "RealEstateAgent",
        "EmploymentAgency",
    }
    if not kinds.intersection(business_types):
        return None
    name = node.get("legalName") or node.get("name")
    address = node.get("address")
    if not isinstance(name, str) or not clean(name):
        return None
    if isinstance(address, list):
        address = next((item for item in address if isinstance(item, dict)), None)
    if not isinstance(address, dict):
        return clean(name), ""
    street = address.get("streetAddress")
    locality = address.get("addressLocality") or address.get("postalCode")
    if not isinstance(street, str) or not street.strip() or not locality:
        return clean(name), ""
    parts = []
    for key in (
        "streetAddress",
        "addressLocality",
        "addressRegion",
        "postalCode",
        "addressCountry",
    ):
        value = address.get(key)
        if isinstance(value, dict):
            value = value.get("name")
        if isinstance(value, str) and clean(value):
            parts.append(clean(value))
    return clean(name), ", ".join(parts)


def blocked_record_reason(company_name, emails):
    reasons = []
    if "domainmarket.com" in str(company_name).casefold():
        reasons.append("Blocked domain broker company name: DomainMarket.com")
    blocked = sorted(BLOCKED_EMAILS.intersection(address.lower() for address in emails))
    if blocked:
        reasons.append("Blocked email address: " + ", ".join(blocked))
    return " | ".join(reasons)


def supplier_exclusion_reason(row):
    for url in (row.get("website", ""), row.get("final_url", "")):
        try:
            host = (
                (urlsplit(url if "://" in url else "https://" + url).hostname or "")
                .lower()
                .rstrip(".")
            )
        except ValueError:
            continue
        for excluded in SUPPLIER_EXCLUDED_DOMAINS:
            if host == excluded or host.endswith("." + excluded):
                return "User-excluded supplier domain: " + excluded
    name = row.get("company_name", "")
    if matches(
        r"\b(?:law (?:firm|group|office|offices)|attorneys?(?: at law)?|solicitors|"
        r"legal services|personal injury lawyers?|kancelaria (?:prawna|adwokacka)|"
        r"cabinet d.avocats|rechtsanwaltskanzlei)\b",
        name,
    ):
        return "Law firm or legal-service provider excluded from suppliers"
    # Supplier role keywords must never override an educational identity.
    if re.search(EDUCATION_ORG, education_text(name)):
        return "Education or training organisation excluded from suppliers"
    details = row.get("product_details", "[]")
    try:
        details = json.loads(details) if isinstance(details, str) else details
    except (ValueError, TypeError):
        details = []
    if isinstance(details, dict):
        details = list(details.values())
    offers = (
        [d for d in details if isinstance(d, dict)] if isinstance(details, list) else []
    )
    learning = sum(educational_offer(d) for d in offers)
    # Mixed academy stores (uniforms, workbooks, incidental merchandise) are
    # excluded, but the domain suffix alone never excludes a manufacturer.
    academy_context = any(
        re.search(r"(?:\.academy(?:/|$)|/academy(?:/|$))", str(row.get(k, "")), re.I)
        for k in ("website", "final_url")
    )
    if learning and (academy_context or learning * 2 >= len(offers)):
        return "Course, membership or learning business excluded from suppliers"
    if any(re.search(EDUCATION_ORG, education_text(d.get("name", ""))) for d in offers):
        return "Academy-branded offers excluded from suppliers"
    descriptions = " ".join(education_text(d.get("description", "")) for d in offers)
    if re.search(
        r"school (?:uniform|crest|trousers)|official .{0,35}school", descriptions
    ):
        return "School merchandise store excluded from suppliers"
    return ""


def review_reason(row):
    exclusion = row.get("supplier_exclusion_reason") or supplier_exclusion_reason(row)
    if exclusion:
        return exclusion
    missing = []
    if not row.get("company_name"):
        missing.append("company name")
    seller_with_contact = "Product sellers" in row.get("supplier_types", []) and any(
        row.get(field) for field in ("emails", "contact_forms", "whatsapp", "telegram")
    )
    if not row.get("address") and not seller_with_contact:
        missing.append("company postal address or product-seller contact method")
    if (
        row.get("primary_category", "") in ("", "Other / Unknown")
        or row.get("category_score", 0) < 3
    ):
        missing.append("supported business category")
    return "Missing or insufficient: " + ", ".join(missing) if missing else ""


def scan(site):
    reason = blocked_reason(site)
    if reason:
        return {"website": site, "rejection_reason": reason, "pages_scanned": 0}
    candidates = [site] if "://" in site else ["https://" + site, "http://" + site]
    errors = []
    for candidate in candidates:
        try:
            parsed = urlsplit(candidate)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname:
                raise ValueError("Expected an HTTP(S) website")
            home, soup = fetch(candidate)
            reason = blocked_reason(home)
            title = soup.title.get_text(" ", strip=True) if soup.title else ""
            if not reason and matches(
                r"\b(?:this domain (?:name )?is for sale|buy this domain(?: name)?|"
                r"domain parking|parked domain|domain name for sale)\b",
                title,
            ):
                reason = "Domain sales or parking page title"
            if reason:
                return {
                    "website": site,
                    "final_url": home,
                    "rejection_reason": f"Redirect destination excluded. {reason}",
                    "pages_scanned": 1,
                }
            break
        except (OSError, ValueError, http.client.HTTPException) as error:
            errors.append(str(error))
    else:
        raise ValueError(" / ".join(errors))

    emails, forms, whatsapp, telegram, events = {}, {}, {}, {}, {}
    products, categories, languages, countries = (
        Counter(),
        Counter(),
        Counter(),
        Counter(),
    )
    pending, visited = {home: 0}, set()
    home_host = urlsplit(home).hostname.removeprefix("www.")
    pages = 0
    website_chat = False
    company = None
    company_source = ""
    product_details = {}
    supplier_evidence = {}
    event_company_evidence = {}
    seen_category_text = set()
    available_languages = set()
    primary_code = ""
    primary_language_source = "Insufficient text or uncertain detection"
    while pending and len(visited) < PAGE_LIMIT:
        url = min(pending, key=pending.get)
        pending.pop(url)
        if url in visited:
            continue
        visited.add(url)
        try:
            if url == home:
                final_url, page = home, soup
            else:
                time.sleep(0.25)
                final_url, page = fetch(url)
        except (OSError, ValueError, http.client.HTTPException):
            continue
        pages += 1
        contact_page = bool(matches(CONTACT, unquote(urlsplit(final_url).path)))
        catalog_page = bool(matches(CATALOG, unquote(urlsplit(final_url).path)))
        html = page.find("html")
        lang = html.get("lang", "") if html else ""
        metadata_lang = ""
        if not lang:
            content_language = page.find(
                "meta", attrs={"http-equiv": re.compile(r"content-language", re.I)}
            )
            locale = page.find(
                "meta", attrs={"property": re.compile(r"^og:locale$", re.I)}
            )
            metadata_lang = (
                content_language.get("content", "") if content_language else ""
            )
            if not metadata_lang and locale:
                metadata_lang = locale.get("content", "")
        if not website_chat:
            website_chat = chat_integration(
                [tag.get("src", "") for tag in page.find_all(["script", "iframe"])],
                [
                    tag.get_text()
                    for tag in page.find_all("script")
                    if not tag.get("src") and tag.get("type") != "application/ld+json"
                ],
                [
                    tag.get("aria-label")
                    or tag.get("title")
                    or tag.get_text(" ", strip=True)
                    for tag in page.find_all(["button"])
                ],
            )
        for script in page.find_all("script", type="application/ld+json"):
            try:
                data = json.loads(script.get_text())
            except (ValueError, RecursionError):
                continue
            for node in schema_nodes(data):
                kinds = node.get("@type", [])
                if isinstance(kinds, str):
                    kinds = [kinds]
                kinds = (
                    {item.rsplit("/", 1)[-1] for item in kinds if isinstance(item, str)}
                    if isinstance(kinds, list)
                    else set()
                )
                details = company_details(node, kinds)
                if details and (company is None or (not company[1] and details[1])):
                    company = details
                    company_source = final_url
                name = node.get("name")
                if isinstance(name, str) and clean(name):
                    if (
                        kinds
                        & {"Product", "Service", "ProductGroup", "SoftwareApplication"}
                        and valid_listing_name(name)
                        and any(
                            node.get(key)
                            for key in ("offers", "sku", "mpn", "description")
                        )
                    ):
                        product_name = clean(name)
                        products[product_name] = max(products[product_name], 6)
                        detail = {
                            "name": product_name,
                            "source": final_url,
                            "product_type": next(
                                kind
                                for kind in (
                                    "Product",
                                    "ProductGroup",
                                    "Service",
                                    "SoftwareApplication",
                                )
                                if kind in kinds
                            ),
                        }
                        for key in (
                            "description",
                            "sku",
                            "mpn",
                            "category",
                            "material",
                        ):
                            value = node.get(key)
                            if isinstance(value, (str, int, float)):
                                detail[key] = clean(
                                    BeautifulSoup(str(value), "html.parser").get_text(
                                        " ", strip=True
                                    )
                                )[:600]
                        offers = node.get("offers", {})
                        if isinstance(offers, list):
                            offers = offers[0] if offers else {}
                        if isinstance(offers, dict):
                            if "price" not in offers and "lowPrice" in offers:
                                offers = dict(offers, price=offers["lowPrice"])
                            for key in ("price", "priceCurrency", "availability"):
                                if isinstance(offers.get(key), (str, int, float)):
                                    detail[key] = str(offers[key])
                        previous = product_details.get(product_name, {})
                        product_details[product_name] = dict(previous, **detail)
                    if any(kind.endswith("Event") for kind in kinds):
                        description = node.get("description", "")
                        description = (
                            description if isinstance(description, str) else ""
                        )
                        record = actual_event(
                            name, description, node.get("startDate", ""), final_url
                        )
                        if record and node.get("startDate"):
                            location = node.get("location", {})
                            if isinstance(location, dict):
                                record["location"] = str(location.get("name", ""))
                            record["date_source"] = "Structured event startDate"
                            events[(record["name"].casefold(), record["date"])] = record
                if "PostalAddress" in kinds:
                    country = node.get("addressCountry")
                    if isinstance(country, dict):
                        country = country.get("name")
                    if isinstance(country, str) and country.strip():
                        country = country.strip()
                        countries[COUNTRIES.get(country.lower(), country)] += 1

        # Microdata is another common source of explicit business identity.
        for business in page.find_all(
            attrs={
                "itemtype": re.compile(
                    r"(?:Organization|Corporation|LocalBusiness|Store)$"
                )
            }
        ):
            name_tag = business.find(
                attrs={"itemprop": re.compile(r"^(?:legalName|name)$")}
            )
            address_tag = business.find(attrs={"itemprop": "address"})
            if not name_tag:
                continue
            name = clean(name_tag.get("content") or name_tag.get_text(" ", strip=True))
            address = {}
            if address_tag:
                for key in (
                    "streetAddress",
                    "addressLocality",
                    "addressRegion",
                    "postalCode",
                    "addressCountry",
                ):
                    part = address_tag.find(attrs={"itemprop": key})
                    if part:
                        address[key] = part.get("content") or part.get_text(
                            " ", strip=True
                        )
            details = company_details(
                {"name": name, "address": address}, {"Organization"}
            )
            if details and (company is None or (not company[1] and details[1])):
                company = details
                company_source = final_url
        if company is None:
            site_name = page.find("meta", attrs={"property": "og:site_name"})
            if site_name and site_name.get("content"):
                company = (clean(site_name["content"]), "")
                company_source = final_url

        for tag in page(["script", "style", "template"]):
            tag.decompose()
        visible_lines = (page.body or page).get_text("\n", strip=True)
        legal_name = re.search(
            r"^([^\n]{3,120}?(?:Co\.,? Ltd\.?|Limited|Ltd\.?|LLC|Inc\.?|GmbH))"
            r"\s*(?:©|All Rights Reserved)",
            visible_lines,
            re.I | re.M,
        )
        address_match = re.search(
            r"(?:^|\n)(?:Address|Adres|Adresse|Dirección|地址)\s*[:：]\s*([^\n]{12,350})",
            visible_lines,
            re.I,
        )
        copyright_name = re.search(
            r"©\s*\d{4}(?:[-–]\d{4})?\s+by\s+([^\n]{3,100})", visible_lines, re.I
        )
        if not company and copyright_name:
            company = (copyright_name.group(1).strip().rstrip("."), "")
            company_source = final_url
        name = (
            legal_name.group(1).strip()
            if legal_name
            else (company[0] if company else "")
        )
        address = company[1] if company else ""
        if not address and address_match:
            address = clean(address_match.group(1))
        if name and (company is None or name != company[0] or address != company[1]):
            company = (name, address)
            company_source = final_url
        body = clean((page.body or page).get_text(" ", strip=True))
        content = business_content(page)
        classification_text = clean(content.get_text(" ", strip=True))
        # Keep the unstripped visible page for language detection. The
        # classification copy intentionally removes menus, footers and other
        # boilerplate, which can leave too little text on small company sites.
        detected_code, detection_source = page_language(body, lang, metadata_lang)
        if detected_code:
            languages[detected_code] += 1
            if url == home or not primary_code:
                primary_code = detected_code
                primary_language_source = detection_source
        title = clean(page.title.get_text(" ", strip=True)) if page.title else ""
        for category, pattern in RULES.items():
            if classification_text not in seen_category_text and matches(
                pattern, classification_text
            ):
                categories[category] += 1
            if matches(pattern, title):
                categories[category] += 8 if url == home else 1
        seen_category_text.add(classification_text)
        for tag in content.find_all(["h1", "h2", "h3"]):
            event_name = clean(tag.get_text(" ", strip=True))
            # A nearby date belongs to the same event card/detail block.
            context = clean(tag.parent.get_text(" ", strip=True))
            if len(context) <= 1200 and matches(B2B_EVENT, event_name):
                record = actual_event(event_name, context, source=final_url)
                if record:
                    record["date_source"] = "Nearby date text; unverified"
                    key = (record["name"].casefold(), record["date"])
                    events.setdefault(key, record)

        detail_path = matches(PRODUCT_PATH, unquote(urlsplit(final_url).path))
        heading = content.find("h1") or page.find("h1")
        meta_description = page.find("meta", attrs={"name": "description"})
        if detail_path and heading:
            name = clean(heading.get_text(" ", strip=True))
            paragraph = heading.find_next("p")
            description = ""
            if paragraph and paragraph.find_previous(["h1", "h2", "h3"]) == heading:
                description = clean(paragraph.get_text(" ", strip=True))
            if len(description) < 30 and meta_description:
                meta_text = clean(meta_description.get("content", ""))
                if name.casefold() in meta_text.casefold():
                    description = meta_text
            detail = catalogue_product(name, description, final_url, body)
            if detail:
                products[name] = max(products[name], 4)
                # Preserve structured prices and specifications already extracted.
                product_details[name] = dict(detail, **product_details.get(name, {}))

        # Self-attributed fabrication services are also supplier evidence.
        identity_page = url == home or bool(
            matches(r"about|company|o-nas|über-uns|a-propos", urlsplit(final_url).path)
        )
        service_page = bool(
            matches(
                r"/(?:services?|leistungen|uslugi|usługi)/", urlsplit(final_url).path
            )
        )
        if identity_page or service_page:
            claim_text = content.get_text("\n", strip=True)
            if service_page and meta_description:
                claim_text += "\n" + meta_description.get("content", "")
            claims = supplier_claims(claim_text, company[0] if company else "")
            for role, evidence in claims.items():
                supplier_evidence.setdefault(
                    role, {"text": evidence, "source": final_url}
                )
            if (
                service_page
                and "Manufacturing" in claims
                and heading
                and meta_description
            ):
                service_name = clean(heading.get_text(" ", strip=True))
                service_description = clean(meta_description.get("content", ""))
                if 3 <= len(service_name) <= 180 and service_description:
                    products[service_name] = max(products[service_name], 4)
                    product_details.setdefault(
                        service_name,
                        {
                            "name": service_name,
                            "description": service_description[:600],
                            "source": final_url,
                            "product_type": "Service",
                            "extraction": "Self-attributed fabrication service",
                        },
                    )

        organiser_page = identity_page or bool(
            matches(r"what-we-do|services|events", urlsplit(final_url).path)
        )
        if organiser_page and not event_company_evidence:
            evidence = event_organiser_evidence(content.get_text("\n", strip=True))
            if evidence:
                event_company_evidence = {"text": evidence, "source": final_url}

        for form in page.find_all("form"):
            has_message = form.find("textarea") is not None
            has_email = (
                form.find("input", attrs={"type": re.compile("^email$", re.I)})
                is not None
            )
            if has_message and (
                contact_page or has_email or matches(CONTACT, str(form.attrs))
            ):
                fragment = "#" + form["id"] if form.get("id") else ""
                forms[final_url + fragment] = None

        for address in EMAIL.findall(body):
            emails.setdefault(address.lower(), (address, 2 if contact_page else 1))
        for link in page.find_all("a", href=True):
            href = link["href"].strip()
            if href.lower().startswith("mailto:"):
                for address in EMAIL.findall(unquote(href[7:].split("?", 1)[0])):
                    emails[address.lower()] = (address, 4)
                continue
            link_label = " ".join(
                (
                    link.get_text(" ", strip=True),
                    link.get("title", ""),
                    link.get("aria-label", ""),
                )
            )
            contact = whatsapp_contact(urljoin(final_url, href), link_label)
            if contact:
                whatsapp[contact] = None
            if href.lower().startswith("whatsapp:"):
                continue
            if href.lower().startswith("tg:"):
                telegram[href] = None
                continue
            try:
                target = urlsplit(urljoin(final_url, href))
                host = (target.hostname or "").removeprefix("www.")
            except ValueError:
                continue
            if target.scheme not in {"https", "http"}:
                continue
            if host in {
                "t.me",
                "telegram.me",
                "telegram.dog",
            } and not target.path.startswith(("/share", "/iv")):
                telegram[target.geturl()] = None
            label = clean(link.get_text(" ", strip=True))
            hint = label + " " + unquote(target.path)
            if host != home_host:
                if "alternate" in link.get("rel", []) and link.get("hreflang"):
                    code = language_code(link["hreflang"])
                    if code:
                        available_languages.add(code)
                continue
            if re.search(r"\.(pdf|zip|jpg|png|docx?)$", target.path, re.I):
                continue
            priority = (
                1
                if matches(CONTACT, hint)
                else 1.5
                if matches(PRODUCT_PATH, target.path)
                else 2
                if matches(CATALOG, hint)
                else 3
                if matches(EVENT + "|" + B2B_EVENT, hint)
                else 4
                if link.get("hreflang")
                or matches(r"about|company|o-nas|über-uns", hint)
                else 0
            )
            target_url = target._replace(fragment="").geturl()
            if priority and target_url not in visited:
                pending[target_url] = min(priority, pending.get(target_url, priority))
        for alternate in page.find_all("link", hreflang=True, href=True):
            code = language_code(alternate["hreflang"])
            if code:
                available_languages.add(code)
            try:
                target = urlsplit(urljoin(final_url, alternate["href"]))
                if (
                    target.scheme in {"http", "https"}
                    and (target.hostname or "").removeprefix("www.") == home_host
                ):
                    target_url = target._replace(fragment="").geturl()
                    if target_url not in visited:
                        pending.setdefault(target_url, 4)
            except ValueError:
                continue

    ranked_emails = sorted(
        (
            entry
            for entry in emails.values()
            if not re.search(
                r"\.(png|jpg|jpeg|webp|svg|gif)$|@example\.(com|org|net)$",
                entry[0],
                re.I,
            )
        ),
        key=lambda item: (
            item[0].split("@")[1].removeprefix("www.") == home_host,
            item[1],
        ),
        reverse=True,
    )
    country = (
        countries.most_common(1)[0][0]
        if countries
        else COUNTRIES.get(home_host.rsplit(".", 1)[-1], "")
    )
    for detail in product_details.values():
        kind = offer_kind(detail)
        if kind != detail.get("product_type"):
            detail["declared_type"] = detail.get("product_type", "")
            detail["product_type"] = kind
            detail["classification_reason"] = (
                "Offer name indicates a service, digital access or gambling"
            )
        if kind == "Gambling":
            categories["Casino / Gambling"] += 4
    seller = product_seller_evidence(product_details)
    if seller:
        supplier_evidence.setdefault("Product sellers", seller)
        categories["Product sales"] = max(categories["Product sales"], 4)
    # These roles need direct supplier evidence before becoming categories.
    for category, role in (
        ("Manufacturing", "Manufacturing"),
        ("Production", "Producers"),
        ("Wholesale", "Wholesalers"),
    ):
        if role not in supplier_evidence:
            categories.pop(category, None)
        else:
            categories[category] = max(categories[category], 4)
    if event_company_evidence:
        categories["Event organiser"] = max(categories.values(), default=0) + 4
    category_names = [name for name, score in categories.most_common()]
    if "Casino / Gambling" in category_names:
        category_names.remove("Casino / Gambling")
        category_names.insert(0, "Casino / Gambling")
    listings = selected_listings(products, product_details)
    goods = [
        item
        for item in listings
        if item.get("product_type") in {"Product", "ProductGroup"}
    ]
    services = [item for item in listings if item.get("product_type") == "Service"]
    explicit_types = list(
        dict.fromkeys(item["category"] for item in goods if item.get("category"))
    )
    if not primary_code and available_languages:
        # hreflang links are explicit language declarations, useful when a
        # site renders most of its text in client-side JavaScript.
        primary_code = sorted(available_languages)[0]
        primary_language_source = "Language alternate link"
    result = dict(
        website=site,
        final_url=home,
        company_name=company[0] if company else "",
        address=company[1] if company else "",
        company_source=company_source,
        data_notes="" if company and company[1] else "Postal address not found",
        category_score=categories[category_names[0]] if category_names else 0,
        emails=[email for email, score in ranked_emails[:5]],
        contact_forms=list(forms),
        whatsapp=list(whatsapp),
        telegram=list(telegram),
        website_chat="Yes" if website_chat else "Not detected",
        primary_category=category_names[0] if category_names else "Other / Unknown",
        categories=category_names,
        supplier_types=list(supplier_evidence),
        supplier_evidence=json.dumps(supplier_evidence, ensure_ascii=False),
        products_services=[item["name"] for item in listings],
        product_names=json.dumps([item["name"] for item in goods], ensure_ascii=False),
        service_names=json.dumps(
            [item["name"] for item in services], ensure_ascii=False
        ),
        digital_product_names=json.dumps(
            [
                item["name"]
                for item in listings
                if item.get("product_type")
                in {"Digital product", "SoftwareApplication"}
            ],
            ensure_ascii=False,
        ),
        product_types=json.dumps(explicit_types, ensure_ascii=False),
        product_details=json.dumps(listings, ensure_ascii=False),
        country=country,
        country_source="Structured address"
        if countries
        else "Domain suffix"
        if country
        else "",
        primary_language=language_label(primary_code),
        languages=[language_label(code) for code, score in languages.most_common()]
        or ["Unknown"],
        available_languages=[
            language_label(code) for code in sorted(available_languages)
        ],
        language_detection=primary_language_source,
        event_company="Yes" if event_company_evidence else "No",
        event_company_evidence=json.dumps(event_company_evidence, ensure_ascii=False),
        event_detected="Yes" if events else "No",
        events=[
            f"{item['name']} — {item['date']} ({item['source']})"
            for item in list(events.values())[:10]
        ],
        event_details=json.dumps(list(events.values())[:10], ensure_ascii=False),
        pages_scanned=pages,
    )
    exclusion = supplier_exclusion_reason(result)
    result["supplier_exclusion_reason"] = exclusion
    if exclusion:
        result["supplier_types"] = []
        result["supplier_evidence"] = "{}"
    rejection = blocked_record_reason(result.get("company_name", ""), emails)
    if rejection:
        result["rejection_reason"] = rejection
    return result


def csv_value(value):
    if isinstance(value, list):
        value = " | ".join(value)
    # Keep web-controlled text from becoming a formula when opened in Excel.
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def is_empty_result(row):
    useful_fields = (
        "emails",
        "contact_forms",
        "whatsapp",
        "telegram",
        "categories",
        "products_services",
        "events",
    )
    return (
        not any(row.get(field) for field in useful_fields)
        and row.get("primary_category", "") in ("", "Other / Unknown")
        and row.get("event_detected", "No") != "Yes"
    )


def input_sites():
    # Streaming keeps memory usage independent of the size of input.txt.
    with (BASE / "input.txt").open(encoding="utf-8-sig") as source:
        for line in source:
            site = line.strip()
            if site and not site.startswith("#"):
                yield site


def load_input_txt_from_db(input_path=None):
    input_path = Path(input_path) if input_path else BASE / "input.txt"
    settings_path = BASE.parent / "bots" / "settings.json"
    server_ip_path = BASE.parent / "utils" / "server_ip"
    temporary = None
    connection = None
    cursor = None
    try:
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
        config = settings.get("app", {})
        if not isinstance(config, dict):
            config = {}
        server_ip = server_ip_path.read_text(encoding="utf-8").strip()
        if not server_ip:
            raise ValueError(f"Server IP is empty in {server_ip_path}.")

        try:
            import mysql.connector
        except ImportError as error:
            raise RuntimeError("mysql-connector-python is not installed.") from error

        connection = mysql.connector.connect(
            host=os.getenv("DB_HOST", config.get("DB_HOST", "localhost")),
            user=os.getenv("DB_USER", config.get("DB_USER", "root")),
            password=os.getenv("DB_PASSWORD", config.get("DB_PASSWORD", "")),
            database=os.getenv("DB_NAME", config.get("DB_NAME", "oneapp")),
            charset="utf8mb4",
            use_unicode=True,
        )
        cursor = connection.cursor()
        cursor.execute(
            "SELECT txt_file FROM oneapp.scraper_input_txt "
            "WHERE server_ip = %s ORDER BY txt_id DESC LIMIT 1",
            (server_ip,),
        )
        row = cursor.fetchone()
        if not row or row[0] is None:
            raise ValueError(f"No scraper input was found for server {server_ip}.")
        content = row[0].encode("utf-8") if isinstance(row[0], str) else bytes(row[0])
        if not content.strip():
            raise ValueError(f"Scraper input for server {server_ip} is empty.")

        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=input_path.parent,
            prefix="input_from_db_",
            suffix=".tmp",
            delete=False,
        ) as destination:
            temporary = Path(destination.name)
            destination.write(content)
            destination.flush()
            os.fsync(destination.fileno())
        os.replace(temporary, input_path)
        return len(content)
    except Exception as error:
        raise RuntimeError(
            f"Could not load {input_path.name} from the database: {error}"
        ) from error
    finally:
        if cursor is not None:
            cursor.close()
        if connection is not None:
            connection.close()
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def copy_input_file(source, destination):
    temporary = None
    try:
        with source.open("rb") as original:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=destination.parent,
                prefix=f"{destination.name}_",
                suffix=".tmp",
                delete=False,
            ) as output:
                temporary = Path(output.name)
                shutil.copyfileobj(original, output)
                output.flush()
                os.fsync(output.fileno())
        os.replace(temporary, destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def upload_supplier_results_to_db():
    supplier_path = RESULTS_DIR / "suppliers_results.csv"
    if not supplier_path.exists() or not supplier_path.stat().st_size:
        print("No supplier results CSV to upload.", flush=True)
        return

    settings_path = BASE.parent / "bots" / "settings.json"
    server_ip_path = BASE.parent / "utils" / "server_ip"
    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    config = settings.get("app", {})
    if not isinstance(config, dict):
        config = {}
    server_ip = server_ip_path.read_text(encoding="utf-8").strip()
    if not server_ip:
        raise ValueError(f"Server IP is empty in {server_ip_path}.")
    content = supplier_path.read_bytes()

    try:
        import mysql.connector
    except ImportError as error:
        raise RuntimeError("mysql-connector-python is not installed.") from error

    retryable_errors = {
        1040,  # Too many connections
        1205,  # Lock wait timeout
        1206,  # Lock table full
        1213,  # Deadlock
        2002,  # Can't connect to local MySQL server
        2003,  # Can't connect to MySQL server
        2006,  # MySQL server has gone away
        2013,  # Lost connection during query
        2055,  # Lost connection to MySQL server
    }
    max_attempts = 10
    for attempt in range(1, max_attempts + 1):
        connection = None
        cursor = None
        retry_delay = None
        try:
            connection = mysql.connector.connect(
                host=os.getenv("DB_HOST", config.get("DB_HOST", "localhost")),
                user=os.getenv("DB_USER", config.get("DB_USER", "root")),
                password=os.getenv("DB_PASSWORD", config.get("DB_PASSWORD", "")),
                database=os.getenv("DB_NAME", config.get("DB_NAME", "oneapp")),
                charset="utf8mb4",
                use_unicode=True,
                connection_timeout=15,
            )
            cursor = connection.cursor()
            # This read is non-locking; the update below targets one primary-key row.
            cursor.execute(
                "SELECT content_id FROM oneapp.scraper_data "
                "WHERE server_ip = %s ORDER BY content_id DESC LIMIT 1",
                (server_ip,),
            )
            existing = cursor.fetchone()
            if existing:
                cursor.execute(
                    "UPDATE oneapp.scraper_data "
                    "SET updated_at = UTC_TIMESTAMP(), suppliers_txt_file = %s "
                    "WHERE content_id = %s",
                    (content, existing[0]),
                )
            else:
                cursor.execute(
                    "INSERT INTO oneapp.scraper_data "
                    "(server_ip, updated_at, suppliers_txt_file) "
                    "VALUES (%s, UTC_TIMESTAMP(), %s)",
                    (server_ip, content),
                )
            connection.commit()
            print(
                f"Uploaded {len(content):,} supplier CSV bytes for server {server_ip}.",
                flush=True,
            )
            return
        except mysql.connector.Error as error:
            if connection is not None:
                try:
                    connection.rollback()
                except mysql.connector.Error:
                    pass
            if error.errno not in retryable_errors or attempt == max_attempts:
                raise RuntimeError(
                    f"Database upload failed after {attempt} attempt(s): {error}"
                ) from error

            backoff = min(0.5 * (2 ** (attempt - 1)), 30)
            delay = backoff + random.uniform(0, 0.5)
            print(
                f"Supplier upload for {server_ip} hit transient MySQL error "
                f"{error.errno}; retrying in {delay:.1f}s "
                f"({attempt}/{max_attempts - 1} retries used).",
                flush=True,
            )
            retry_delay = delay
        finally:
            if cursor is not None:
                try:
                    cursor.close()
                except mysql.connector.Error:
                    pass
            if connection is not None:
                try:
                    connection.close()
                except mysql.connector.Error:
                    pass
        if retry_delay is not None:
            time.sleep(retry_delay)


def count_file_lines(path):
    with path.open("rb") as source:
        return sum(1 for _ in source)


def count_csv_data_rows(path):
    if not path.exists() or not path.stat().st_size:
        return 0
    with path.open(encoding="utf-8-sig", newline="") as source:
        return sum(1 for _ in csv.DictReader(source))


def upload_scan_stats_to_db():
    total_input = count_file_lines(BASE / "unaltered_input.txt")
    remaining_input = count_file_lines(BASE / "input.txt")
    stats = {
        "total_input_at_start": total_input,
        "remaining_input_to_process": remaining_input,
        "total_processed_so_far": total_input - remaining_input,
        "suppliers_count": count_csv_data_rows(RESULTS_DIR / "suppliers_results.csv"),
        "failed_count": count_csv_data_rows(RESULTS_DIR / "notworking.csv"),
        "casino_count": count_csv_data_rows(RESULTS_DIR / "casino_results.csv"),
        "events_count": count_csv_data_rows(RESULTS_DIR / "events_results.csv"),
        "others_count": count_csv_data_rows(RESULTS_DIR / "others.csv"),
    }

    settings_path = BASE.parent / "bots" / "settings.json"
    server_ip_path = BASE.parent / "utils" / "server_ip"
    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    config = settings.get("app", {})
    if not isinstance(config, dict):
        config = {}
    server_ip = server_ip_path.read_text(encoding="utf-8").strip()
    if not server_ip:
        raise ValueError(f"Server IP is empty in {server_ip_path}.")

    try:
        import mysql.connector
    except ImportError as error:
        raise RuntimeError("mysql-connector-python is not installed.") from error

    connection = None
    cursor = None
    try:
        connection = mysql.connector.connect(
            host=os.getenv("DB_HOST", config.get("DB_HOST", "localhost")),
            user=os.getenv("DB_USER", config.get("DB_USER", "root")),
            password=os.getenv("DB_PASSWORD", config.get("DB_PASSWORD", "")),
            database=os.getenv("DB_NAME", config.get("DB_NAME", "oneapp")),
            charset="utf8mb4",
            use_unicode=True,
            connection_timeout=15,
        )
        cursor = connection.cursor()
        cursor.execute(
            "SELECT stat_id FROM oneapp.scraper_stats "
            "WHERE server_ip = %s ORDER BY stat_id DESC LIMIT 1",
            (server_ip,),
        )
        existing = cursor.fetchone()
        if existing:
            cursor.execute(
                """
                UPDATE oneapp.scraper_stats
                SET date_time = UTC_TIMESTAMP(),
                    total_input_at_start = %(total_input_at_start)s,
                    remaining_input_to_process = %(remaining_input_to_process)s,
                    total_processed_so_far = %(total_processed_so_far)s,
                    suppliers_count = %(suppliers_count)s,
                    failed_count = %(failed_count)s,
                    casino_count = %(casino_count)s,
                    events_count = %(events_count)s,
                    others_count = %(others_count)s
                WHERE stat_id = %(stat_id)s
                """,
                dict(stats, stat_id=existing[0]),
            )
        else:
            cursor.execute(
                """
                INSERT INTO oneapp.scraper_stats (
                    server_ip,
                    total_input_at_start,
                    remaining_input_to_process,
                    total_processed_so_far,
                    suppliers_count,
                    failed_count,
                    casino_count,
                    events_count,
                    others_count
                ) VALUES (
                    %(server_ip)s,
                    %(total_input_at_start)s,
                    %(remaining_input_to_process)s,
                    %(total_processed_so_far)s,
                    %(suppliers_count)s,
                    %(failed_count)s,
                    %(casino_count)s,
                    %(events_count)s,
                    %(others_count)s
                )
                """,
                dict(stats, server_ip=server_ip),
            )
        connection.commit()
        print(f"Uploaded scan stats for server {server_ip}: {stats}", flush=True)
    except mysql.connector.Error as error:
        if connection is not None:
            try:
                connection.rollback()
            except mysql.connector.Error:
                pass
        raise RuntimeError(f"Scan stats upload failed: {error}") from error
    finally:
        if cursor is not None:
            try:
                cursor.close()
            except mysql.connector.Error:
                pass
        if connection is not None:
            try:
                connection.close()
            except mysql.connector.Error:
                pass


def check_status():
    status_path = BASE / "status.txt"
    try:
        status_path.touch(exist_ok=True)
        return status_path.read_text(encoding="utf-8-sig").strip() == "STOP"
    except OSError:
        return False


def canonical_company_url(url):
    parsed = urlsplit(url if "://" in url else "https://" + url)
    return (
        (parsed.hostname or "").lower().removeprefix("www.")
        + (":" + str(parsed.port) if parsed.port else "")
        + parsed.path.rstrip("/")
        + ("?" + parsed.query if parsed.query else "")
    )


SUPPLIER_FIELDS = (*FIELDS, "mail_provider")
GOOGLE_MX = {
    "smtp.google.com",
    "aspmx.l.google.com",
    *(f"alt{i}.aspmx.l.google.com" for i in range(1, 5)),
    *(f"aspmx{i}.googlemail.com" for i in range(2, 6)),
}


def mail_provider(url):
    try:
        host = urlsplit(url if "://" in url else "https://" + url).hostname or ""
        host = host.rstrip(".").removeprefix("www.")
        if not host:
            return "Unknown"
        records = dns.resolver.resolve(host, "MX", lifetime=2.0, search=False)
        return (
            "Google"
            if any(
                str(record.exchange).rstrip(".").lower() in GOOGLE_MX
                for record in records
            )
            else "Others"
        )
    except (dns.resolver.NoAnswer, dns.resolver.NXDOMAIN):
        return "Others"
    except (dns.exception.DNSException, OSError, UnicodeError, ValueError):
        return "Unknown"


def scan_with_supplier_mx(site):
    row = scan(site)
    if (
        row.get("supplier_types")
        and row.get("supplier_evidence")
        and not row.get("rejection_reason")
        and row.get("primary_category") != "Casino / Gambling"
        and row.get("event_company") != "Yes"
        and not is_empty_result(row)
        and not review_reason(row)
    ):
        row["mail_provider"] = mail_provider(row.get("final_url") or site)
    return row


def upgrade_supplier_csv(path):
    temporary = None
    try:
        with path.open(encoding="utf-8-sig", newline="") as source:
            rows = csv.reader(source)
            if next(rows, []) != list(FIELDS):
                return
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8-sig",
                newline="",
                dir=path.parent,
                delete=False,
            ) as destination:
                temporary = Path(destination.name)
                writer = csv.writer(destination)
                writer.writerow(SUPPLIER_FIELDS)
                for row in rows:
                    if row:
                        writer.writerow([*row, ""])
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def prepare_outputs():
    supplier_path = RESULTS_DIR / "suppliers_results.csv"
    if supplier_path.exists():
        upgrade_supplier_csv(supplier_path)
    schemas = {
        "output.csv": FIELDS,
        "others.csv": FIELDS,
        "casino_results.csv": FIELDS,
        "empty_results.csv": FIELDS,
        "suppliers_results.csv": SUPPLIER_FIELDS,
        "events_results.csv": (*FIELDS, "review_reason"),
        "review_results.csv": (*FIELDS, "review_reason"),
        "rejected_results.csv": (*FIELDS, "rejection_reason"),
        "notworking.csv": NOTWORKING_FIELDS,
    }
    incompatible = False
    for name, fields in schemas.items():
        path = RESULTS_DIR / name
        if path.exists() and path.stat().st_size:
            with path.open(encoding="utf-8-sig", newline="") as source:
                if next(csv.reader(source), []) != list(fields):
                    incompatible = True
    # Check existing files before counting a potentially huge input.
    for name in (*schemas, "notworking.txt"):
        path = RESULTS_DIR / name
        if path.exists():
            with path.open("a", encoding="utf-8"):
                pass
    if incompatible:
        archive = Path(tempfile.mkdtemp(prefix="previous_results_", dir=RESULTS_DIR))
        moved = []
        try:
            for name in (*schemas, "notworking.txt"):
                path = RESULTS_DIR / name
                if path.exists():
                    # Same-volume rename fails cleanly on a Windows lock.
                    # shutil.move may copy successfully and then fail to delete.
                    path.rename(archive / name)
                    moved.append(name)
        except OSError:
            rollback_errors = []
            for name in reversed(moved):
                try:
                    (archive / name).rename(RESULTS_DIR / name)
                except OSError:
                    rollback_errors.append(name)
            if rollback_errors:
                print(
                    f"Some previous files are preserved in {archive}: "
                    + ", ".join(rollback_errors),
                    flush=True,
                )
            elif not any(archive.iterdir()):
                archive.rmdir()
            raise
        print(f"Previous-format results preserved in {archive.name}", flush=True)


def append_failed_result(site, reason):
    """Store failed scans in a spreadsheet as well as the text log."""
    path = RESULTS_DIR / "notworking.csv"
    with path.open("a", encoding="utf-8-sig", newline="", errors="ignore") as stream:
        writer = csv.DictWriter(stream, NOTWORKING_FIELDS)
        if stream.tell() == 0:
            writer.writeheader()
        writer.writerow(
            {
                "website": site,
                "scan_status": "Failed",
                "scan_error": reason,
                "final_url": "",
                "primary_language": "Unknown",
                "languages": "Unknown",
                "country": "",
                "pages_scanned": 0,
            }
        )


def count_input_sites():
    source = BASE / "input.txt"
    size = source.stat().st_size
    total = 0
    started = last_update = time.monotonic()
    with source.open(encoding="utf-8-sig") as stream:
        while True:
            lines = list(islice(stream, 10000))
            if not lines:
                break
            total += sum(
                bool(line.strip()) and not line.lstrip().startswith("#")
                for line in lines
            )
            now = time.monotonic()
            if now - last_update >= 1:
                percent = min(100, stream.buffer.tell() / max(size, 1) * 100)
                print(
                    f"\rCounting input: {percent:.1f}% | {total:,} websites | {now - started:.0f}s",
                    end="",
                    flush=True,
                )
                last_update = now
    print(
        f"\rInput counted: {total:,} websites in {time.monotonic() - started:.1f}s.             ",
        flush=True,
    )
    return total


def run_scan(completed_db):
    print("Counting input websites...", flush=True)
    try:
        total = count_input_sites()
    except (OSError, UnicodeError) as error:
        raise SystemExit(
            f"Create a UTF-8 input.txt beside the script: {error}"
        ) from error
    sites = input_sites()
    completed_db.execute(
        "CREATE TABLE IF NOT EXISTS supplier_seen (url TEXT PRIMARY KEY)"
    )
    previous_suppliers = RESULTS_DIR / "suppliers_results.csv"
    if previous_suppliers.exists():
        with previous_suppliers.open(encoding="utf-8-sig", newline="") as source:
            for row in csv.DictReader(source):
                completed_db.execute(
                    "INSERT OR IGNORE INTO supplier_seen VALUES (?)",
                    (canonical_company_url(row.get("final_url") or row["website"]),),
                )
        completed_db.commit()
    with (
        (RESULTS_DIR / "output.csv").open(
            "a", encoding="utf-8-sig", newline=""
        ) as output,
        (RESULTS_DIR / "others.csv").open(
            "a", encoding="utf-8-sig", newline=""
        ) as others_output,
        (RESULTS_DIR / "events_results.csv").open(
            "a", encoding="utf-8-sig", newline=""
        ) as events_output,
        (RESULTS_DIR / "suppliers_results.csv").open(
            "a", encoding="utf-8-sig", newline=""
        ) as suppliers_output,
        (RESULTS_DIR / "review_results.csv").open(
            "a", encoding="utf-8-sig", newline=""
        ) as review_output,
        (RESULTS_DIR / "rejected_results.csv").open(
            "a", encoding="utf-8-sig", newline=""
        ) as rejected_output,
        (RESULTS_DIR / "casino_results.csv").open(
            "a", encoding="utf-8-sig", newline=""
        ) as casino_output,
        (RESULTS_DIR / "empty_results.csv").open(
            "a", encoding="utf-8-sig", newline=""
        ) as empty_output,
        (RESULTS_DIR / "notworking.txt").open(
            "a", encoding="utf-8", errors="ignore"
        ) as failures,
    ):
        writer = csv.DictWriter(output, FIELDS)
        if output.tell() == 0:
            writer.writeheader()
        others_writer = csv.DictWriter(others_output, FIELDS)
        if others_output.tell() == 0:
            others_writer.writeheader()
        events_writer = csv.DictWriter(events_output, (*FIELDS, "review_reason"))
        if events_output.tell() == 0:
            events_writer.writeheader()
        suppliers_writer = csv.DictWriter(suppliers_output, SUPPLIER_FIELDS)
        if suppliers_output.tell() == 0:
            suppliers_writer.writeheader()
        empty_writer = csv.DictWriter(empty_output, FIELDS)
        if empty_output.tell() == 0:
            empty_writer.writeheader()
        casino_writer = csv.DictWriter(casino_output, FIELDS)
        if casino_output.tell() == 0:
            casino_writer.writeheader()
        rejected_writer = csv.DictWriter(rejected_output, (*FIELDS, "rejection_reason"))
        if rejected_output.tell() == 0:
            rejected_writer.writeheader()
        review_writer = csv.DictWriter(review_output, (*FIELDS, "review_reason"))
        if review_output.tell() == 0:
            review_writer.writeheader()
        succeeded = failed = empty = casino = rejected = review = suppliers = (
            organisers
        ) = 0
        started = time.monotonic()
        print(f"Starting {total} websites with up to {THREADS} workers.", flush=True)
        with ThreadPoolExecutor(max_workers=THREADS) as executor:
            futures = {
                executor.submit(scan_with_supplier_mx, site): site
                for site in islice(sites, THREADS)
            }
            pending = set(futures)
            while pending:
                completed, pending = wait(
                    pending, timeout=1, return_when=FIRST_COMPLETED
                )
                for future in completed:
                    site = futures.pop(future)
                    try:
                        row = future.result()
                    except Exception as error:
                        # Keep processing other sites after a fetch or parsing error.
                        reason = f"{type(error).__name__}: {clean(str(error))}"
                        failures.write(f"{site}\t{reason}\n")
                        failures.flush()
                        append_failed_result(site, reason)
                        failed += 1
                        print(f"\r{' ' * 150}\r[FAILED] {site} -- {reason}", flush=True)
                    else:
                        provider = row.pop("mail_provider", "Unknown")
                        values = {key: csv_value(value) for key, value in row.items()}
                        if row.get("rejection_reason"):
                            rejected_writer.writerow(values)
                            rejected_output.flush()
                            rejected += 1
                            label = "REJECTED"
                        elif row.get("primary_category") == "Casino / Gambling":
                            casino_writer.writerow(values)
                            casino_output.flush()
                            casino += 1
                            label = "CASINO"
                        elif is_empty_result(row):
                            empty_writer.writerow(values)
                            empty_output.flush()
                            empty += 1
                            label = "EMPTY"
                        elif review_reason(row):
                            review_writer.writerow(
                                dict(values, review_reason=review_reason(row))
                            )
                            review_output.flush()
                            review += 1
                            label = "REVIEW"
                        elif row.get("event_company") == "Yes":
                            events_writer.writerow(dict(values, review_reason=""))
                            events_output.flush()
                            organisers += 1
                            label = "EVENT COMPANY"
                        elif row.get("supplier_types") and row.get("supplier_evidence"):
                            canonical = canonical_company_url(
                                row.get("final_url") or site
                            )
                            inserted = completed_db.execute(
                                "INSERT OR IGNORE INTO supplier_seen VALUES (?)",
                                (canonical,),
                            ).rowcount
                            if inserted:
                                suppliers_writer.writerow(
                                    dict(values, mail_provider=provider)
                                )
                                suppliers_output.flush()
                            suppliers += 1
                            label = "SUPPLIER" if inserted else "SUPPLIER DUPLICATE"
                        else:
                            writer.writerow(values)
                            output.flush()
                            succeeded += 1
                            label = "OK"
                        if (
                            label in {"OK", "REVIEW", "EVENT COMPANY"}
                            and not (
                                row.get("supplier_types")
                                and row.get("supplier_evidence")
                            )
                            and (row.get("emails") or row.get("contact_forms"))
                        ):
                            others_writer.writerow(values)
                            others_output.flush()
                        if label not in {"CASINO", "REJECTED", "EVENT COMPANY"} and (
                            row.get("event_detected") == "Yes"
                            or row.get("event_company") == "Yes"
                        ):
                            events_writer.writerow(
                                dict(values, review_reason=review_reason(row))
                            )
                            events_output.flush()
                        print(f"\r{' ' * 150}\r[{label}] {site}", flush=True)
                    completed_db.execute(
                        "INSERT OR IGNORE INTO completed VALUES (?)", (site,)
                    )
                    completed_db.commit()
                    if check_status():
                        print(
                            "STOP found in status.txt. Saving progress and stopping.",
                            flush=True,
                        )
                        return
                for site in islice(sites, len(completed)):
                    future = executor.submit(scan_with_supplier_mx, site)
                    futures[future] = site
                    pending.add(future)
                done = (
                    succeeded
                    + failed
                    + empty
                    + casino
                    + rejected
                    + review
                    + suppliers
                    + organisers
                )
                elapsed = time.monotonic() - started
                remaining = elapsed / done * (total - done) if done else None
                eta = (
                    f"{remaining / 60:.1f}m" if remaining is not None else "calculating"
                )
                active = sum(future.running() for future in pending)
                queued = total - done - active
                status = (
                    f"{done}/{total} ({done / total:.1%}) | OK {succeeded} | Suppliers {suppliers} | Event companies {organisers} | Empty {empty} | Casino {casino} | Rejected {rejected} | Review {review} | Failed {failed}"
                    f" | Active {active} | Queued {queued}"
                    f" | Elapsed {elapsed / 60:.1f}m | ETA {eta}"
                )
                print(f"\r{status:<150}", end="", flush=True)
        print(
            f"\nFinished. {succeeded} general, {suppliers} supplier scans, {organisers} event companies, {empty} empty, {casino} casino, {rejected} rejected, {review} review, {failed} failed "
            f"in {(time.monotonic() - started) / 60:.1f} minutes.",
            flush=True,
        )


def remove_completed_input_orr(completed_db):
    source = BASE / "input.txt"
    if not source.exists():
        return
    completed_count = completed_db.execute("SELECT COUNT(*) FROM completed").fetchone()[
        0
    ]
    if completed_count == 0:
        print("No saved domains to remove. Input cleanup skipped.", flush=True)
        return
    # Most interrupted runs have few completions: one bounded set avoids a
    # database call per input line. Larger runs use batched indexed queries.
    completed_set = None
    if completed_count <= 200000:
        completed_set = {
            row[0] for row in completed_db.execute("SELECT website FROM completed")
        }
    print(f"Cleaning input: {completed_count:,} saved domains...", flush=True)
    size = source.stat().st_size
    removed = checked = 0
    started = last_update = time.monotonic()
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8-sig",
            newline="",
            dir=BASE,
            prefix="input_remaining_",
            suffix=".tmp",
            delete=False,
        ) as destination:
            temporary = Path(destination.name)
            with source.open(encoding="utf-8-sig", newline="") as original:
                while True:
                    lines = list(islice(original, 500))
                    if not lines:
                        break
                    sites = [line.strip() for line in lines]
                    matches_set = completed_set
                    if matches_set is None:
                        placeholders = ",".join("?" for _ in sites)
                        matches_set = {
                            row[0]
                            for row in completed_db.execute(
                                "SELECT website FROM completed WHERE website IN ("
                                + placeholders
                                + ")",
                                sites,
                            )
                        }
                    retained = [
                        line
                        for line, site in zip(lines, sites)
                        if site not in matches_set
                    ]
                    destination.writelines(retained)
                    checked += len(lines)
                    removed += len(lines) - len(retained)
                    now = time.monotonic()
                    if now - last_update >= 1:
                        percent = min(100, original.buffer.tell() / max(size, 1) * 100)
                        print(
                            f"\rCleaning input: {percent:.1f}% | {checked:,} lines checked | "
                            f"{removed:,} removed | {now - started:.0f}s",
                            end="",
                            flush=True,
                        )
                        last_update = now
            destination.flush()
            os.fsync(destination.fileno())
        try:
            os.replace(temporary, source)
        except OSError:
            print(
                f"Could not replace input.txt. Remaining domains are preserved in {temporary}.",
                flush=True,
            )
            temporary = None
            raise
        print(
            f"\nInput cleanup finished: {removed:,} lines removed in {time.monotonic() - started:.1f}s.",
            flush=True,
        )
    finally:
        if temporary and temporary.exists():
            temporary.unlink()


def _get_locking_pids_windows(abs_path: str) -> list[tuple[int, str]]:
    import ctypes
    from ctypes import wintypes

    rstrtmgr = ctypes.windll.rstrtmgr
    ERROR_MORE_DATA = 234
    CCH_RM_MAX_APP_NAME = 255
    CCH_RM_MAX_SVC_NAME = 63

    class RM_UNIQUE_PROCESS(ctypes.Structure):
        _fields_ = [
            ("dwProcessId", wintypes.DWORD),
            ("ProcessStartTime", wintypes.FILETIME),
        ]

    class RM_PROCESS_INFO(ctypes.Structure):
        _fields_ = [
            ("Process", RM_UNIQUE_PROCESS),
            ("strAppName", wintypes.WCHAR * (CCH_RM_MAX_APP_NAME + 1)),
            ("strServiceShortName", wintypes.WCHAR * (CCH_RM_MAX_SVC_NAME + 1)),
            ("ApplicationType", wintypes.DWORD),
            ("AppStatus", wintypes.ULONG),
            ("TSSessionId", wintypes.DWORD),
            ("bRestartable", wintypes.BOOL),
        ]

    session_handle = wintypes.DWORD()
    session_key = ctypes.create_unicode_buffer(33)

    if rstrtmgr.RmStartSession(ctypes.byref(session_handle), 0, session_key) != 0:
        return []

    try:
        file_array = (wintypes.LPCWSTR * 1)(abs_path)
        if (
            rstrtmgr.RmRegisterResources(
                session_handle, 1, file_array, 0, None, 0, None
            )
            != 0
        ):
            return []

        n_proc_info_needed = wintypes.UINT(0)
        n_proc_info = wintypes.UINT(0)
        reboot_reasons = wintypes.DWORD(0)

        res = rstrtmgr.RmGetList(
            session_handle,
            ctypes.byref(n_proc_info_needed),
            ctypes.byref(n_proc_info),
            None,
            ctypes.byref(reboot_reasons),
        )
        if res != ERROR_MORE_DATA or n_proc_info_needed.value == 0:
            return []

        n_proc_info.value = n_proc_info_needed.value
        process_info = (RM_PROCESS_INFO * n_proc_info.value)()

        res = rstrtmgr.RmGetList(
            session_handle,
            ctypes.byref(n_proc_info_needed),
            ctypes.byref(n_proc_info),
            process_info,
            ctypes.byref(reboot_reasons),
        )
        if res != 0:
            return []

        return [
            (process_info[i].Process.dwProcessId, process_info[i].strAppName)
            for i in range(n_proc_info.value)
        ]
    finally:
        rstrtmgr.RmEndSession(session_handle)


def _get_locking_pids_linux(abs_path: str) -> list[tuple[int, str]]:
    results = []
    target_real = os.path.realpath(abs_path)

    for entry in os.scandir("/proc"):
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        fd_dir = os.path.join(entry.path, "fd")
        try:
            for fd in os.scandir(fd_dir):
                try:
                    clean_target = os.readlink(fd.path).removesuffix(" (deleted)")
                    if os.path.realpath(clean_target) == target_real:
                        comm_path = os.path.join(entry.path, "comm")
                        app_name = (
                            Path(comm_path).read_text().strip()
                            if os.path.exists(comm_path)
                            else "unknown"
                        )
                        results.append((pid, app_name))
                        break
                except OSError:
                    continue
        except (PermissionError, FileNotFoundError):
            continue
    return results


def force_unlock_file(file_path: str) -> None:
    """Terminates any external process holding a lock on file_path."""
    abs_path = os.path.abspath(file_path)
    if not os.path.exists(abs_path):
        return

    system = platform.system()
    if system == "Windows":
        locking_processes = _get_locking_pids_windows(abs_path)
    elif system == "Linux":
        locking_processes = _get_locking_pids_linux(abs_path)
    else:
        return

    current_pid = os.getpid()
    for pid, app_name in locking_processes:
        if pid == current_pid:
            continue
        print(f"Stopping locking process: {app_name} (PID: {pid})", flush=True)
        try:
            os.kill(pid, signal.SIGTERM)
            if system != "Windows":
                time.sleep(0.1)
                try:
                    os.kill(pid, 0)
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        except (PermissionError, ProcessLookupError):
            pass

    if locking_processes:
        time.sleep(0.3)


def remove_completed_input(completed_db):
    source = BASE / "input.txt"
    if not source.exists():
        return
    completed_count = completed_db.execute("SELECT COUNT(*) FROM completed").fetchone()[
        0
    ]
    if completed_count == 0:
        print("No saved domains to remove. Input cleanup skipped.", flush=True)
        return

    completed_set = None
    if completed_count <= 200000:
        completed_set = {
            row[0] for row in completed_db.execute("SELECT website FROM completed")
        }
    print(f"Cleaning input: {completed_count:,} saved domains...", flush=True)
    size = source.stat().st_size
    removed = checked = 0
    started = last_update = time.monotonic()
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8-sig",
            newline="",
            dir=BASE,
            prefix="input_remaining_",
            suffix=".tmp",
            delete=False,
        ) as destination:
            temporary = Path(destination.name)
            with source.open(encoding="utf-8-sig", newline="") as original:
                while True:
                    lines = list(islice(original, 500))
                    if not lines:
                        break
                    sites = [line.strip() for line in lines]
                    matches_set = completed_set
                    if matches_set is None:
                        placeholders = ",".join("?" for _ in sites)
                        matches_set = {
                            row[0]
                            for row in completed_db.execute(
                                "SELECT website FROM completed WHERE website IN ("
                                + placeholders
                                + ")",
                                sites,
                            )
                        }
                    retained = [
                        line
                        for line, site in zip(lines, sites)
                        if site not in matches_set
                    ]
                    destination.writelines(retained)
                    checked += len(lines)
                    removed += len(lines) - len(retained)
                    now = time.monotonic()
                    if now - last_update >= 1:
                        percent = min(100, original.buffer.tell() / max(size, 1) * 100)
                        print(
                            f"\rCleaning input: {percent:.1f}% | {checked:,} lines checked | "
                            f"{removed:,} removed | {now - started:.0f}s",
                            end="",
                            flush=True,
                        )
                        last_update = now
            destination.flush()
            os.fsync(destination.fileno())

        # Release any external lock on input.txt and retry briefly if antivirus/sync holds it
        for attempt in range(5):
            try:
                force_unlock_file(str(source))
                os.replace(temporary, source)
                break
            except OSError:
                if attempt == 4:
                    print(
                        f"\nCould not replace input.txt. Remaining domains are preserved in {temporary}.",
                        flush=True,
                    )
                    temporary = None
                    raise
                time.sleep(0.5)

        print(
            f"\nInput cleanup finished: {removed:,} lines removed in {time.monotonic() - started:.1f}s.",
            flush=True,
        )
    finally:
        if temporary and temporary.exists():
            temporary.unlink()


def repair_missing_languages():
    """Rescan rows with missing language fields and update them in place."""
    result_files = (
        "output.csv",
        "others.csv",
        "suppliers_results.csv",
        "events_results.csv",
        "review_results.csv",
        "rejected_results.csv",
        "casino_results.csv",
        "empty_results.csv",
    )
    targets = {}
    for filename in result_files:
        path = RESULTS_DIR / filename
        if not path.exists() or not path.stat().st_size:
            continue
        with path.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            rows = list(reader)
            fields = reader.fieldnames or []
        if "primary_language" not in fields:
            continue
        missing = [
            row
            for row in rows
            if (row.get("primary_language") or "").strip().lower() in {"", "unknown"}
            and (row.get("website") or "").strip()
        ]
        if missing:
            targets[filename] = (fields, rows, missing)

    domains = list(
        dict.fromkeys(
            row.get("website", "").strip()
            for _, _, missing in targets.values()
            for row in missing
        )
    )
    if not domains:
        print(
            "No result rows with blank or Unknown primary_language were found.",
            flush=True,
        )
        return

    print(f"Rescanning language for {len(domains):,} existing websites.", flush=True)
    refreshed = {}
    with ThreadPoolExecutor(max_workers=THREADS) as executor:
        futures = {executor.submit(scan, site): site for site in domains}
        finished = 0
        for future, site in futures.items():
            try:
                row = future.result()
            except Exception as error:
                print(
                    f"[LANGUAGE RETRY FAILED] {site} -- {type(error).__name__}: {clean(str(error))}",
                    flush=True,
                )
            else:
                if (
                    row.get("primary_language") or "Unknown"
                ).strip().lower() != "unknown":
                    refreshed[site] = row
            finished += 1
            print(
                f"\rLanguage repair: {finished:,}/{len(domains):,}", end="", flush=True
            )
    print(flush=True)

    updated = 0
    for filename, (fields, rows, _) in targets.items():
        changed = False
        for old in rows:
            if (old.get("primary_language") or "").strip().lower() not in {
                "",
                "unknown",
            }:
                continue
            site = (old.get("website") or "").strip()
            new = refreshed.get(site)
            if not new:
                continue
            for field in (
                "primary_language",
                "languages",
                "available_languages",
                "language_detection",
            ):
                if field in fields:
                    old[field] = csv_value(new.get(field, ""))
            changed = True
            updated += 1
        if not changed:
            continue
        path = RESULTS_DIR / filename
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8-sig",
                newline="",
                dir=RESULTS_DIR,
                prefix=f"{path.stem}_language_repair_",
                suffix=".tmp",
                delete=False,
            ) as stream:
                temporary = Path(stream.name)
                writer = csv.DictWriter(stream, fields, extrasaction="ignore")
                writer.writeheader()
                writer.writerows(rows)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            if temporary and temporary.exists():
                temporary.unlink()
    print(f"Updated language fields for {updated:,} existing rows.", flush=True)


def repair_supplier_mx(path):
    """Check missing or inconclusive MX results without rescanning websites."""
    temporary = None
    checked = 0
    unknown = 0
    try:
        with path.open(encoding="utf-8-sig", newline="") as source:
            reader = csv.DictReader(source)
            fields = reader.fieldnames or []
            if "website" not in fields:
                raise ValueError("Supplier CSV has no website column")
            fields = list(fields)
            if "mail_provider" not in fields:
                fields.append("mail_provider")
            with (
                tempfile.NamedTemporaryFile(
                    mode="w",
                    encoding="utf-8-sig",
                    newline="",
                    dir=path.parent,
                    delete=False,
                ) as destination,
                ThreadPoolExecutor(max_workers=THREADS) as executor,
            ):
                temporary = Path(destination.name)
                writer = csv.DictWriter(destination, fields)
                writer.writeheader()
                while batch := list(islice(reader, THREADS * 4)):
                    pending = [
                        (
                            row,
                            executor.submit(
                                mail_provider, row.get("final_url") or row["website"]
                            ),
                        )
                        for row in batch
                        if (row.get("mail_provider") or "").strip().lower()
                        in {"", "unknown"}
                        and (row.get("final_url") or row.get("website"))
                    ]
                    for row, future in pending:
                        provider = future.result()
                        row["mail_provider"] = provider
                        checked += 1
                        unknown += provider == "Unknown"
                    writer.writerows(batch)
                    if pending:
                        print(
                            f"MX checked: {checked:,} | Unknown: {unknown:,}",
                            flush=True,
                        )
                destination.flush()
                os.fsync(destination.fileno())
        if checked or "mail_provider" not in (reader.fieldnames or []):
            os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    print(f"Finished: {checked:,} checked, {unknown:,} still Unknown.", flush=True)


def main():
    global RESULTS_DIR
    RESULTS_DIR = BASE
    if len(sys.argv) > 1 and sys.argv[1] == "--repair-supplier-mx":
        if len(sys.argv) > 3:
            raise SystemExit(
                "Usage: py website_scanner.py --repair-supplier-mx [supplier CSV]"
            )
        path = (
            Path(sys.argv[2]) if len(sys.argv) == 3 else BASE / "suppliers_results.csv"
        )
        try:
            repair_supplier_mx(path)
        except (OSError, ValueError, csv.Error) as error:
            raise SystemExit(f"Supplier MX repair failed for {path}: {error}") from None
        return
    if "--repair-languages" in sys.argv[1:]:
        try:
            repair_missing_languages()
        except PermissionError as error:
            raise SystemExit(
                f"Could not update a results CSV because it is open or locked: {error}. "
                "Close CSV files in Excel and try again."
            ) from None
        except OSError as error:
            raise SystemExit(f"Language repair failed: {error}") from None
        return
    input_path = BASE / "input.txt"
    unaltered_input_path = BASE / "unaltered_input.txt"
    if not unaltered_input_path.exists():
        try:
            loaded_bytes = load_input_txt_from_db(unaltered_input_path)
        except RuntimeError as error:
            raise SystemExit(str(error)) from None
        print(
            f"Loaded {loaded_bytes:,} bytes into unaltered_input.txt from the database.",
            flush=True,
        )
    if not input_path.exists():
        try:
            copy_input_file(unaltered_input_path, input_path)
        except OSError as error:
            raise SystemExit(f"Could not restore input.txt: {error}") from None
        print("Restored input.txt from unaltered_input.txt.", flush=True)
    try:
        prepare_outputs()
    except PermissionError as error:
        print(f"Existing result files are locked: {error}", flush=True)
        try:
            RESULTS_DIR = Path(tempfile.mkdtemp(prefix="scan_results_", dir=BASE))
            prepare_outputs()
        except OSError as new_error:
            raise SystemExit(
                f"Cannot create a writable results folder: {new_error}"
            ) from None
        print("Continuing with separate result files.", flush=True)
    except OSError as error:
        raise SystemExit(f"Cannot prepare result files: {error}") from None
    print(f"Results folder: {RESULTS_DIR}", flush=True)
    # SQLite avoids keeping millions of completed domains in RAM.
    with tempfile.TemporaryDirectory(prefix="scanner_completed_") as folder:
        with closing(
            sqlite3.connect(str(Path(folder) / "completed.sqlite"))
        ) as completed_db:
            completed_db.execute("CREATE TABLE completed (website TEXT PRIMARY KEY)")
            try:
                run_scan(completed_db)
            except KeyboardInterrupt:
                print("\nStopping. Completed results are saved.", flush=True)
            except OSError as error:
                raise SystemExit(
                    f"File access failed: {error}\n"
                    "Close files held by other programs before restarting."
                ) from None
            finally:
                print("Removing saved domains from input.txt...", flush=True)
                try:
                    remove_completed_input(completed_db)
                except OSError as error:
                    print(
                        f"Input cleanup failed: {error}\n"
                        "Saved results are available, but input.txt may still contain "
                        "processed domains. Close programs using input.txt before restarting.",
                        flush=True,
                    )
                else:
                    print("input.txt now contains unfinished domains.", flush=True)
                try:
                    upload_supplier_results_to_db()
                except (OSError, ValueError, RuntimeError) as error:
                    print(f"Supplier results upload failed: {error}", flush=True)
                try:
                    upload_scan_stats_to_db()
                except (OSError, ValueError, RuntimeError, csv.Error) as error:
                    print(f"Scan stats upload failed: {error}", flush=True)
                time.sleep(30)  # Allow final output to flush before exit


if __name__ == "__main__":
    main()
