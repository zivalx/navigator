"""Link the exchange listings of one company (TEVA / TEVA.TA) by Yahoo long name."""
import re

# Yahoo venue suffixes. Class suffixes (BRK-B, .B) are deliberately not here.
VENUE_SUFFIXES = (
    ".TA .L .DE .F .PA .AS .MI .MC .ST .CO .HE .OL .BR .LS .VI .IR .T .HK "
    ".SS .SZ .KS .TW .SI .NS .BO"
).split()


def name_key(name: str) -> str:
    """Casefolded long name with whitespace collapsed (the match key)."""
    return re.sub(r"\s+", " ", (name or "").strip()).casefold()


def base_ticker(symbol: str) -> str:
    """Upper-cased symbol with a known Yahoo venue suffix removed."""
    s = (symbol or "").strip().upper()
    for suffix in VENUE_SUFFIXES:
        if s.endswith(suffix) and len(s) > len(suffix):
            return s[: -len(suffix)]
    return s
