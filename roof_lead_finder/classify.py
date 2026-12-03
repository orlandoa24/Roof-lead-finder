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

# Wording that can only mean the main roof covering was replaced.
_EXPLICIT_REROOF = re.compile(
    r"\bre-?\s?roof"
    r"|\btear[\s-]?off"
    r"|\broof(?:ing)?\s+(?:replace|replacement|re-?cover|recovery|overlay|tear)"
    r"|\breplac\w*\s+(?:the\s+|existing\s+|entire\s+|all\s+)?(?:\w+\s+)?roof(?!\s*top)(?!\s*(?:panel|deck))"
    r"|\bre-?shingl"
    r"|\bover\s+(?:the\s+)?existing\s+(?:shingle|roof)"
)
# Wording that usually means a new roof, unless it is about a porch, lanai, etc.
_LIKELY_REROOF = re.compile(
    r"\bnew\s+(?:\w+\s+)?roof(?:ing)?\b(?!\s*(?:top|mount))"
    r"|\b(?:shingles?|metal\s+roof|tile\s+roof)\s+(?:replace|install)"
    r"|\binstall\w*\s+(?:new\s+)?(?:\w+\s+)?shingles?"
)
_SOLAR = re.compile(r"\bsolar\b|\bphoto-?voltaic\b|\bpv\b|\bkw\b|\bbattery\b")
_ROOFTOP_EQUIPMENT = re.compile(
    r"\broof\s*top\b|\brooftop\b|\brtu\b|\bhvac\b|\bantenna\b|\bcell\s+tower\b"
    r"|\broof[\s-]mount|\bmechanical\b|\ba/?c\b|\bair\s+condition|\bcondenser\b|\bexhaust\s+fan|\bvent\b"
)
# Structures other than the house's main roof.
_ACCESSORY = re.compile(
    r"\bscreen\w*|\bscrn\b|\bpool\s*(?:cage|enclosure)|\bcage\b"
    r"|\blanai\b|\bpatio\b|\bcarport\b|\bpavil+ion|\bgazebo\b|\bpergola\b|\bcanopy\b|\bporch\b"
    r"|\baddition\b|\badd\s+sq|\bsun\s*room\b|\bglass\s+room\b|\bshed\b|\bgarage\b|\bawning\b"
    r"|\blouver|\baccessory\b|\bdock\b|\bboat\b|\bbarn\b|\bcabana\b|\btiki\b"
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
    if _EXPLICIT_REROOF.search(text):
        return ROOF_REPLACEMENT
    if _NEW_CONSTRUCTION.search(text) or (work_class_new and not _ROOF_WORD.search(text)):
        return NEW_CONSTRUCTION
    if not _ROOF_WORD.search(text):
        return OTHER
    if _ACCESSORY.search(text) or _ROOFTOP_EQUIPMENT.search(text):
        return OTHER
    if _REPAIR.search(text) and not _LIKELY_REROOF.search(text):
        return ROOF_REPAIR
    # A permit about a roof with no other signal (e.g. permit type "Roofing")
    # is nearly always a replacement: repairs often need no permit at all.
    return ROOF_REPLACEMENT
