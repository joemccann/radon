"""Canonical research publishers. One table, matched by the identity resolver.

Add a firm by appending a ``Publisher``. ``aliases`` are matched case-insensitively
on word boundaries in titles, filenames, sender display names and letterhead;
the longest match wins. ``folder_keys`` are exact library/Dropbox folder names
that are too short or ambiguous for a title (``gs``, ``db``, ``lseg``).
``domains`` are email domains. ``boilerplate`` is disclaimer/letterhead prose
that is too generic to treat as a title alias, or a legal name that should
win on the last page.

``FOLDER_DISPLAY`` is the historic folder map plus these firms. A folder key
that is not in the table still displays with ``str.title``, as before.
"""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Publisher:
    canonical: str
    aliases: tuple[str, ...] = ()
    domains: tuple[str, ...] = ()
    boilerplate: tuple[str, ...] = ()
    folder_keys: tuple[str, ...] = ()


@dataclass(frozen=True)
class Hit:
    canonical: str
    quote: str


# Folder-only keys stay out of title matching. ``lseg`` in a filename is often
# the subject of the note (pinned by test_lseg_discussion_filename). ``gs``,
# ``db`` and ``ms`` are mailbox labels, not title words.
PUBLISHERS = (
    Publisher("Goldman Sachs", ("Goldman Sachs", "Goldman Sachs Research"),
              ("gs.com", "goldmansachs.com"), ("Goldman Sachs & Co. LLC", "Goldman Sachs & Co."), ("gs",)),
    Publisher("J.P. Morgan", ("J.P. Morgan", "JPMorgan", "JP Morgan", "J.P.Morgan"),
              ("jpmorgan.com", "jpmchase.com"), (), ("jp morgan",)),
    Publisher("BofA Global Research",
              ("BofA Global Research", "Bank of America", "BofA", "BofA Securities", "Merrill Lynch"),
              ("bofa.com", "baml.com", "bankofamerica.com"), (), ("bofa", "baml", "merrill", "bofa securities", "bank of america")),
    Publisher("ING", ("ING",), ("ing.com",)),
    Publisher("ANZ", ("ANZ",), ("anz.com",)),
    Publisher("ZKB", ("ZKB",), ()),
    Publisher("SocGen", ("SocGen",), ("socgen.com",), (), ("socgen",)),
    Publisher("Societe Generale", ("Societe Generale",), ("sgcib.com",), (), ("societe generale",)),
    Publisher("Deutsche Bank Research", ("Deutsche Bank Research", "Deutsche Bank"),
              ("db.com", "dbresearch.com"), (), ("deutsche bank",)),
    Publisher("UBS", ("UBS",), ("ubs.com",)),
    Publisher("Citi Research",
              ("Citi Research", "Citigroup Global Markets", "Citigroup", "Citi"),
              ("citi.com", "citigroup.com"), ("Citigroup Global Markets",)),
    Publisher("TS Lombard", ("TS Lombard",), ("tslombard.com",), (), ("ts lombard",)),
    Publisher("Tyler Durden", (), (), (), ("zero hedge",)),
    Publisher("Nomura", ("Nomura",), ("nomura.com",), (), ("nomura (mcelligott)",)),
    Publisher("Wolfe Research", ("Wolfe Research", "Wolfe"), ("wolferesearch.com",), (), ("wolfe",)),
    Publisher("Barclays", ("Barclays",), ("barclays.com",)),
    Publisher("BTIG", ("BTIG",), ("btig.com",)),
    Publisher("Canaccord Genuity", ("Canaccord Genuity", "Canaccord"), ("canaccord.com",), (), ("canaccord",)),
    Publisher("Mizuho", ("Mizuho",), ("mizuho.com",)),
    Publisher("MUFG", ("MUFG",), ("mufg.jp",)),
    Publisher("RaboResearch", ("RaboResearch", "Rabobank"), ("rabobank.com",), (), ("rabobank",)),
    Publisher("PNC Economics", ("PNC Economics", "PNC"), ("pnc.com",), (), ("pnc",)),
    Publisher("RBC Capital Markets", ("RBC Capital Markets", "RBC"), ("rbccm.com", "rbc.com"), (), ("rbc",)),
    Publisher("Bank J Safra Sarasin", ("Bank J Safra Sarasin", "Safra Sarasin"), ("jsafrasarasin.com",), (), ("safra",)),
    Publisher("Standard Chartered", ("Standard Chartered",), ("sc.com",)),
    Publisher("Apollo", ("Apollo",), ("apollo.com",)),
    Publisher("Jefferies", ("Jefferies",), ("jefferies.com",)),
    Publisher("BNP Paribas", ("BNP Paribas",), ("bnpparibas.com",)),
    Publisher("Morgan Stanley", ("Morgan Stanley",), ("morganstanley.com",), (), ("ms",)),
    Publisher("KB Securities", ("KB Securities",), ("kbsec.com", "kbsec.co.kr")),
    Publisher("SEB", ("SEB",), ("seb.se", "sebgroup.com")),
    Publisher("LSEG",
              ("London Stock Exchange Group plc", "London Stock Exchange Group", "FTSE Russell",
               "how we built a better us equity benchmark"),
              ("lseg.com", "ftserussell.com", "ftse.com"),
              ("London Stock Exchange Group plc", "London Stock Exchange Group", "FTSE Russell"),
              ("lseg", "london stock exchange group", "london stock exchange group plc")),
    Publisher("HSBC",
              ("The Hongkong and Shanghai Banking Corporation", "Hongkong and Shanghai Banking Corporation",
               "HSBC Global Research", "HSBC"),
              ("hsbc.com",),
              ("The Hongkong and Shanghai Banking Corporation", "Hongkong and Shanghai Banking Corporation")),
    Publisher("HSBC Asset Management",
              ("HSBC Global Asset Management", "HSBC Asset Management", "HSBC AM"),
              ("assetmanagement.hsbc.com",), ("HSBC Asset Management",)),
    Publisher("Wedbush", ("Wedbush Securities", "Wedbush"), ("wedbush.com",), ("Wedbush Securities",)),
    Publisher("Piper Sandler",
              ("Piper Sandler & Co.", "Piper Sandler & Co", "Piper Sandler", "Piper"),
              ("pipersandler.com", "psc.com"), ("Piper Sandler & Co.", "Piper Sandler & Co")),
    Publisher("Stifel",
              ("Stifel, Nicolaus & Company", "Stifel Nicolaus", "Stifel"),
              ("stifel.com",), ("Stifel, Nicolaus & Company", "Stifel Nicolaus")),
    Publisher("Seaport Research Partners",
              ("Seaport Research Partners", "Seaport Global", "Seaport"),
              ("seaportglobal.com",), ("Seaport Research Partners",)),
    Publisher("NH Investment & Securities",
              ("NH Investment & Securities", "NH Investment and Securities", "NH Investment"),
              ("nhqv.com",), ("NH Investment & Securities",)),
    Publisher("Vanda Research", ("Vanda Research", "Vanda"), ("vandaresearch.com",), ("Vanda Research",)),
    Publisher("Amundi",
              ("Amundi Asset Management", "Amundi Investment Institute", "Weekly Market Directions",
               "ESG Thema", "Amundi"),
              ("amundi.com",), ("Amundi Asset Management",)),
    Publisher("Mauldin Economics",
              ("Mauldin Economics", "Thoughts from the Frontline", "Thoughts From The Frontline", "TFTF"),
              ("mauldineconomics.com",), ("Mauldin Economics",)),
    # Same display the Citadel folder already produces via str.title. Page-brand
    # detection still says "Citadel Securities" when only the page names them.
    Publisher("Citadel", ("Citadel Securities", "Citadel"), ()),
)


def _fold(value: str) -> str:
    return " ".join(value.casefold().split())


def _take(pairs: list[tuple[str, str]]) -> dict[str, str]:
    found: dict[str, str] = {}
    for surface, canonical in pairs:
        key = _fold(surface)
        prior = found.get(key)
        if prior is not None and prior != canonical:
            raise RuntimeError(f"publisher alias {surface!r} is both {prior!r} and {canonical!r}")
        found[key] = canonical
    return found


def _compile(pairs: list[tuple[str, str]]):
    lookup = _take(pairs)
    ordered = sorted(lookup, key=len, reverse=True)
    if not ordered:
        return re.compile(r"a^"), lookup
    pattern = "|".join(re.escape(surface) for surface in ordered)
    return re.compile(rf"(?<![\w])(?:{pattern})(?![\w])", re.I), lookup


def _build():
    folders: list[tuple[str, str]] = []
    titles: list[tuple[str, str]] = []
    boilerplate: list[tuple[str, str]] = []
    domains: list[tuple[str, str]] = []
    for firm in PUBLISHERS:
        for surface in (*firm.aliases, *firm.folder_keys):
            folders.append((surface, firm.canonical))
        for surface in firm.aliases:
            titles.append((surface, firm.canonical))
        for surface in firm.boilerplate:
            boilerplate.append((surface, firm.canonical))
        for domain in firm.domains:
            domains.append((domain.casefold().lstrip("@"), firm.canonical))
    domain_index = _take(domains)
    ordered_domains = sorted(domain_index, key=len, reverse=True)
    title_re, title_lookup = _compile(titles)
    boiler_re, boiler_lookup = _compile(boilerplate)
    return _take(folders), ordered_domains, domain_index, title_re, title_lookup, boiler_re, boiler_lookup


FOLDER_DISPLAY, _DOMAIN_ORDER, _DOMAIN_INDEX, _TITLE_RE, _TITLE_LOOKUP, _BOILER_RE, _BOILER_LOOKUP = _build()

_EMAIL = re.compile(r"[\w.%+\-]+@((?:[a-z0-9-]+\.)+[a-z]{2,})", re.I)


def folder_label(folder: str) -> str:
    """Canonical firm for a library/Dropbox folder, or the historic title case."""
    key = _fold(folder)
    if key in FOLDER_DISPLAY:
        return FOLDER_DISPLAY[key]
    return folder.title()


def _search(text: str, pattern, lookup) -> Hit | None:
    matches = list(pattern.finditer(text))
    if not matches:
        return None
    best = max(matches, key=lambda match: (len(match.group(0)), -match.start()))
    canonical = lookup.get(_fold(best.group(0)))
    if not canonical:
        return None
    return Hit(canonical, best.group(0))


def _normalize(text: str) -> str:
    return " ".join(text.replace("_", " ").replace("-", " ").split())


def match_text(text: str) -> Hit | None:
    """Longest word-boundary alias in ``text``, or None."""
    if not text or not str(text).strip():
        return None
    raw = " ".join(str(text).split())
    hits = []
    for sample in dict.fromkeys((raw, _normalize(raw))):
        hit = _search(sample, _TITLE_RE, _TITLE_LOOKUP)
        if hit:
            hits.append(hit)
    if not hits:
        return None
    return max(hits, key=lambda hit: (len(hit.quote),))


def match_boilerplate(text: str) -> Hit | None:
    """Longest disclaimer/legal-name phrase in ``text``, or None."""
    if not text or not str(text).strip():
        return None
    return _search(" ".join(str(text).split()), _BOILER_RE, _BOILER_LOOKUP)


def match_emails(text: str) -> Hit | None:
    """Longest known sender domain in ``text``, or None. Display names are ignored."""
    if not text:
        return None
    best = None
    for match in _EMAIL.finditer(text):
        host = match.group(1).casefold().rstrip(".")
        for domain in _DOMAIN_ORDER:
            if host == domain or host.endswith("." + domain):
                cand = (len(domain), -match.start(), _DOMAIN_INDEX[domain], match.group(0))
                if best is None or cand[:2] > best[:2]:
                    best = cand
                break
    if best is None:
        return None
    return Hit(best[2], best[3])


def match_sender(text: str) -> Hit | None:
    """Email domain, then display-name alias. The domain wins when both are present."""
    if not text or not str(text).strip():
        return None
    return match_emails(text) or match_text(text)
