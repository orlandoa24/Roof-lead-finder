"""Classify building permits by what they mean for a roof's age.

Categories:
  roof_replacement  - reroof / tear-off / new roof covering: resets roof age
  roof_repair       - repair or patch: does not reset roof age
  new_construction  - new home: the roof is as old as the house
  other             - everything else (including rooftop solar and HVAC)
"""

from __future__ import annotations

import re

ROOF_REPLACEMENT = "roof_replacement"
ROOF_REPAIR = "roof_repair"
NEW_CONSTRUCTION = "new_construction"
OTHER = "other"

_STRONG_REROOF = re.compile(
    r"\bre-?\s?roof"
    r"|\broof(?:ing)?\s+(?:replace|replacement|re-?cover|recovery|overlay|tear)"
    r"|\breplac\w*\s+(?:the\s+|existing\s+|entire\s+|all\s+)?(?:\w+\s+)?roof(?!\s*top)"
    r"|\btear[\s-]?off"
    r"|\bnew\s+(?:\w+\s+)?roof(?:ing)?\b(?!\s*(?:top|mount))"
    r"|\bre-?shingl"
    r"|\b(?:shingles?|metal\s+roof|tile\s+roof)\s+(?:replace|install)"
    r"|\binstall\w*\s+(?:new\s+)?(?:\w+\s+)?shingles?"
)
_EXPLICIT_REROOF = re.compile(
    r"\bre-?\s?roof|\btear[\s-]?off|\broof(?:ing)?\s+replace|\breplac\w*\s+(?:the\s+|existing\s+)?roof"
)
_SOLAR = re.compile(r"\bsolar\b|\bphoto-?voltaic\b|\bpv\b|\bkw\b|\bbattery\b")
_ROOFTOP_EQUIPMENT = re.compile(
    r"\broof\s*top\b|\brooftop\b|\brtu\b|\bhvac\b|\bantenna\b|\bcell\s+tower\b"
    r"|\broof[\s-]mount|\bmechanical\s+unit"
)
_REPAIR = re.compile(r"\brepair|\bpatch|\bleak|\bstorm\s+damage\s+repair|\bminor\b")
_NEW_CONSTRUCTION = re.compile(
    r"\bnew\s+(?:single[\s-]?family|sfr|sfd|residence|residential\s+(?:building|dwelling|construction)"
    r"|home|dwelling|house|construction|build(?:ing)?|duplex|townhome|townhouse)"
    r"|\bnew\s+(?:1|2|one|two)[\s-]?(?:story|family)"
    r"|\bconstruct\w*\s+(?:a\s+)?(?:new\s+)?(?:single[\s-]?family|sfr|sfd|residence|dwelling|home)"
)
_ROOF_WORD = re.compile(r"\broof|\bshingle")


def classify_permit(*texts: str | None) -> str:
    """Classify a permit from its type / work class / description text."""
    text = " | ".join(str(t) for t in texts if t).lower()
    if not text.strip():
        return OTHER
    work_class_new = bool(re.search(r"(?:^|\|)\s*new\s*(?:\||$)", text))
    if _SOLAR.search(text):
        # Solar permits often say "roof"; only an explicit reroof counts.
        return ROOF_REPLACEMENT if _EXPLICIT_REROOF.search(text) else OTHER
    if _STRONG_REROOF.search(text):
        return ROOF_REPLACEMENT
    if _NEW_CONSTRUCTION.search(text) or (work_class_new and not _ROOF_WORD.search(text)):
        return NEW_CONSTRUCTION
    if not _ROOF_WORD.search(text):
        return OTHER
    if _ROOFTOP_EQUIPMENT.search(text):
        return OTHER
    if _REPAIR.search(text):
        return ROOF_REPAIR
    # A permit about a roof with no other signal (e.g. permit type "Roofing")
    # is nearly always a replacement: repairs often need no permit at all.
    return ROOF_REPLACEMENT
