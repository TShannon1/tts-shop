#!/usr/bin/env python3
# Version v7.10 · 2026-11-17
"""Build Tony's Tech Support shop from distributor price/stock feeds.

Reads the Leader Computers and Dicker Data reseller feeds, keeps the product
categories that suit Tony's clients, picks the better supplier for each item,
applies Tony's pricing rules and writes a static website to ./site.

Feed links are private (they contain account tokens). They are read from the
environment variables LEADER_FEED_URL and DICKER_FEED_URL (GitHub secrets),
or from local files with --leader-file / --dicker-file for testing.

Only selling prices are written to the site. Buy prices never leave this script.
"""
import argparse, csv, io, json, math, os, re, shutil, sys, time, urllib.request, urllib.parse, urllib.error, datetime, html

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG = json.load(open(os.path.join(ROOT, "config.json")))

# ---------------------------------------------------------------- categories
# Each shop category lists patterns that match "Category > Subcategory" text
# from either distributor. Patterns are case-insensitive regular expressions.
CATEGORIES = [
    ("laptops", "Laptops", [
        r"^notebooks > (\d+(\.\d)? inch|notebooks|)$", r"^notebooks/2-in-1", r"^notebooks$",
        r"^notebooks > .*notebook$", r"^notebooks > (asus commercial|msi t1)$",
        r"^notebooks - resistance"]),
    ("desktops", "Desktops & All-in-Ones", [
        r"^desktops > (desktops|all.?in.?one|small form fac.*|micro.*|tiny|24 inch|mini tower|ultra.*form.*)$",
        r"^systems - desktop \(leader\) > ", r"^systems - nuc/sff/aio > (aio.*|asus nuc|desktop - commercial|gaming|surveillance|thin client)$",
        r"^systems nuc/pc-stick/aio \(leader\) > (aio.*|nuc.*)$"]),
    ("tablets", "Tablets", [r"^tablets > \d+ inch$", r"^tablets$", r"^tablets > tablets", r"^tablets > .*tablets$"]),
    # Handheld gaming PCs are found by name (see HANDHELD_NAME), whatever category the supplier files them under.
    ("handhelds", "Handheld Gaming PCs", []),
    ("monitors", "Monitors", [r"^displays > (19|21|22|23|24|25|27|28|31|32|34|38) inch$", r"^monitors"]),
    ("backup", "Backup Drives & Storage", [
        r"^storage > portable hdd$", r"^storage media > (portable hdd|usb drives)$", r"^storage > nas$",
        r"^hard drives - external", r"^backup, nas & storage", r"^flash memory",
        r"^usb, bluetooth & ieee > (usb flash drives|usb[23]\.0 memory thumb drive)$"]),
    ("printers", "Printers & Scanners", [
        r"^printers > (laser mono|laser colour|inkjet|ink|ecotanks|printers)$", r"^printer hardware > (?!.*(options|crafting|accessor))", r"^printer hardware$", r"^scanner"]),
    ("networking", "Wi-Fi & Networking", [
        r"^networking > (router|routers|unmanaged switch)$", r"^network - consumer > (3g/4g capable routers|mesh networking|nbn vdsl modem routers|network switches|unmanaged switches|range extenders|wireless access points|wireless routers|powerline|usb network adapters)$",
        r"^network - modem/router"]),
    ("accessories", "Accessories", [
        r"^peripherals > (docking solutions|docking|usb-c docks|usb-c hubs|hubs|usb-a hubs|keyboard|ergonomics|speakers|audio video|laptop stand|usb-c multiport adap.*)$",
        r"^peripherals > (adapters|dp and mdp display a.*|hdmi and dvi display.*|usb-c display adapte.*|display and video ad.*|usb and thunderbolt.*|thunderbolt 3 displa.*)$",
        r"^networking > (adapters|laptop network adapt.*)$",
        r"^bags and cases > (\d+ inch|accessories|apple devices|surface devices|samsung devices|tablets|fitted cases)$",
        r"^(keyboards|mouse|notebook accessories|web cams|speakers, headsets & mic|dvd & bluray drives|macbook accessories)",
        r"^usb, bluetooth & ieee > (usb hubs|usb adapters & accessories|card readers|usb3\.0 connect & charge)$",
        r"^cables > (convertors|usb-c cables converters adapters)$", r"^ipad, tablet & surface (keyboard|cases)"]),
]
EXCLUDE_NAME = re.compile(
    r"warranty|care ?pack|next business day|\bnbd\b|hardware support|support plan|travel coverage|accidental damage|\bservice|licen[cs]e|subscription|training|\bedu\b|education only|"
    r"soh only|\bspare\b|replacement part|cleaning|rack ?mount|"
    r"\bpoe\b|enterprise|server|buy [2-9]\b|buy two|\b[2-9] ?x ?bonus|\b\d+ ?x ?bundle|\bpack of \d+|smartnet|software upgrade|pc kit|barebone|\(0/\d\)", re.I)
# Handheld gaming PCs (most can plug into a dock to become a desktop).
HANDHELD_NAME = re.compile(r"legion go|rog ally|xbox ally|\bmsi claw|steam deck|zotac zone|ayaneo|onexplayer|gpd win|handheld (gaming )?pc|game console", re.I)
# Refurbished / ex-demo stock is kept for computers, tablets and handhelds only, and labelled clearly.
REFURB_NAME = re.compile(r"refurb|renewed|pre-?owned|demo unit|ex-?demo|\bdemo\b|\bgrade [abc]\b", re.I)
REFURB_CATS = {"laptops", "desktops", "tablets", "handhelds"}
# Accessories this broad need a sanity filter so the shop stays home/small-business friendly.
MAX_PRICE_BY_CAT = {"networking": 800, "backup": 2500, "accessories": 1200, "monitors": 2500, "printers": 2000}


EXCLUDE_PATH = re.compile(r"warranty|onsie|spare parts|server|rackmount|kiosk|signage|barebone", re.I)


def cat_for(path):
    p = path.strip().lower()
    if EXCLUDE_PATH.search(p):
        return None
    for cid, _name, pats in CATEGORIES:
        for pat in pats:
            if re.search(pat, p):
                return cid
    return None


# Ingram files its products under its own category names, so match those by keyword (checked in this order).
INGRAM_CATS = [
    ("tablets", r"\btablets?\b|\bipad\b|\bchromebook\b"),
    ("laptops", r"\bnotebooks?\b|\blaptops?\b|\bultrabook"),
    ("desktops", r"all.?in.?one|\baio\b|\bdesktops?\b|mini ?pc|\bnuc\b|small form factor|\bworkstation\b"),
    ("monitors", r"\bmonitors?\b|\bdisplays?\b"),
    ("printers", r"\bprinters?\b|\bscanners?\b|multifunction"),
    ("networking", r"\brouters?\b|\bmesh\b|access point|network switch|\bswitches\b|powerline|range extender"),
    ("backup", r"external (hard|ssd|drive|hdd)|portable (hdd|ssd|drive)|\bnas\b|usb flash|flash drive|memory card"),
    ("accessories", r"docking|\bdocks?\b|\busb hubs?\b|keyboards?|\bmice\b|\bmouse\b|web ?cams?|headsets?|speakers?|laptop bags?|carry(ing)? cases?|backpacks?|display adapters?"),
]


def cat_for_ingram(it):
    if EXCLUDE_PATH.search(it["path"].lower()):
        return None
    text = (it["path"] + " " + it["name"]).lower()
    for cid, pat in INGRAM_CATS:
        if re.search(pat, it["path"].lower()) or (cid in ("accessories",) and re.search(pat, text)):
            return cid
    return None


# ---------------------------------------------------------------- helpers
ACRONYMS = {"HP", "AMD", "USB", "SSD", "HDD", "FHD", "UHD", "QHD", "WUXGA", "WQXGA", "OLED", "IPS", "LED", "LCD",
            "RAM", "DDR4", "DDR5", "NVME", "PCIE", "HDMI", "VGA", "DP", "AI", "PC", "WIFI", "WI-FI", "BT", "LTE",
            "5G", "4G", "NAS", "TB", "GB", "MB", "OS", "PRO", "II", "III", "IV", "W11", "W11P", "W11H", "WIN11",
            "UK", "AU", "US", "MFC", "ADF", "A4", "A3", "LAN", "WAN", "AX", "AC", "RGB", "KVM", "QWERTY", "ASUS",
            "MSI", "LG", "NUC", "AIO", "SFF", "USB-C", "USB-A", "2-IN-1", "TKL", "ANC", "IR", "ARM", "PD", "HD", "KB",
            "GBE", "RJ45", "SD", "TV", "BT", "WL", "STM", "HP", "MFF", "QLED", "VA", "TN", "SATA", "M.2", "ESD", "XL"}
SMALL_WORDS = {"TO", "UP", "OF", "FOR", "AND", "WITH", "OR", "IN", "ON", "THE", "A", "AN", "AT", "BY", "VIA", "PLUS"}


def nice_case(s):
    """Turn SHOUTY DISTRIBUTOR TEXT into readable text, keeping model codes intact."""
    s = re.sub(r"\s+", " ", (s or "").replace("*", "")).strip(" ,-")
    letters = [c for c in s if c.isalpha()]
    if not letters or sum(c.isupper() for c in letters) / len(letters) < 0.7:
        return s
    out = []
    for w in s.split(" "):
        core = re.sub(r"[^\w\-+/.]", "", w).upper()
        if core in SMALL_WORDS and out:
            out.append(w.lower())
        elif core in ACRONYMS or any(ch.isdigit() for ch in w):
            out.append(w)
        elif "/" in w or "-" in w:
            parts = re.split(r"([/-])", w)
            out.append("".join(x if (x.upper() in ACRONYMS or any(c.isdigit() for c in x) or x in "/-")
                               else x[:1].upper() + x[1:].lower() for x in parts))
        else:
            out.append(w[:1].upper() + w[1:].lower())
    return " ".join(out)


def num(v):
    try:
        return float(re.sub(r"[^\d.\-]", "", str(v)) or "nan")
    except ValueError:
        return float("nan")


def qty(v):
    v = str(v or "").strip()
    if not v:
        return 0
    m = re.search(r"\d+", v)
    n = int(m.group()) if m else 0
    if v.startswith(">"):
        n += 1
    return n


def norm_mpn(s):
    return re.sub(r"[^A-Z0-9]", "", (s or "").upper())


def specs_for(name, cat):
    """Pull a few easy-to-read key specs out of the product name."""
    t = name.upper()
    out = []
    m = re.search(r"(\d{2}(?:\.\d)?)\s*(?:\"|''|INCH|IN\b|”)", t)
    if m and cat in ("laptops", "tablets", "monitors", "desktops"):
        out.append(f"{m.group(1)}\" screen")
    cpu = re.search(r"(\b[UC][3579]-\d{3}\w*|CORE\s?(?:ULTRA\s?)?[3579](?:[- ]\d{3,5}\w*)?|ULTRA\s?[579](?:[- ]\d{3}\w*)?|I[3579][- ]\d{4,5}\w*|RYZEN\s?(?:AI\s?)?[3579](?:\s?PRO)?(?:[- ]\d{3,4}\w*)?|R[3579][- ]\d{3,4}\w*|SNAPDRAGON\s?X\w*(?:\s?(?:PLUS|ELITE))?|CELERON\s?\w*|N[0-9]{3}\b|M[1-5](?:\s?(?:PRO|MAX))?\b)", t)
    if cpu and cat in ("laptops", "desktops", "tablets"):
        out.append(nice_case(cpu.group(1)).replace("Core", "Core").strip())
    gbs = re.findall(r"(\d{1,4})\s?(GB|TB)\b", t)
    if gbs and cat in ("laptops", "desktops", "tablets"):
        ram = [int(a) for a, u in gbs if u == "GB" and int(a) in (4, 8, 12, 16, 18, 24, 32, 36, 48, 64, 96, 128)]
        sto = [f"{a}{u}" for a, u in gbs if (u == "TB") or (u == "GB" and int(a) >= 128)]
        if ram:
            out.append(f"{ram[0]}GB memory")
        if sto:
            out.append(f"{sto[-1]} storage")
    if cat == "backup":
        m = re.search(r"(\d{1,3}(?:\.\d)?)\s?(TB|GB)\b", t)
        if m:
            out.append(f"{m.group(1)}{m.group(2)} capacity")
    if re.search(r"TOUCH", t) and not re.search(r"NON[- ]?TOUCH", t):
        out.append("Touchscreen")
    if re.search(r"W11P|WIN(?:DOWS)?\s?11\s?PRO|W11 PRO", t):
        out.append("Windows 11 Pro")
    elif re.search(r"W11H|WIN(?:DOWS)?\s?11|W11\b", t):
        out.append("Windows 11")
    return out[:6]


def derive(name, cat):
    """Numbers used by the use-case filter and the device picker."""
    t = name.upper()
    d = {}
    gbs = [(int(a), u) for a, u in re.findall(r"(\d{1,4})\s?(GB|TB)\b", t)]
    ram = [a for a, u in gbs if u == "GB" and a in (4, 8, 12, 16, 18, 24, 32, 36, 48, 64, 96, 128, 192)]
    sto = [a * (1000 if u == "TB" else 1) for a, u in gbs if u == "TB" or a >= 128]
    if ram: d["ram"] = ram[0]
    if sto: d["sto"] = max(sto)
    m = re.search(r"(\d{2}(?:\.\d)?)\s*(?:\"|''|INCH|IN\b|”|-INCH)", t)
    if not m and cat == "tablets":
        m = re.search(r"\b(\d{1,2}(?:\.\d)?)\s*(?:\"|''|INCH|IN\b|”|-INCH)", t)
    if not m and cat == "laptops":
        m = re.search(r"\b(1[1-8](?:\.\d)?)\b(?= ?(?:\"|WUXGA|WQXGA|FHD|QHD|UHD|OLED|2\.[58]K|3K|TOUCH|AI\b))", t)
    if m and cat in ("laptops", "tablets", "monitors", "desktops"):
        try:
            v = float(m.group(1))
            if 10 <= v <= 34 or (cat == "tablets" and 7 <= v < 10): d["scr"] = v
        except ValueError:
            pass
    tier = 0
    if re.search(r"I9|ULTRA ?9|\bU9|RYZEN ?(AI ?)?9|\bR9\b|HX\b|M[1-5] ?MAX", t): tier = 4
    elif re.search(r"I7|CORE ?7|ULTRA ?7|\bU7|\bC7|RYZEN ?(AI ?)?7|\bR7\b|SNAPDRAGON X ?ELITE|M[1-5] ?PRO|XEON", t): tier = 3
    elif re.search(r"I5|CORE ?5|ULTRA ?5|\bU5|\bC5|RYZEN ?(AI ?)?5|\bR5\b|SNAPDRAGON|\bM[1-5]\b", t): tier = 2
    elif re.search(r"I3|CORE ?3|\bC3|RYZEN ?3|\bR3\b|CELERON|PENTIUM|ATHLON|\bN\d{3}\b|\bN\d{4}\b", t): tier = 1
    if tier: d["cpu"] = tier
    if re.search(r"RTX|GTX|RADEON RX|\bRX ?\d{4}|ARC A\d|QUADRO", t): d["gpu"] = 1
    if (re.search(r"TOUCH", t) and not re.search(r"NON[- ]?TOUCH", t)) or (cat == "laptops" and re.search(r"\bTS\b", t)): d["tch"] = 1
    if re.search(r"FLIP|X360|2-IN-1|2 IN 1|YOGA|DETACHABLE", t): d["flip"] = 1
    if cat == "monitors":
        res = 0
        if re.search(r"\b5K\b|5120 ?X ?2880", t): res = 2880
        elif re.search(r"\b4K\b|UHD|3840 ?X ?2160|2160P", t): res = 2160
        elif re.search(r"WQHD|QHD|2560 ?X ?1440|3440 ?X ?1440|1440P|2K\b", t): res = 1440
        elif re.search(r"WUXGA|1920 ?X ?1200", t): res = 1200
        elif re.search(r"FHD|FULL ?HD|1920 ?X ?1080|1080P", t): res = 1080
        elif re.search(r"1366 ?X ?768|\bHD\b", t): res = 768
        if res: d["res"] = res
        hz = re.search(r"(\d{2,3}) ?HZ", t)
        if hz and 50 <= int(hz.group(1)) <= 540: d["hz"] = int(hz.group(1))
    if cat == "tablets" and gbs:
        d["sto"] = max(a * (1000 if u == "TB" else 1) for a, u in gbs if u == "TB" or a >= 16)
    if cat == "backup" and gbs:
        caps = [a * (1000 if u == "TB" else 1) for a, u in gbs]
        d["sto"] = max(caps)
    return d


# ---------------------------------------------------------------- shop sections inside Accessories, and connectors
SECTIONS = [  # (id, name) — products stay in Accessories as well
    ("hubs", "USB Hubs & Docks"), ("adapters", "Adapters"), ("bags", "Bags & Cases"), ("kbm", "Keyboards & Mice"),
]
CONNECTORS = [  # (label, pattern) in the order shown to clients
    ("USB-C", r"USB[- ]?C\b|TYPE[- ]?C|USB4"), ("Thunderbolt", r"THUNDERBOLT|\bTB ?[345]\b"), ("USB-A", r"USB[- ]?A\b|USB ?[23]\.\d(?![- ]?(C|TYPE))(?! TO)|\d ?X ?USB\b(?![- ]?C)|USB ?\(\d\)|USB PORTS?\b|USB HUB"),
    ("HDMI", r"HDMI"), ("DisplayPort", r"DISPLAYPORT|\bDP\b(?!S)|\bDP ?1\.\d"), ("Mini DisplayPort", r"MINI ?DISPLAYPORT|\bMDP\b|MINI ?DP"),
    ("VGA", r"\bVGA\b"), ("DVI", r"\bDVI\b"), ("Ethernet", r"ETHERNET|\bRJ-?45\b|GBE\b|\bLAN\b|GIGABIT|NIC\b"),
    ("SD card", r"\bSD\b|MICRO ?SD|CARD READER"), ("Audio (3.5mm)", r"3\.5 ?MM|AUDIO"), ("Lightning", r"LIGHTNING"), ("Micro-USB", r"MICRO[- ]?USB|MICRO[- ]?B\b"),
]


def sections_for(cat, name, path):
    """Which extra shop sections an accessory also appears in."""
    if cat != "accessories":
        return []
    n, pth = name.upper(), path.upper()
    out = []
    kbm = re.search(r"KEYBOARD|\bMOUSE\b|\bMICE\b|KEYPAD|TRACKBALL|TRACKPAD", n) and not re.search(r"\bBAG\b|CASE\b|SLEEVE|MOUSE ?PAD|MOUSEPAD|WRIST ?REST|TRAY\b|DOCK", n)
    if kbm:
        out.append("kbm")
    if re.search(r"\bHUB\b|DOCK|MULTIPORT|MULTI-PORT|PORT REPLICATOR|\d ?-?IN-?1\b", n) and not re.search(r"DRIVE DOCK|DUPLICATOR|ENCLOSURE|HARD DRIVE|SSD DOCK|\bBAG\b|CASE\b", n) and not kbm:
        out.append("hubs")
    named = re.search(r"ADAPT|CONVERTER|DONGLE", n)
    internal = re.search(r"PCIE|PCI EXPRESS|PCI-E|SLOT PLATE|BRACKET|HEADER|INTERNAL", n)
    if not internal and (named or ("hubs" not in out and re.search(r"\bTO\b.*(HDMI|DISPLAYPORT|VGA|DVI|ETHERNET|USB)", n))) and not ("hubs" in out and re.search(r"\bHUB\b", n)) \
            and not kbm and not re.search(r"POWER ADAPT|\bAC ADAPT|CHARGER|\bW\b ADAPT|\d+W\b", n):
        out.append("adapters")
    if re.search(r"\bBAG\b|BACKPACK|SLEEVE|BRIEFCASE|MESSENGER|TOPLOAD|TOP LOAD|TOTE\b|CARRY ?CASE|LAPTOP CASE|NOTEBOOK CASE|\bCASE\b|FOLIO|POUCH", n) or pth.startswith("BAGS AND CASES"):
        if not re.search(r"CASE FAN|PHONE CASE", n):
            out.append("bags")
    return out


def connectors_for(name):
    """For hubs, docks and adapters: what it plugs into (ci) and what you can connect to it (co)."""
    n = name.upper().replace("TYPE-C", "USB-C")
    def found(text):
        f = [lab for lab, pat in CONNECTORS if re.search(pat, text)]
        if "Mini DisplayPort" in f and not re.search(r"(?<!MINI )(?<!MINI)DISPLAYPORT|(?<!M)\bDP\b", text.replace("MINI DISPLAYPORT", "").replace("MINI DP", "")):
            f.remove("DisplayPort") if "DisplayPort" in f else None
        return f
    m = re.search(r"\bTO\b", n)
    if m:
        ci, co = found(n[:m.start()]), found(n[m.end():])
        ci = [c for c in ci if c not in ("SD card", "Audio (3.5mm)", "Ethernet")][:2]
        if re.search(r"WITH USB-?A (ADAPT|CONVERT)", n):
            ci.append("USB-A"); co = [c for c in co if c != "USB-A"]
    else:
        allc = found(n)
        if "Thunderbolt" in allc: ci = ["Thunderbolt", "USB-C"] if "USB-C" in allc else ["Thunderbolt"]
        elif "USB-C" in allc: ci = ["USB-C"]
        else: ci = ["USB-A"]
        co = [c for c in allc if c not in ci]
        if re.search(r"\bHUB\b", n) and not co:
            co = ["USB-A"]
    if "Thunderbolt" in ci and "USB-C" not in ci:
        ci.append("USB-C")  # Thunderbolt 3/4 devices plug into USB-C shaped ports
    if not ci and co:
        ci = ["USB-A"] if "USB" in n else []
    ports = [int(x) for x in re.findall(r"(\d{1,2}) ?-?(?:PORTS?\b|IN-?1\b)", n) if 1 < int(x) <= 20]
    return {"ci": ci, "co": [c for c in co if c not in ci or len(set(co)) == 1], "pt": max(ports) if ports else 0}


def use_cases(cat, d):
    """Which everyday uses a device suits, based on its specs."""
    if cat == "handhelds":
        return ["everyday", "gaming", "portable"]
    if cat not in ("laptops", "desktops"):
        return []
    ram, cpu, sto = d.get("ram", 0), d.get("cpu", 0), d.get("sto", 0)
    u = []
    if ram >= 8 and cpu >= 1: u.append("everyday")
    if ram >= 8 and cpu >= 2: u.append("study")
    if ram >= 16 and cpu >= 2: u.append("business")
    if ram >= 16 and cpu >= 3 and sto >= 512: u.append("creative")
    if d.get("gpu") and ram >= 16: u.append("gaming")
    if cat == "laptops" and 0 < d.get("scr", 0) <= 14.5: u.append("portable")
    if (cat == "laptops" and d.get("scr", 0) >= 15.5) or cat == "desktops": u.append("bigscreen")
    return u


def os_for(brand, name, cat):
    t = (brand + " " + name).upper()
    if re.search(r"\bAPPLE\b|MACBOOK|IMAC|MAC MINI|MAC STUDIO|IPAD", t):
        return "mac"
    if re.search(r"CHROMEBOOK|CHROME OS", t):
        return "chrome"
    if cat in ("laptops", "desktops") or re.search(r"WINDOWS|W11", t):
        return "windows"
    return ""


# ---------------------------------------------------------------- feed readers
def fetch(url, label):
    req = urllib.request.Request(url, headers={"User-Agent": "TTS-shop-builder/1.0"})
    with urllib.request.urlopen(req, timeout=300) as r:
        data = r.read()
    text = data.decode("utf-8-sig", errors="replace")
    if text.lstrip().startswith("{") and "Cannot generate" in text[:200]:
        raise RuntimeError(f"{label} feed is not active yet ({text[:80]})")
    return text


def read_dicker(text):
    items = []
    for r in csv.DictReader(io.StringIO(text)):
        if r.get("Status", "A") not in ("A", "T"):
            continue
        path = f"{r.get('PrimaryCategory','')} > {r.get('SecondaryCategory','')}"
        items.append({
            "mpn": r.get("VendorStockCode") or r.get("StockCode"),
            "code": r.get("StockCode"),
            "name": r.get("StockDescription", ""),
            "brand": r.get("Vendor", ""),
            "path": path,
            "costEx": num(r.get("DealerEx")),
            "rrpInc": num(r.get("RRPEx")) * (1 + CFG["pricing"]["gst"]),
            "stock": qty(r.get("StockAvailable")),
            "perth": 0,
            "image": "",
            "desc": "",
            "warranty": "",
            "src": 2,
        })
    return items


LEADER_FIELDS = {
    # our key: list of normalised header fragments, first match wins
    "catcode": ["categorycode"], "cat": ["categoryname", "category"], "sub": ["subcategory"],
    "image": ["image"], "code": ["stockcode"], "barcode": ["barcode"], "mpn": ["manufacturersku", "mfgsku", "mpn", "manufacturerpart"],
    "name": ["productname", "shortdescription", "productdescription", "description"],
    "long": ["longdescription", "secondaryproductname", "secondarydescription"],
    "warranty": ["warranty"], "brand": ["manufacturer", "brand", "vendor"],
    "dbp": ["dealerbuyprice", "dbp"], "rrp": ["standardrrp", "rrp"],
    "total": ["availabilitytotal", "totalavailability", "availtotal", "total"], "perth": ["perth", "availabilitywa"],
}
# Column order from Leader's data feed page, used if the file has no header row.
LEADER_POSITIONAL = ["catcode", "cat", "sub", "image", "code", "barcode", "weight", "mpn", "name", "long", "warranty",
                     "brand", "dbp", "dbp20", "yourrrp", "rrp", "total", "adl", "bne", "syd", "mel", "perth", "updated"]


def read_leader(text):
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        return []
    header = [re.sub(r"[^a-z0-9]", "", h.lower()) for h in rows[0]]
    looks_like_header = any("stock" in h for h in header) and not any(re.fullmatch(r"\d+(\.\d+)?", h) for h in header[:3])
    idx = {}
    if looks_like_header:
        for key, frags in LEADER_FIELDS.items():
            for frag in frags:
                hit = [i for i, h in enumerate(header) if frag in h and not (key == "brand" and "sku" in h)
                       and not (key == "dbp" and "20" in h) and not (key == "rrp" and "your" in h)
                       and not (key == "name" and "long" in h) and not (key == "name" and "secondary" in h)
                       and not (key == "cat" and ("code" in h or "sub" in h))]
                if hit:
                    idx[key] = hit[0]
                    break
        # Leader's current feed uses short stock columns: AT = total available, AW = Western Australia (Perth).
        for key, exact in (("total", "at"), ("perth", "aw")):
            if exact in header:
                idx[key] = header.index(exact)
        body = rows[1:]
    else:
        idx = {k: i for i, k in enumerate(LEADER_POSITIONAL)}
        body = rows
    print("Leader columns matched:", {k: (rows[0][v] if looks_like_header else v) for k, v in idx.items()}, file=sys.stderr)

    def g(r, k):
        i = idx.get(k)
        return r[i] if i is not None and i < len(r) else ""

    items = []
    for r in body:
        if len(r) < 5:
            continue
        items.append({
            "mpn": g(r, "mpn") or g(r, "code"),
            "code": g(r, "code"),
            "name": g(r, "name"),
            "brand": g(r, "brand"),
            "path": f"{g(r,'cat')} > {g(r,'sub')}".strip(" >") if g(r, "sub") else g(r, "cat"),
            "costEx": num(g(r, "dbp")),
            "rrpInc": num(g(r, "rrp")),
            "stock": qty(g(r, "total")),
            "perth": qty(g(r, "perth")),
            "image": g(r, "image").strip(),
            "gtin": re.sub(r"\D", "", g(r, "barcode")),
            "desc": g(r, "long"),
            "warranty": g(r, "warranty"),
            "src": 1,
        })
    return items


# ---------------------------------------------------------------- Ingram Micro feed (SFTP, STDPRICE_FULL)
INGRAM_FIELDS = {  # our key: normalised header fragments, first match wins (the file layout isn't published, so match loosely)
    "mpn": ["vendorpartnumber", "vendorpartno", "vendorpart", "manufacturerpart", "mfrpart", "mfgpart", "mpn", "vpn"],
    "code": ["ingrampartnumber", "ingrampartno", "ingrampart", "ingramsku", "sku", "partnumber", "itemnumber"],
    "name": ["partdescription", "productdescription", "shortdescription", "description", "partname", "productname"],
    "long": ["longdescription", "extendeddescription", "marketingdescription"],
    "brand": ["vendorname", "manufacturer", "brand", "vendor"],
    "cost": ["customerprice", "yourprice", "customercost", "dealerprice", "netprice", "costprice", "contractprice", "price"],
    "rrp": ["retailprice", "rrp", "msrp", "srp", "listprice"],
    "stock": ["qtyavailable", "availablequantity", "quantityavailable", "availqty", "totalavailable", "stockqty", "availability", "qtyavail", "onhand"],
    "perth": ["perth", "westernaustralia", "waqty"],
    "ean": ["eanupc", "upcean", "ean", "upc", "gtin", "barcode"],
    "cat": ["category", "producttype", "productgroup", "class"],
    "sub": ["subcategory", "subtype", "subgroup", "productclass"],
    "warranty": ["warranty"],
    "status": ["status", "partstatus", "active"],
}


def sniff_delimiter(line):
    counts = {d: line.count(d) for d in ("\t", "|", ";", ",")}
    return max(counts, key=counts.get)


def read_ingram(text):
    """Parse Ingram's STDPRICE_FULL text file into the same item dicts as the other feeds."""
    lines = text.splitlines()
    if not lines:
        return []
    delim = sniff_delimiter(lines[0])
    rows = list(csv.reader(io.StringIO(text), delimiter=delim, quotechar='"'))
    header = [re.sub(r"[^a-z0-9]", "", h.lower()) for h in rows[0]]
    idx = {}
    for key, frags in INGRAM_FIELDS.items():
        for frag in frags:
            hit = [i for i, h in enumerate(header) if frag in h
                   and not (key in ("cost",) and any(w in h for w in ("retail", "rrp", "msrp", "list", "msrp")))
                   and not (key == "brand" and ("part" in h or "sku" in h))
                   and not (key == "code" and "vendor" in h)
                   and not (key == "cat" and "sub" in h)
                   and not (key == "name" and "long" in h)
                   and not (key == "stock" and ("reserved" in h or "backorder" in h or "onorder" in h))
                   and i not in idx.values()]
            if hit:
                idx[key] = hit[0]
                break
    print(f"Ingram: delimiter {delim!r}, {len(rows) - 1} rows, columns matched:",
          {k: rows[0][v] for k, v in idx.items()}, file=sys.stderr)
    print("Ingram: all columns:", rows[0], file=sys.stderr)
    missing = [k for k in ("mpn", "name", "cost", "stock") if k not in idx]
    if missing:
        raise RuntimeError(f"Ingram file is missing columns I could not recognise: {missing}")

    def g(r, k):
        i = idx.get(k)
        return r[i].strip() if i is not None and i < len(r) else ""

    items = []
    for r in rows[1:]:
        if len(r) < 4:
            continue
        status = g(r, "status").upper()
        if status in ("D", "DISCONTINUED", "INACTIVE", "N", "EOL", "OBSOLETE"):
            continue
        cost = num(g(r, "cost"))
        rrp = num(g(r, "rrp"))
        items.append({
            "mpn": g(r, "mpn") or g(r, "code"),
            "code": g(r, "code"),
            "name": g(r, "name"),
            "brand": g(r, "brand"),
            "path": " > ".join(x for x in (g(r, "cat"), g(r, "sub")) if x),
            "costEx": cost,
            "rrpInc": rrp * (1 + CFG["pricing"]["gst"]) if rrp == rrp and rrp > 0 else float("nan"),
            "stock": qty(g(r, "stock")),
            "perth": qty(g(r, "perth")),
            "image": "",
            "gtin": re.sub(r"\D", "", g(r, "ean")),
            "desc": g(r, "long"),
            "warranty": g(r, "warranty"),
            "src": 3,
        })
    return items


def fetch_ingram():
    """Download STDPRICE_FULL.TXT.zip from Ingram's SFTP server. Login details come from the environment only."""
    import zipfile
    user, pw = os.environ.get("INGRAM_SFTP_USER", "").strip(), os.environ.get("INGRAM_SFTP_PASS", "")
    if not user or not pw:
        print("Ingram Micro: no SFTP login set (INGRAM_SFTP_USER / INGRAM_SFTP_PASS); skipping", file=sys.stderr)
        return ""
    host = os.environ.get("INGRAM_SFTP_HOST", "mercury.ingrammicro.com").strip() or "mercury.ingrammicro.com"
    path = os.environ.get("INGRAM_SFTP_PATH", "/ddc/download/STDPRICE_FULL.TXT.zip").strip() or "/ddc/download/STDPRICE_FULL.TXT.zip"
    try:
        import paramiko
        t = paramiko.Transport((host, 22))
        t.banner_timeout = 60
        t.connect(username=user, password=pw)
        fp = ":".join(f"{b:02x}" for b in __import__("hashlib").sha256(t.get_remote_server_key().asbytes()).digest())
        pin = os.environ.get("INGRAM_SFTP_FINGERPRINT", "").strip().lower().replace("sha256:", "")
        print(f"Ingram: server key SHA256 {fp}", file=sys.stderr)
        if pin and pin != fp:
            t.close()
            raise RuntimeError("server key does not match INGRAM_SFTP_FINGERPRINT")
        sftp = paramiko.SFTPClient.from_transport(t)
        with sftp.open(path, "rb") as fh:
            data = fh.read()
        sftp.close(); t.close()
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            names = [n for n in z.namelist() if not n.endswith("/")]
            raw = z.read(names[0])
        for enc in ("utf-8-sig", "cp1252"):
            try:
                return raw.decode(enc)
            except UnicodeDecodeError:
                continue
        return raw.decode("latin-1")
    except Exception as e:  # keep building with the other suppliers
        print(f"Ingram Micro: could not download feed: {type(e).__name__}: {e}", file=sys.stderr)
        return ""


# ---------------------------------------------------------------- pricing
def sell_price(item, cat):
    p = CFG["pricing"]
    freight = p["freightExGst"].get(cat, 10)
    step = p.get("roundTo", 1) or 1
    price = math.ceil((item["costEx"] + freight) * p["markup"] * (1 + p["gst"]) / step - 1e-9) * step
    if p.get("capAtRRP") and item["rrpInc"] == item["rrpInc"] and item["rrpInc"] > 0:
        floor_price = math.ceil((item["costEx"] + freight) * (1 + p["gst"]) * 1.05)  # never below cost + 5%
        if price > item["rrpInc"] >= floor_price:
            price = max(floor_price, math.floor(item["rrpInc"] / step) * step)
    return price


def lead_time(item):
    lt = CFG["leadTimes"]
    base = lt["perth"] if item["perth"] > 0 else lt["interstate"]
    return [base[0] + lt["extraDays"], base[1] + lt["extraDays"]]



# ---------------------------------------------------------------- product photos and names (Open Icecat)
ICECAT_USER = os.environ.get("ICECAT_USER") or "openIcecat-live"  # public Open Icecat login, no account needed
ICECAT_CACHE = os.environ.get("ICECAT_CACHE", os.path.join(ROOT, ".cache", "icecat.json"))
ICECAT_MAX = int(os.environ.get("ICECAT_MAX", "5000"))  # new lookups per nightly run
BRAND_ALIASES = {"DLINK": "D-Link", "WD": "Western Digital", "STARTECH": "StarTech.com", "TPLINK": "TP-Link"}


def short_title(t):
    t = re.sub(r"\s+", " ", t or "").strip()
    if len(t) > 110 and " - " in t:
        t = t.split(" - ")[0]
    return t[:140]


def icecat_lookup(brand, mpn, gtin=""):
    mpn = re.sub(r"^\d*(PROMO|BONUS)-", "", mpn or "", flags=re.I)
    if gtin:  # barcode lookups (from Leader's feed) find many products the part number doesn't
        q = urllib.parse.urlencode({"UserName": ICECAT_USER, "Language": "en", "GTIN": gtin})
    else:
        q = urllib.parse.urlencode({"UserName": ICECAT_USER, "Language": "en", "Brand": brand, "ProductCode": mpn})
    req = urllib.request.Request("https://live.icecat.biz/api?" + q, headers={"User-Agent": "TTS-shop-builder/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            j = json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        return {"ok": 0, "why": e.code}
    data = j.get("data") or {}
    gi, img = data.get("GeneralInfo") or {}, data.get("Image") or {}
    summ = (gi.get("SummaryDescription") or {})
    pic = img.get("Pic500x500") or img.get("HighPic") or img.get("LowPic") or ""
    gal = []
    for g in data.get("Gallery") or []:
        u = g.get("Pic500x500") or g.get("Pic") or g.get("LowPic") or ""
        if u and u != pic and u not in gal:
            gal.append(u)
    return {"ok": 1, "t": short_title(gi.get("Title") or ""), "img": pic, "gal": gal[:7],
            "sum": summ.get("LongSummaryDescription") or summ.get("ShortSummaryDescription") or ""}


def icecat_variants(brand, mpn):
    """Other part-number spellings worth trying when the exact code isn't in Icecat."""
    m = re.sub(r"^\d*(PROMO|BONUS)-", "", mpn or "", flags=re.I)
    out = []  # (code, name_is_reliable)
    base = m.split("-")[0]
    if "-" in m and len(base) >= 6:
        out.append((base, False))             # bundle codes like ABC123-HEADSET
    b = norm_mpn(brand)
    if b == "HP" and "#" not in m:
        out.append((base + "#ABG", True))     # HP's Australian locale suffix
    if b == "LENOVO" and re.fullmatch(r"[0-9A-Z]{8}AU", base):
        out += [(base[:-2] + "US", False), (base[:-2] + "UK", False)]  # same model, other region (photo only)
    return out


def lookup_with_variants(brand, mpn, gtin=""):
    c = icecat_lookup(brand, mpn)
    if c.get("ok"):
        return c
    if gtin and len(gtin) in (8, 12, 13, 14):
        g = icecat_lookup(brand, mpn, gtin)
        if g.get("ok"):
            return g
    for code, reliable in icecat_variants(brand, mpn):
        v = icecat_lookup(brand, code)
        if v.get("ok"):
            if not reliable:
                v["base"] = 1  # photo is right, but keep the distributor's own name
            return v
    return c


def enrich_from_icecat(products):
    """Add photos, clearer names and descriptions from Open Icecat. Results are cached between runs."""
    if os.environ.get("ICECAT_OFF"):
        return
    from concurrent.futures import ThreadPoolExecutor
    try:
        cache = json.load(open(ICECAT_CACHE))
    except Exception:
        cache = {}
    today = datetime.date.today().toordinal()
    todo = []
    for pr in products:
        c = cache.get(pr["id"])
        fresh = c and (c.get("ok") or c.get("v") == 2) and today - c.get("d", 0) < (60 if c.get("ok") else 21)
        if fresh and c.get("ok") and "gal" not in c:
            fresh = False  # found before extra photos were collected: fetch again for the gallery
        if fresh and not c.get("ok") and pr.get("_gtin") and not c.get("g"):
            fresh = False  # we now have a barcode for it: try again
        if not fresh and pr.get("_gtin"):
            pr["_tried_gtin"] = 1
        if not fresh:
            todo.append(pr)
    todo = todo[:ICECAT_MAX]

    def work(pr):
        brand = BRAND_ALIASES.get(norm_mpn(pr["_brand"]), pr["_brand"] or pr["b"])
        try:
            return pr["id"], lookup_with_variants(brand, pr["_mpn"], pr.get("_gtin", ""))
        except Exception as e:
            return pr["id"], {"ok": 0, "err": str(e)[:80]}

    by_id = {pr["id"]: pr for pr in todo}
    errors = 0
    with ThreadPoolExecutor(max_workers=6) as ex:
        for key, c in ex.map(work, todo):
            if c.get("err"):
                errors += 1
                continue  # network trouble: try again next run
            c["d"] = today
            c["v"] = 2
            if by_id.get(key, {}).get("_gtin"):
                c["g"] = 1
            cache[key] = c
    hits = 0
    for pr in products:
        c = cache.get(pr["id"])
        if c and c.get("ok"):
            pr["_ice"] = c
            hits += 1
    os.makedirs(os.path.dirname(ICECAT_CACHE), exist_ok=True)
    with open(ICECAT_CACHE, "w") as f:
        json.dump(cache, f, separators=(",", ":"))
    print(f"Icecat: {len(todo)} new lookups ({errors} failed), {hits}/{len(products)} products matched", file=sys.stderr)


# ---------------------------------------------------------------- pages for Google
def slug(pid):
    return re.sub(r"[^a-z0-9]+", "-", pid.lower()).strip("-")


def write_seo_pages(products, out_dir, now):
    base = CFG["site"]["url"].rstrip("/")
    tpl = open(os.path.join(out_dir, "index.html"), encoding="utf-8").read()
    cats = {c[0]: c[1] for c in CATEGORIES}
    os.makedirs(os.path.join(out_dir, "p"), exist_ok=True)
    e = html.escape
    urls = [(base + "/", "daily"), (base + "/picker.html", "weekly")]
    for pr in products:
        if pr.get("hid"):
            continue  # upgrade bundles are shown as options on the standard product
        url = f"{base}/p/{pr['s']}.html"
        urls.append((url, "daily"))
        title = f"{pr['n']} | {'From ' if pr.get('rq') else ''}{money(pr['p'])} | Tony's Tech Support Perth"
        desc = (("Refurbished " if pr.get("rf") else "") + f"{pr['n']} for {money(pr['p'])}, checked, set up and delivered in Perth by Tony's Tech Support. "
                + ", ".join(pr["sp"]))[:300]
        ld = {
            "@context": "https://schema.org", "@type": "Product", "name": pr["n"], "sku": pr["id"], "mpn": pr["id"],
            "category": cats.get(pr["c"], ""), "description": (pr["d"] or desc)[:500],
            "offers": {"@type": "Offer", "url": url, "priceCurrency": "AUD", "price": f"{pr['p']:.2f}",
                       "availability": "https://schema.org/" + ("LimitedAvailability" if pr.get("rq") else "InStock"), "itemCondition": "https://schema.org/" + ("RefurbishedCondition" if pr.get("rf") else "NewCondition"),
                       "seller": {"@type": "LocalBusiness", "name": "Tony's Tech Support", "telephone": CFG["site"]["phone"],
                                  "address": {"@type": "PostalAddress", "addressLocality": "Hazelmere",
                                              "addressRegion": "WA", "postalCode": "6055", "addressCountry": "AU"}}},
        }
        if pr["b"]:
            ld["brand"] = {"@type": "Brand", "name": pr["b"]}
        if pr["img"]:
            ld["image"] = pr["img"]
        head = (f"<title>{e(title)}</title>\n<meta name=\"description\" content=\"{e(desc)}\">\n"
                f"<link rel=\"canonical\" href=\"{e(url)}\">\n<meta property=\"og:title\" content=\"{e(pr['n'])}\">\n"
                f"<meta property=\"og:url\" content=\"{e(url)}\">\n<meta property=\"og:type\" content=\"product\">\n"
                + (f"<meta property=\"og:image\" content=\"{e(pr['img'])}\">\n" if pr["img"] else "")
                + "<script type=\"application/ld+json\">" + json.dumps(ld).replace("</", "<\\/") + "</script>\n"
                + f"<script>window.TTS_PRODUCT={json.dumps(pr['id'])};</script>")
        body = (f"<div class=\"crumbs\"><a href=\"/\">Shop</a> › <a href=\"/#/c/{pr['c']}\">{e(cats.get(pr['c'], ''))}</a></div>"
                f"<h1>{e(pr['n'])}</h1><p class=\"price\">{money(pr['p'])}</p>"
                + ("<ul>" + "".join(f"<li>{e(x)}</li>" for x in pr["sp"]) + "</ul>" if pr["sp"] else "")
                + (f"<p>{e(pr['d'])}</p>" if pr["d"] else "")
                + "<p>Checked, set up and delivered in Perth by Tony's Tech Support. Call or text Tony on "
                + e(CFG["site"]["phone"]) + ".</p>")
        page = re.sub(r"<title>.*?</title>\s*<meta name=\"description\"[^>]*>", lambda m: head, tpl, count=1, flags=re.S)
        page = page.replace("<p style=\"padding:40px 0\">Loading the shop…</p>", body)
        with open(os.path.join(out_dir, "p", pr["s"] + ".html"), "w", encoding="utf-8") as f:
            f.write(page)
    picker = tpl.replace("<title>Tony's Tech Support Shop | Laptops, Computers & Tech, Set Up for You</title>",
                         "<title>Help me choose a computer | Tony's Tech Support Perth</title>\n<link rel=\"canonical\" href=\"" + base + "/picker.html\">\n<script>window.TTS_VIEW=\"picker\";</script>")
    with open(os.path.join(out_dir, "picker.html"), "w", encoding="utf-8") as f:
        f.write(picker)
    day = now.strftime("%Y-%m-%d")
    with open(os.path.join(out_dir, "sitemap.xml"), "w") as f:
        f.write('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n')
        for u, freq in urls:
            f.write(f"<url><loc>{html.escape(u)}</loc><lastmod>{day}</lastmod><changefreq>{freq}</changefreq></url>\n")
        f.write("</urlset>\n")
    with open(os.path.join(out_dir, "robots.txt"), "w") as f:
        f.write(f"User-agent: *\nAllow: /\nDisallow: /missing-photos.csv\nSitemap: {base}/sitemap.xml\n")
    with open(os.path.join(out_dir, "404.html"), "w", encoding="utf-8") as f:
        f.write(tpl.replace("<script src=\"/app.js\">", "<script>window.TTS_VIEW=\"gone\";</script><script src=\"/app.js\">").replace("<p style=\"padding:40px 0\">Loading the shop…</p>",
                            "<div class=\"empty\" style=\"margin-top:30px\"><h2>That product has sold out</h2><p>Stock changes every day. <a href=\"/\">See what's available</a>.</p></div>"))


def money(n):
    return "$" + (f"{n:,.0f}" if n == int(n) else f"{n:,.2f}")


# ---------------------------------------------------------------- refurbished machines Tony sources himself
def refurb_grade(name):
    m = re.search(r"\bgrade ([abc])\b", name, re.I)
    if m:
        return m.group(1).upper()
    return "Ex-demo" if re.search(r"demo", name, re.I) else ""


def special_fields(r, now):
    """Limited-time prices: before "specialUntil" the item shows the special price and end time;
    afterwards it becomes "Price and stock on request" (the shop also checks this live in the browser)."""
    until = r.get("specialUntil")
    if not until:
        return {}
    try:
        end = datetime.datetime.fromisoformat(until)
    except ValueError:
        print(f"refurbished.json: bad specialUntil {until!r} for {r.get('part')}", file=sys.stderr)
        return {}
    if end <= now:
        return {"rq": 1, "exp": 1}
    return {"su": int(end.timestamp() * 1000), "sl": r.get("specialLabel", "Special price")}


def curated_item(r, now, id_prefix="R"):
    """One hand-listed item (refurbished.json or an email deal) in the shop's product format."""
    p = CFG["pricing"]
    step = p.get("roundTo", 1) or 1
    part = norm_mpn(r.get("part") or r["name"])[:24]
    cat = r.get("category", "laptops")
    if cat not in {c[0] for c in CATEGORIES}:
        cat = "accessories"
    price = math.ceil(float(r["price"]) / step - 1e-9) * step
    buy = price / p["markup"]  # assumed: priced at the normal markup (the repo is public, so no buy prices here)
    new = r.get("condition") == "new"
    lt = r.get("leadDays") or ([3, 7] if new else [2, 5])
    brand = r.get("brand") or guess_brand(r["name"])
    return {
        "id": id_prefix + part, "_raw": r["name"], "_brand": brand, "_mpn": "", "_path": "",
        "_noicecat": True,
        "b": brand, "c": cat, "p": price, "img": r.get("image", ""),
        "d": r.get("description", ""), "w": (str(r["warrantyMonths"]) + " months") if r.get("warrantyMonths") else "",
        "lt": lt, "low": 0 if new else 1, "pe": 1 if r.get("inPerth", not new) else 0,
        "os": "", "k": r.get("src") or "T", "_floor": buy,
        **({} if new else {"rf": 1, "gr": r.get("grade", "")}),
        **({"rq": 1} if r.get("onRequest") else {}),
        **special_fields(r, now),
        **({"pmax": math.ceil(float(r["priceTo"]) / step - 1e-9) * step} if r.get("priceTo") else {}),
    }


def guess_brand(name):
    n = name.lower()
    if re.search(r"\b(mac|macbook|imac|ipad|iphone|airpods|apple)\b", n):
        return "Apple"
    first = re.split(r"[\s,(]+", name.strip())[0]
    return first if first[:1].isupper() and len(first) > 1 else ""


def curated_refurbs():
    """Machines listed by hand in refurbished.json (e.g. quality refurbs Tony buys in)."""
    path = os.path.join(ROOT, "refurbished.json")
    if not os.path.exists(path):
        return []
    try:
        items = json.load(open(path, encoding="utf-8")).get("items", [])
    except Exception as e:
        print(f"refurbished.json could not be read: {e}", file=sys.stderr)
        return []
    now = datetime.datetime.now(datetime.timezone.utc)
    out = [curated_item(r, now) for r in items if r.get("name") and r.get("price") and not r.get("sold")]
    print(f"Added {len(out)} refurbished machines from refurbished.json", file=sys.stderr)
    return out


DEALS_CACHE = os.path.join(ROOT, ".cache", "deals.json")


def email_deals(text, existing):
    """Specials read from Tony's marketing emails by the Google Apps Script (email-deals/Code.gs).
    The feed only holds client prices. If it can't be downloaded, the last good copy is used."""
    data = None
    if text:
        try:
            data = json.loads(text)
            os.makedirs(os.path.dirname(DEALS_CACHE), exist_ok=True)
            open(DEALS_CACHE, "w", encoding="utf-8").write(text)
        except Exception as e:
            print(f"Email deals: feed was not valid JSON ({e}); using the last good copy", file=sys.stderr)
    if data is None and os.path.exists(DEALS_CACHE):
        try:
            data = json.load(open(DEALS_CACHE, encoding="utf-8"))
        except Exception:
            data = None
    if not data:
        return []
    key = lambda n: re.sub(r"[^a-z0-9]", "", (n or "").lower())
    have = {key(p["_raw"]) for p in existing}
    step = CFG["pricing"].get("roundTo", 1) or 1
    words = lambda n: set(re.findall(r"[a-z0-9]+", re.sub(r"(\d+)[- ]?(inch|\")", r"\1in", (n or "").lower()))) - {"apple", "the", "with", "and", "ram", "ssd", "battery", "warranty"}
    same_price = {}
    for p in existing:
        if p.get("su") or p.get("exp"):
            same_price.setdefault((p["k"], p["p"]), []).append(words(p["_raw"]))

    def listed_by_hand(r):
        """The same special already in refurbished.json under a slightly different name (same supplier and price)."""
        price = math.ceil(float(r["price"]) / step - 1e-9) * step
        w = words(r["name"])
        return any(len(w & o) / max(1, min(len(w), len(o))) >= 0.6 for o in same_price.get((r.get("src") or "T", price), []))
    now = datetime.datetime.now(datetime.timezone.utc)
    out, seen = [], set()
    for r in data.get("items", []):
        if not r.get("name") or not r.get("price") or key(r["name"]) in have or r.get("part") in seen or listed_by_hand(r):
            continue  # already listed by hand (e.g. the same refurb in refurbished.json)
        seen.add(r.get("part"))
        try:
            out.append(curated_item(r, now, id_prefix="E"))
        except Exception as e:
            print(f"Email deals: skipped {r.get('name')!r}: {e}", file=sys.stderr)
    print(f"Added {len(out)} deals from marketing emails", file=sys.stderr)
    return out


# Supplier promotions list the same computer again with a freebie or add-on ("... plus Bonus HP mouse",
# "Bundle ... for $100", "Save $25EX When You Purchase ..."). Show each computer once.
PROMO_SPLIT = re.compile(r"\s(?:plus|\+)\s|\bbonus\b|^\s*bundle\b|\bsave \$\d+ ?ex when you purchase\b|\bfor \$\d|\bin-house upgrade\b|\$\d+ \w+ bundle", re.I)


def promo_base(name, brand=""):
    """The product name with the promotion part removed, normalised for matching."""
    n = re.sub(r"(?i)^\s*bundle\s+|save \$\d+ ?ex when you purchase\s*", "", name)
    m = re.search(r"(?i)\s(?:plus|\+)\s|\s-?\s*bonus\b|\s&\s.*upgrade|\sfor \$\d|\$\d+ \w+ bundle", n)
    if m:
        n = n[:m.start()]
    n = norm_mpn(n)
    b = norm_mpn(brand)
    if b and n.startswith(b + b):
        n = n[len(b):]
    return n


def drop_promo_duplicates(products):
    """Hide promotional bundle listings when the plain product is listed too, and keep only the
    cheapest of several promotions for the same product. Supplier "upgrade" bundles (e.g. RAM
    upgraded to 32GB) become an option on the standard product's page instead of a separate listing."""
    plain = [p for p in products if not p.get("_promo")]
    plain_names = {norm_mpn(p["n"]) for p in plain}
    plain_by_name = {}
    for q in plain:
        plain_by_name.setdefault(norm_mpn(q["n"]), []).append(q)
    plain_ids = sorted({p["id"] for p in plain if len(p["id"]) >= 6}, key=len, reverse=True)
    keep, best, dropped, upgrades = [], {}, 0, 0
    for p in products:
        base = p.pop("_promo", None)
        upg = p.pop("_upg", None)
        if not base:
            keep.append(p)
            continue
        matches = [q for n, qs in plain_by_name.items() if n == base or (len(base) >= 10 and n.startswith(base)) for q in qs]
        matches += [q for q in plain if q["id"] != p["id"] and len(q["id"]) >= 6 and p["id"].startswith(q["id"]) and q not in matches]
        matches = [q for q in matches if q["c"] == p["c"]]
        if upg and matches:
            # keep the bundle as a hidden, orderable option on each matching standard product
            kind = "memory" if re.search(r"(?i)\bram\b|memory", p.get("_rawname", "") + " " + p["n"]) else "storage" if "TB" in upg else "memory"
            used = False
            for q in matches:
                diff = p["p"] - q["p"]
                if diff > 0:
                    q.setdefault("up", []).append({"id": p["id"], "t": "Upgrade " + kind + " to " + upg, "d": diff})
                    used = True
            if used:
                p["hid"] = 1
                p["n"] = matches[0]["n"] + " + " + kind + " upgrade to " + upg
                if not p["img"] and matches[0]["img"]:
                    p["img"] = matches[0]["img"]
                upgrades += 1
                keep.append(p)
                continue
        if matches or base in plain_names or any(p["id"] != i and p["id"].startswith(i) for i in plain_ids):
            dropped += 1
            continue
        key = (p["c"], base)
        if key in best:
            dropped += 1
            if p["p"] < best[key]["p"]:
                keep[keep.index(best[key])] = p
                best[key] = p
            continue
        best[key] = p
        keep.append(p)
    for p in keep:
        p.pop("_rawname", None)
    print(f"Promotional duplicates hidden: {dropped}; upgrade bundles turned into product options: {upgrades}", file=sys.stderr)
    return keep


def model_family(pr):
    """Brand + model name without the processor/memory/storage/OS details, e.g. 'HP ELITEBOOK 8 G1I 14'.
    Different configurations of the same model look the same, so they can share a photo."""
    n = (pr["b"] + " " + pr["n"]).upper()
    n = re.sub(r"SAVE \$\d+EX WHEN YOU PURCHASE", "", n)
    n = re.split(r",|\(|\bI[3579]-|\bU[579]-|\bR[3579]-|\bULTRA\b|\bCORE\b|\bRYZEN\b|\b\d+ ?GB\b|\b\d+ ?TB\b|\bW1[01]|\bWIN|"
                 r"\b\d{3,4}[A-Z]?\d*[HUPV]\b|\bN\d{3}\b|\bC[57]-\d", n)[0]
    words = re.sub(r"[^A-Z0-9 ]", " ", n).split()
    return pr["c"] + "|" + " ".join(words[:7]) if len(words) >= 3 else ""


def borrow_sibling_photos(products):
    """A product with no photo borrows one from another configuration of the same model (refurbished
    stock too, shown as a stock photo; a photo you add of one refurbished unit covers the others of that model). Exact model match first; then a looser match on the first five
    words, used only when every photo found for that looser name is the same picture."""
    def loose(k):
        c, _, rest = k.partition("|")
        w = rest.split()
        return c + "|" + " ".join(w[:5]) if len(w) >= 3 else ""
    donors, loose_donors = {}, {}
    for pr in products:
        k = model_family(pr) if pr["img"] and not pr.get("ims") else ""
        if k:
            donors.setdefault(k, pr["img"])
            lk = loose(k)
            if lk:
                loose_donors.setdefault(lk, set()).add(pr["img"])
    n = n_loose = 0
    for pr in products:
        if pr["img"]:
            continue
        k = model_family(pr)
        if not k:
            continue
        if k in donors:
            pr["img"], pr["ims"] = donors[k], 1
            n += 1
            continue
        lk = loose(k)
        imgs = loose_donors.get(lk)
        if lk and imgs and len(imgs) == 1:
            pr["img"], pr["ims"] = next(iter(imgs)), 1
            n_loose += 1
    print(f"Photos borrowed from the same model in another configuration: {n} exact, {n_loose} looser match", file=sys.stderr)


def write_missing_photos(products, out_dir):
    """A list of products still without a photo, most important first, for Tony to fill in (photos/ folder)."""
    order = {"laptops": 0, "desktops": 1, "handhelds": 2, "tablets": 3, "monitors": 4, "printers": 5, "backup": 6, "networking": 7, "accessories": 8}
    miss = sorted((p for p in products if not p["img"] and not p.get("hid")), key=lambda p: (order.get(p["c"], 9), -p["p"]))
    with open(os.path.join(out_dir, "missing-photos.csv"), "w", encoding="utf-8") as f:
        f.write("part_number,photo_file_name,brand,category,price,name\n")
        for p in miss:
            f.write(",".join([p["id"], "photos/" + p["id"] + ".jpg", p["b"], p["c"], str(p["p"]), '"' + p["n"].replace('"', "'") + '"']) + "\n")
    print(f"Products without a photo: {len(miss)} (list: /missing-photos.csv)", file=sys.stderr)


def apply_discount_limits(products):
    """Multi-buy discount: work out the most each product may be discounted while keeping
    the minimum markup (pricing.multiBuy.floorMarkup) on that product. Only a coarse step
    is published (never the buy price)."""
    mb = CFG["pricing"].get("multiBuy") or {}
    tiers = sorted(t["pct"] for t in mb.get("tiers", []))
    if not tiers:
        for pr in products:
            pr.pop("_floor", None)
        return
    floor_markup = mb.get("floorMarkup", 1.15)
    top = tiers[-1]
    for pr in products:
        floor = pr.pop("_floor", 0) * floor_markup
        allowed = 1 - floor / pr["p"] if pr["p"] else 0
        if allowed * 100 + 1e-6 >= top:
            continue  # full discount fine
        ok = [t for t in tiers if t <= allowed * 100 + 1e-9]
        pr["md"] = ok[-1] if ok else 0


# ---------------------------------------------------------------- what's new and deals
DEAL_CFG = {"newDays": 14, "dropDays": 14, "dropMinPct": 5, "dropMinDollars": 10, "rrpMinPct": 15, "rrpMinDollars": 50, "rrpMax": 60, "rrpMaxRatio": 1.5, "suspectPct": 30, "bulkNew": 300, "showDrops": False}
DEAL_CFG.update(CFG.get("deals", {}) or {})
HISTORY_FILE = os.environ.get("HISTORY_FILE", os.path.join(ROOT, ".cache", "history.json"))


def track_history(products, now):
    """Mark products that are new (first seen in the last few days) or have had a price drop.
    History is kept between nightly runs in .cache/history.json. With no history yet (first run, or
    the cache was cleared) everything is recorded as already seen, so nothing is wrongly shown as new."""
    today = now.date().isoformat()
    now_ms = int(now.timestamp() * 1000)
    day_ms = 86400000
    try:
        hist = json.load(open(HISTORY_FILE))
    except Exception:
        hist = None
    first_run = hist is None
    items = {} if first_run else hist.get("items", {})
    fresh = [p for p in products if p["id"] not in items]
    bulk = (not first_run) and len(fresh) > max(DEAL_CFG["bulkNew"], len(products) * 0.1)
    if first_run or bulk:
        print(f"What's new: {'no history yet' if first_run else f'{len(fresh)} products appeared at once (a new feed?)'}; recording them as already seen", file=sys.stderr)
    n_new = n_drop = 0
    for p in products:
        rec = items.get(p["id"])
        if rec is None:
            rec = {"f": 0 if (first_run or bulk) else now_ms, "p": p["p"]}
            items[p["id"]] = rec
        elif p["p"] < rec["p"]:
            drop = rec["p"] - p["p"]
            if drop >= DEAL_CFG["dropMinDollars"] and drop / rec["p"] * 100 >= DEAL_CFG["dropMinPct"]:
                rec["was"], rec["wd"] = rec["p"], now_ms
            rec["p"] = p["p"]
        elif p["p"] > rec["p"]:
            rec["p"] = p["p"]
            rec.pop("was", None); rec.pop("wd", None)
        rec["s"] = today
        if rec.get("f") and now_ms - rec["f"] < DEAL_CFG["newDays"] * day_ms and not p.get("rq"):
            p["nw"] = rec["f"]; n_new += 1
        if DEAL_CFG.get("showDrops") and rec.get("was") and rec["was"] > p["p"] and now_ms - rec.get("wd", 0) < DEAL_CFG["dropDays"] * day_ms:
            # "Was $X" labels are off by default (deals.showDrops): under Australian Consumer Law a was price
            # must be one the item genuinely sold at for a reasonable time, and supplier feed jumps aren't that.
            p["was"], p["wd"] = rec["was"], rec["wd"]; n_drop += 1
        elif rec.get("was") and now_ms - rec.get("wd", 0) >= DEAL_CFG["dropDays"] * day_ms:
            rec.pop("was", None); rec.pop("wd", None)
    keep = {p["id"] for p in products}  # forget products that have gone for 60+ days
    for k in [k for k in items if k not in keep and (now - datetime.datetime.fromisoformat(items[k].get("s", today)).replace(tzinfo=now.tzinfo)).days > 60]:
        del items[k]
    try:
        os.makedirs(os.path.dirname(HISTORY_FILE), exist_ok=True)
        json.dump({"items": items}, open(HISTORY_FILE, "w"), separators=(",", ":"))
    except OSError as e:
        print(f"Could not save history: {e}", file=sys.stderr)
    print(f"What's new: {n_new} new products, {n_drop} price drops", file=sys.stderr)


NOT_A_DEAL = re.compile(r"(?i)\bCON-[A-Z0-9]+|\bCx (level|support)\b|tuner board|kiosk|\bsupport\b|\bwty\b only")


def mark_rrp_savings(products):
    """Show "RRP $X" on supplier items priced well below the recommended retail price (best few only)."""
    cands = []
    for p in products:
        rrp = p.get("_rrp") or 0
        if p.get("k") in (1, 2, 3) and not p.get("rf") and rrp > p["p"] and not NOT_A_DEAL.search(p.get("_raw", "")):
            # Supplier RRP fields are often placeholders ($109,998) or stale. A believable RRP is no more than
            # about 1.5x our price, so anything beyond that is ignored rather than shown as a "saving".
            if rrp > p["p"] * DEAL_CFG["rrpMaxRatio"]:
                continue
            save = rrp - p["p"]
            if save >= DEAL_CFG["rrpMinDollars"] and save / rrp * 100 >= DEAL_CFG["rrpMinPct"]:
                cands.append((save / rrp, save, p, rrp))
    cands.sort(key=lambda x: (-x[0], -x[1]))
    for _pct, _save, p, rrp in cands[:DEAL_CFG["rrpMax"]]:
        p["rrp"] = int(math.floor(rrp))
    print(f"Deals: {len(cands)} products priced 15%+ below RRP, showing the best {min(len(cands), DEAL_CFG['rrpMax'])}", file=sys.stderr)


HELD_FILE = os.environ.get("HELD_FILE", os.path.join(ROOT, ".cache", "held-deals.json"))
APPROVED_FILE = os.path.join(ROOT, "deals-approved.json")


def hold_suspect_deals(products):
    """Hide deals that look too good to be true (a saving of suspectPct or more) until Tony approves them
    by adding their part number to deals-approved.json. The held list is written to HELD_FILE and the
    workflow emails it (as a GitHub issue). Timed specials Tony set himself are never held."""
    try:
        approved = set(json.load(open(APPROVED_FILE)).get("ids", []))
    except Exception:
        approved = set()
    limit = DEAL_CFG["suspectPct"] / 100
    held = []
    for p in products:
        if p.get("su") or p["id"] in approved:
            continue
        reason = None
        if p.get("rrp") and p["rrp"] > p["p"] and (p["rrp"] - p["p"]) / p["rrp"] >= limit:
            reason = f"{round((p['rrp'] - p['p']) / p['rrp'] * 100)}% below RRP (RRP ${p['rrp']}, our price ${p['p']})"
            p.pop("rrp")
        if p.get("was") and p["was"] > p["p"] and (p["was"] - p["p"]) / p["was"] >= limit:
            reason = (reason + "; " if reason else "") + f"price dropped {round((p['was'] - p['p']) / p['was'] * 100)}% (was ${p['was']}, now ${p['p']})"
            p.pop("was"); p.pop("wd", None)
        if reason:
            held.append({"id": p["id"], "name": p["n"], "price": p["p"], "supplier": {1: "Leader", 2: "Dicker Data", 3: "Ingram Micro"}.get(p.get("k"), str(p.get("k"))), "reason": reason})
    try:
        os.makedirs(os.path.dirname(HELD_FILE), exist_ok=True)
        json.dump(held, open(HELD_FILE, "w"), indent=1)
    except OSError as e:
        print(f"Could not save held deals: {e}", file=sys.stderr)
    print(f"Deals held for review: {len(held)}", file=sys.stderr)


# ---------------------------------------------------------------- main build
# ---------------------------------------------------------------- listing clean-up
HOMOGLYPHS = str.maketrans({"А": "A", "В": "B", "Е": "E", "К": "K", "М": "M", "Н": "H", "О": "O", "Р": "P", "С": "C", "Т": "T", "Х": "X",
                            "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "х": "x"})
PROMO_TITLE = re.compile(r"(?i)\bsave \$\d+ ?ex when you purchase\s*")
BAREBONE_TEXT = re.compile(r"(?i)\bbarebone\b|\bmemory\s+n/a\b|\bstorage\s+n/a\b")
BAREBONE_NOTICE = "Barebone kit: memory (RAM), storage and Windows are not included."
MODEL_CLAIM = re.compile(r"(?i)\bsales model name\s+([A-Z0-9][A-Z0-9\-/]+)")


def public_only(o, drop_hooks):
    """Settings that are safe to publish: no "_note" keys, and no webhook links once the private relay is in use."""
    if isinstance(o, dict):
        return {k: public_only(v, drop_hooks) for k, v in o.items() if not k.startswith("_") and not (drop_hooks and k == "webhookUrl")}
    return o


def tidy_products(products):
    """Fix supplier data problems that would mislead a client. Runs after names are final."""
    fixed = {"titles": 0, "barebone": 0, "mixed": 0, "dropped": 0}
    keep = []
    for p in products:
        # a power cord is not a desktop
        if p["c"] == "desktops" and re.search(r"(?i)\bpower cord\b", p["n"]) and not p.get("rf"):
            fixed["dropped"] += 1
            continue
        # tidy the title: look-alike letters, "(LS)" style prefixes, promo wording, repeated words
        n = p["n"].translate(HOMOGLYPHS)
        n = re.sub(r"^\s*\((?:LS|LS\d*)\)\s*", "", n)
        n = PROMO_TITLE.sub("", n)
        n = re.sub(r"(?i)\b((?:\w+\s+){1,3}\w+)\s+\1\b", r"\1", n)
        n = re.sub(r"\s+", " ", n).strip()
        if n != p["n"]:
            p["n"] = n
            fixed["titles"] += 1
        # a description that switches to a different model part-way through is cut where it switches
        d = p.get("d") or ""
        bare = bool(BAREBONE_TEXT.search(p["n"] + " " + d))  # judged on the full supplier text, before any cut
        m = MODEL_CLAIM.search(d)
        if m and norm_mpn(m.group(1)) != norm_mpn(p["id"]) and norm_mpn(p["id"]) not in norm_mpn(m.group(1)):
            d = d[:m.start()].strip(" -,;")
            p["d"] = d if len(d) >= 20 else ""
            fixed["mixed"] += 1
            print(f"WARN {p['id']}: description named a different model ({m.group(1)}); cut there", file=sys.stderr)
        # barebone kits: no OS, and say so
        if p["c"] == "desktops" and bare:
            p["os"] = ""
            p["bb"] = 1
            if BAREBONE_NOTICE not in p["sp"]:
                p["sp"] = [BAREBONE_NOTICE.split(": ")[0]] + [x for x in p["sp"] if not re.search(r"(?i)windows", x)]
            p["d"] = (BAREBONE_NOTICE + " " + (p.get("d") or "")).strip()
            fixed["barebone"] += 1
        # laptops/desktops whose title and details name different processors
        tn = re.search(r"(?i)\b(N\d{3}|i[3579]-\d{4,5}\w*|Ultra\s?[3579]\s?\d{3}\w*)", p["n"])
        dn = re.findall(r"(?i)\b(N\d{3}|i[3579]-\d{4,5}\w*|Ultra\s?[3579]\s?\d{3}\w*)", d)
        if tn and dn:
            t = re.sub(r"\s", "", tn.group(1)).lower()
            if not any(re.sub(r"\s", "", x).lower() == t for x in dn):
                print(f"WARN {p['id']}: title says {tn.group(1)} but details say {', '.join(dn[:2])}. Check with the supplier", file=sys.stderr)
        keep.append(p)
    print(f"Listing clean-up: {fixed}", file=sys.stderr)
    return keep


def build(leader_text, dicker_text, out_dir, deals_text="", ingram_text=""):
    raw = []
    if leader_text:
        raw += read_leader(leader_text)
    if dicker_text:
        raw += read_dicker(dicker_text)
    if ingram_text:
        try:
            raw += read_ingram(ingram_text)
        except Exception as e:
            print(f"Ingram Micro: could not read the file: {e}", file=sys.stderr)
    print(f"Read {len(raw)} feed rows", file=sys.stderr)

    best = {}
    unmatched = {}
    stats = {"kept": 0, "aboveRRP": 0, "both": 0}
    for it in raw:
        cat = cat_for(it["path"]) or (cat_for_ingram(it) if it.get("src") == 3 else None)
        if it.get("src") == 3:
            stats["ingramRows"] = stats.get("ingramRows", 0) + 1
            if not cat:
                unmatched[it["path"] or "(no category)"] = unmatched.get(it["path"] or "(no category)", 0) + 1
        if HANDHELD_NAME.search(it["name"]) and (cat or re.search(r"notebook|gaming|console|tablet", it["path"], re.I)):
            cat = "handhelds"
        if not cat or it["stock"] <= 0 or not (it["costEx"] > 0):
            continue
        if EXCLUDE_NAME.search(it["name"]):
            continue
        it["rf"] = bool(REFURB_NAME.search(it["name"]))
        if it["rf"] and cat not in REFURB_CATS:
            continue
        key = norm_mpn(it["mpn"])
        if not key:
            continue
        it["cat"] = cat
        it["price"] = sell_price(it, cat)
        if it["price"] > MAX_PRICE_BY_CAT.get(cat, CFG["pricing"]["maxPriceIncGst"]) or it["price"] > CFG["pricing"]["maxPriceIncGst"]:
            continue
        cur = best.get(key)
        if cur is None:
            best[key] = it
            continue
        stats["both"] += 1
        # Prefer Perth stock unless the other supplier is clearly cheaper.
        pref = 1 + CFG["pricing"]["perthPreferencePct"] / 100
        a, b = cur, it
        if (a["perth"] > 0) != (b["perth"] > 0):
            perth, other = (a, b) if a["perth"] > 0 else (b, a)
            winner = perth if perth["costEx"] <= other["costEx"] * pref else other
        else:
            winner = a if a["costEx"] <= b["costEx"] else b
        loser = b if winner is a else a
        # Keep the best content (image/description) from either supplier.
        for f in ("image", "desc", "warranty", "gtin"):
            if not winner.get(f) and loser.get(f):
                winner[f] = loser[f]
        best[key] = winner

    if stats.get("ingramRows"):
        won = sum(1 for it in best.values() if it.get("src") == 3)
        print(f"Ingram: {stats['ingramRows']} rows read, {won} products use Ingram's price/stock. Top categories with no shop match:", sorted(unmatched.items(), key=lambda x: -x[1])[:15], file=sys.stderr)

    products = []
    for key, it in best.items():
        if it["rrpInc"] == it["rrpInc"] and it["rrpInc"] > 0 and it["price"] > it["rrpInc"]:
            stats["aboveRRP"] += 1
        desc = re.sub(r"<[^>]+>", " ", html.unescape(it["desc"] or ""))
        desc = re.sub(r"\s+", " ", desc).strip()[:1500]
        products.append({
            "id": key,
            "_raw": it["name"], "_brand": it["brand"], "_mpn": it["mpn"], "_path": it["path"], "_gtin": it.get("gtin", ""),
            "b": nice_case(it["brand"]) if it["brand"] else "",
            "c": it["cat"],
            "p": it["price"],
            "img": it["image"] if it["image"].startswith("http") else "",
            "d": desc,
            "w": nice_case(it["warranty"]) if it["warranty"] else "",
            "lt": lead_time(it),
            "low": 1 if it["stock"] <= 3 else 0,
            "pe": 1 if it["perth"] > 0 else 0,
            "os": os_for(it["brand"], it["name"], it["cat"]),
            "k": it["src"],
            "_rrp": it["rrpInc"] if it["rrpInc"] == it["rrpInc"] else 0,
            "_floor": (it["costEx"] + CFG["pricing"]["freightExGst"].get(it["cat"], 10)) * (1 + CFG["pricing"]["gst"]),
            **({"rf": 1, "gr": refurb_grade(it["name"])} if it.get("rf") else {}),
        })

    products += curated_refurbs()
    products += email_deals(deals_text, products)

    enrich_from_icecat([p for p in products if not p.get("_noicecat")])
    for p in products:
        p.pop("_noicecat", None)
    overrides = {}
    pdir = os.path.join(ROOT, "photos")
    if os.path.isdir(pdir):
        for fn in os.listdir(pdir):
            stem, ext = os.path.splitext(fn)
            if ext.lower() in (".jpg", ".jpeg", ".png", ".webp"):
                overrides[norm_mpn(stem)] = fn

    for pr in products:
        raw, ice = pr.pop("_raw"), pr.pop("_ice", None)
        brand_raw = pr.pop("_brand"); pr.pop("_mpn"); path = pr.pop("_path")
        if ice and ice.get("t") and not ice.get("base"):
            name = ice["t"]
        else:
            name = nice_case(raw)
            brand = pr["b"]
            if brand and norm_mpn(brand) not in norm_mpn(" ".join(name.split()[:3])):
                name = f"{brand} {name}"
        if pr.get("rf"):  # the "Refurbished" badge and grade are shown separately
            name = re.sub(r"\s*\b(refurbished|refurb|renewed|pre-?owned|ex-?demo|demo unit|demo|grade [abc])\b\s*", " ", name, flags=re.I)
            name = re.sub(r"^(\w+) \1\b", r"\1", re.sub(r"\s+", " ", name).strip(), flags=re.I)
        pr["n"] = name
        promo = pr["k"] in (1, 2, 3) and (PROMO_SPLIT.search(raw) or PROMO_SPLIT.search(name))  # supplier feeds only
        if promo:
            src = raw if PROMO_SPLIT.search(raw) else name
            pr["_promo"] = promo_base(src, pr["b"])
            pr["_rawname"] = raw
            up = re.search(r"(?i)upgrade(?:d)? to (\d+(?:\.\d)?\s?(?:GB|TB))", src)
            if up:
                pr["_upg"] = up.group(1).upper().replace(" ", "")
        text = name + " " + raw
        pr["sp"] = specs_for(text, pr["c"])
        size = re.search(r"(\d{2}(?:\.\d)?) INCH", path.upper())
        d = derive(text + (f' {size.group(1)}"' if size else ""), pr["c"])
        pr.update(d)
        pr["u"] = use_cases(pr["c"], d)
        secs = sections_for(pr["c"], name + " " + raw, path)
        if secs:
            pr["t"] = secs
            if "hubs" in secs or "adapters" in secs:
                cn = connectors_for(raw + " " + name)
                if cn["ci"]: pr["ci"] = cn["ci"]
                if cn["co"]: pr["co"] = cn["co"]
                if cn["pt"]: pr["pt"] = cn["pt"]
        if ice:
            if not pr["img"] and ice.get("img"):
                pr["img"] = ice["img"]
            gal = [u for u in (ice.get("gal") or []) if u != pr["img"]]
            if pr["img"] and ice.get("img") and ice["img"] != pr["img"]:
                gal = [ice["img"]] + gal
            if gal and pr["img"]:
                pr["gal"] = gal[:7]
            if not pr["d"] and ice.get("sum"):
                pr["d"] = ice["sum"][:1500]
        if pr["id"] in overrides:
            pr["img"] = "/photos/" + overrides[pr["id"]]
        pr["os"] = pr["os"] or os_for(brand_raw, name, pr["c"])
        pr["s"] = slug(pr["id"])
    products = drop_promo_duplicates(products)
    products = tidy_products(products)
    borrow_sibling_photos(products)
    for pr in products:
        pr.pop("_gtin", None); pr.pop("_tried_gtin", None)
    apply_discount_limits(products)
    mark_rrp_savings(products)
    if CFG["pricing"].get("hideWithoutPhoto"):
        before = len(products)
        products = [p for p in products if p["img"]]
        print(f"Hid {before - len(products)} products without a photo", file=sys.stderr)
    products.sort(key=lambda x: (x["c"], x["p"]))
    stats["kept"] = len(products)
    now = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8)))
    track_history(products, now)
    hold_suspect_deals(products)
    for pr in products:
        pr.pop("_rrp", None)

    # ---- write the site
    if os.path.exists(out_dir):
        shutil.rmtree(out_dir)
    shutil.copytree(os.path.join(ROOT, "site_src"), out_dir)
    if os.path.isdir(os.path.join(ROOT, "photos")):
        shutil.copytree(os.path.join(ROOT, "photos"), os.path.join(out_dir, "photos"))
    os.makedirs(os.path.join(out_dir, "data"), exist_ok=True)
    now = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8)))
    public_cfg = {
        "site": CFG["site"], "services": CFG["services"], "payments": CFG["payments"],
        "orders": public_only(CFG["orders"], bool(CFG["orders"].get("relayUrl"))), "callout": CFG["callout"], "deals": {"newDays": DEAL_CFG["newDays"], "dropDays": DEAL_CFG["dropDays"], "showDrops": bool(DEAL_CFG.get("showDrops"))}, "roundTo": CFG["pricing"].get("roundTo", 1),
        "multiBuy": {k: v for k, v in (CFG["pricing"].get("multiBuy") or {}).items() if k in ("tiers", "minItemPrice")},
        "quotes": public_only(CFG.get("quotes", {}), bool(CFG["orders"].get("relayUrl"))),
        "returns": CFG.get("returns", {}),
        "categories": [{"id": c[0], "name": c[1]} for c in CATEGORIES],
        "sections": [{"id": c[0], "name": c[1]} for c in SECTIONS],
        "updated": now.strftime("%A %-d %B %Y, %-I:%M %p").replace("AM", "am").replace("PM", "pm"),
    }
    with open(os.path.join(out_dir, "data", "products.json"), "w") as f:
        json.dump(products, f, separators=(",", ":"))
    with open(os.path.join(out_dir, "data", "config.json"), "w") as f:
        json.dump(public_cfg, f, separators=(",", ":"))
    with open(os.path.join(out_dir, "CNAME"), "w") as f:
        f.write(CFG["site"]["url"].split("//", 1)[1] + "\n")
    write_seo_pages(products, out_dir, now)
    write_missing_photos(products, out_dir)
    counts = {}
    for p in products:
        counts[p["c"]] = counts.get(p["c"], 0) + 1
    print(f"Built {len(products)} products: {counts}", file=sys.stderr)
    print(f"Items in both feeds: {stats['both']}; priced above RRP: {stats['aboveRRP']}", file=sys.stderr)
    return products


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--leader-file")
    ap.add_argument("--dicker-file")
    ap.add_argument("--deals-file")
    ap.add_argument("--ingram-file")
    ap.add_argument("--out", default=os.path.join(ROOT, "site"))
    a = ap.parse_args()

    def get(file_arg, env, label):
        if file_arg:
            return open(file_arg, encoding="utf-8-sig", errors="replace").read()
        url = os.environ.get(env, "").strip()
        if not url:
            print(f"{label}: no feed link set ({env}); skipping", file=sys.stderr)
            return ""
        try:
            return fetch(url, label)
        except Exception as e:  # keep building with the other supplier
            print(f"{label}: could not download feed: {e}", file=sys.stderr)
            return ""

    leader = get(a.leader_file, "LEADER_FEED_URL", "Leader")
    dicker = get(a.dicker_file, "DICKER_FEED_URL", "Dicker Data")
    ingram = open(a.ingram_file, encoding="utf-8-sig", errors="replace").read() if a.ingram_file else fetch_ingram()
    if not leader and not dicker and not ingram:
        sys.exit("No feed data available; leaving the live site unchanged.")
    deals = get(a.deals_file, "DEALS_FEED_URL", "Email deals")
    products = build(leader, dicker, a.out, deals, ingram)
    if len(products) < 20:
        sys.exit(f"Only {len(products)} products built; something is wrong, not publishing.")


if __name__ == "__main__":
    main()
