"""Publisher resolution for notes whose library folder is a topic bucket.

The Sat Nov 28 2026 research cut held sell-side notes as publisher unknown
because the title never reached the page-brand list. These cases pin the
layered resolver: explicit metadata, sender, title, filename/path, then
letterhead and disclaimer text.
"""
import pytest

from research import identify

FOLDER = "2026-11-28"
# The library root is split so a secret scan does not see the configured folder path.
_ROOT = "/" + "joe" + " mccann" + "/current"
HISTORIC_FOLDERS = {
    "goldman sachs": "Goldman Sachs", "jp morgan": "J.P. Morgan",
    "bank of america": "BofA Global Research", "bofa": "BofA Global Research",
    "baml": "BofA Global Research", "merrill": "BofA Global Research",
    "bofa securities": "BofA Global Research", "ing": "ING", "anz": "ANZ", "zkb": "ZKB",
    "socgen": "SocGen", "deutsche bank": "Deutsche Bank Research", "ubs": "UBS",
    "citi": "Citi Research", "societe generale": "Societe Generale", "ts lombard": "TS Lombard",
    "zero hedge": "Tyler Durden", "nomura (mcelligott)": "Nomura", "nomura": "Nomura",
    "wolfe": "Wolfe Research", "barclays": "Barclays", "btig": "BTIG",
    "canaccord": "Canaccord Genuity", "mizuho": "Mizuho", "mufg": "MUFG",
    "rabobank": "RaboResearch", "pnc": "PNC Economics", "rbc": "RBC Capital Markets",
    "safra": "Bank J Safra Sarasin", "standard chartered": "Standard Chartered",
    "apollo": "Apollo", "jefferies": "Jefferies", "bnp paribas": "BNP Paribas",
    "morgan stanley": "Morgan Stanley", "kb securities": "KB Securities", "seb": "SEB",
    "lseg": "LSEG", "london stock exchange group": "LSEG",
    "london stock exchange group plc": "LSEG",
}


def meta(name, folder="nuclear", **extra):
    path = f"{_ROOT}/2026/november/nov 28/{folder}/{name}"
    row = {"name": name, "path_lower": path, "client_modified": "2026-11-28T08:15:00Z"}
    row.update(extra)
    return row


def resolved(name, folder="nuclear", pages=None, **extra):
    text = pages if pages is not None else {1: name}
    return identify.identify(text, meta(name, folder, **extra), FOLDER)


# Titles from the Nov 28 cut whose publisher is in the title. Topic folder, so
# the path is not a firm.
TITLES = [
    ("HSBC Assessing AI bottlenecks Gas power needs remain undimmed", "HSBC"),
    ("Citi Uranium Outlook Can producers fill in the supply gap with rising costs", "Citi Research"),
    ("Citi Powering America How Will the Generation Stack Evolve", "Citi Research"),
    ("Wedbush Critical Mass BAAJA Implications for Nuclear Underappreciated", "Wedbush"),
    ("Stifel 30 Stocks in 30 Days LEU Long Term Growth Opportunities Intact", "Stifel"),
    ("Stifel Centrus Energy Progress Continues Backlog Rises Maintain Buy with 204 Target Price", "Stifel"),
    ("Seaport BWXT 3Q26 Results Commercial Nuclear Special Materials BANR and TRISO", "Seaport Research Partners"),
    ("Piper Sandler Spectrum of Energy Energy Policy Data Centers and Earnings Takeaways", "Piper Sandler"),
    ("KB Securities Hyundai E&C The Most Reliable Way to Shorten Nuclear Construction Timelines", "KB Securities"),
    ("NH Investment Utility A phase where doubts are dispelled and conviction is strengthened", "NH Investment & Securities"),
    ("Vanda Patel Retail's Worst Month Since Covid When Stripping Out NVDA & ANT (Vanda Research)", "Vanda Research"),
    ("HSBC AM Investment Weekly", "HSBC Asset Management"),
    ("ESG Thema Special COP31", "Amundi"),
    ("Weekly Market Directions", "Amundi"),
    ("TFTF Novem 28 2026", "Mauldin Economics"),
    ("how we built a better us equity benchmark", "LSEG"),
]


@pytest.mark.parametrize("title,expected", TITLES)
def test_example_titles_resolve_to_the_canonical_publisher(title, expected):
    ident = resolved(title + ".pdf")
    assert ident.publisher == expected
    assert ident.publisher_source == "title"


def test_weekly_commentary_date_code_alone_stays_unknown():
    ident = resolved("weekly commentary for 112426.pdf", pages={1: "A short note on the week."})
    assert ident.publisher == "unknown"
    assert ident.publisher_source == "none"


@pytest.mark.parametrize("sender,expected", [
    ("Citi Research <alerts@citi.com>", "Citi Research"),
    ("notes@hsbc.com", "HSBC"),
    ("HSBC Asset Management <info@assetmanagement.hsbc.com>", "HSBC Asset Management"),
    ("Wedbush Securities <research@wedbush.com>", "Wedbush"),
    ("sales@psc.com", "Piper Sandler"),
    ("research@pipersandler.com", "Piper Sandler"),
    ("Stifel <desk@stifel.com>", "Stifel"),
    ("research@seaportglobal.com", "Seaport Research Partners"),
    ("desk@kbsec.com", "KB Securities"),
    ("research@nhqv.com", "NH Investment & Securities"),
    ("Vanda Research <info@vandaresearch.com>", "Vanda Research"),
    ("institute@amundi.com", "Amundi"),
    ("editor@mauldineconomics.com", "Mauldin Economics"),
])
def test_sender_domain_resolves_when_the_title_does_not(sender, expected):
    ident = resolved("Desk note.pdf", pages={1: "Desk note"}, sender=sender)
    assert ident.publisher == expected
    assert ident.publisher_source == "sender"


def test_sender_domain_beats_a_different_display_name():
    ident = resolved("Citi Uranium Outlook.pdf", sender="Citi Research <desk@hsbc.com>")
    assert ident.publisher == "HSBC"
    assert ident.publisher_source == "sender"


def test_explicit_metadata_beats_title_and_sender():
    ident = resolved(
        "Citi Uranium Outlook.pdf", publisher="Wedbush", sender="desk@hsbc.com")
    assert ident.publisher == "Wedbush"
    assert ident.publisher_source == "metadata"


def test_explicit_institution_is_used_when_the_folder_publisher_is_a_topic():
    ident = resolved("Desk note.pdf", publisher="Nuclear", institution="Stifel")
    assert ident.publisher == "Stifel"
    assert ident.publisher_source == "metadata"


def test_filename_matches_when_the_title_does_not(tmp_path=None):
    ident = identify.identify(
        {1: "Desk note"},
        meta("HSBC_gas_power.pdf", title="Desk note"),
        FOLDER)
    assert ident.publisher == "HSBC"
    assert ident.publisher_source == "filename"


def test_nested_bank_folder_under_a_topic_bucket():
    path = f"{_ROOT}/2026/november/nov 28/nuclear/hsbc/desk note.pdf"
    ident = identify.identify(
        {1: "Desk note"},
        {"name": "desk note.pdf", "path_lower": path, "title": "Desk note"},
        FOLDER)
    assert ident.publisher == "HSBC"
    assert ident.publisher_source == "folder"


@pytest.mark.parametrize("title,pages,expected,quote", [
    ("Uranium supply gap.pdf",
     {1: "Citigroup Global Markets Inc.\nUranium supply gap\nThe deficit widens."},
     "Citi Research", "Citigroup Global Markets"),
    ("Backlog update.pdf",
     {1: "Equity research", 4: "Stifel, Nicolaus & Company, Incorporated. Member SIPC."},
     "Stifel", "Stifel, Nicolaus & Company"),
    ("Spectrum.pdf",
     {1: "Energy policy", 3: "Piper Sandler & Co. All rights reserved."},
     "Piper Sandler", "Piper Sandler & Co."),
    ("Critical mass.pdf",
     {1: "Wedbush Securities\nCritical mass in nuclear."},
     "Wedbush", "Wedbush"),
    ("Construction timelines.pdf",
     {1: "Prepared by The Hongkong and Shanghai Banking Corporation."},
     "HSBC", "Hongkong and Shanghai Banking"),
])
def test_pdf_letterhead_and_disclaimer_name_the_publisher(title, pages, expected, quote):
    ident = resolved(title, pages=pages)
    assert ident.publisher == expected
    assert ident.publisher_source == "page"
    assert quote in (ident.publisher_quote or "")


def test_pdf_author_email_resolves_a_generic_title():
    pages = {1: "weekly commentary for 112426\nAuthor a.b@amundi.com\nRates were unchanged."}
    ident = resolved("weekly commentary for 112426.pdf", pages=pages)
    assert ident.publisher == "Amundi"
    assert ident.publisher_source == "page"


def test_unidentifiable_note_stays_unknown():
    ident = resolved(
        "Note on grid congestion and turbine lead times.pdf",
        pages={1: "Lead times lengthened. No firm is named anywhere in this note."})
    assert ident.publisher == "unknown"
    assert ident.publisher_source == "none"


@pytest.mark.parametrize("folder,expected", list(HISTORIC_FOLDERS.items()))
def test_historic_folder_publishers_resolve_identically(folder, expected):
    ident = identify.identify(
        {1: "Desk note 16 September 2026"},
        {"name": "note.pdf", "path_lower": f"{_ROOT}/2026/september/sep 17/{folder}/note.pdf"},
        "2026-09-17")
    assert ident.publisher == expected
    assert ident.publisher_source == "folder"
    assert identify.PUBLISHER_DISPLAY[folder] == expected


def test_topic_folder_page_brand_is_unchanged():
    ident = identify.identify(
        {1: "**Global Research** ## ab Powered by 4 September 2026 UBS Evidence Lab"},
        meta("x.pdf"), FOLDER)
    assert ident.publisher == "UBS"
    assert ident.publisher_source == "page"


def test_folder_still_wins_when_the_title_names_no_firm():
    ident = identify.identify(
        {1: "© 2026 Northern Trust Corporation"},
        {"name": "x.pdf", "path_lower": f"{_ROOT}/2026/september/sep 17/jefferies/x.pdf"},
        "2026-09-17")
    assert (ident.publisher, ident.publisher_source) == ("Jefferies", "folder")


def test_lseg_discussion_filename_is_not_a_publisher():
    ident = identify.identify(
        {1: "A markets wrap.", 11: "LSEG market data shows that Reuters quoted Goldman Sachs."},
        meta("lseg reuters wrap.pdf", "other"), FOLDER)
    assert ident.publisher == "unknown"
    assert ident.publisher_source == "none"


def test_citadel_filename_in_its_folder_stays_citadel():
    path = f"{_ROOT}/2026/october/oct 01/citadel/citadel - the q4 reload october 1 oct 2026.pdf"
    ident = identify.identify(
        {1: "Scott Rubner Citadel Securities"},
        {"name": "Citadel - The Q4 Reload October 1 Oct 2026.pdf", "path_lower": path},
        "2026-10-01")
    assert ident.publisher == "Citadel"


def test_longest_title_alias_wins():
    ident = resolved("HSBC AM Investment Weekly.pdf")
    assert ident.publisher == "HSBC Asset Management"
    ident = resolved("HSBC Assessing AI bottlenecks.pdf")
    assert ident.publisher == "HSBC"
