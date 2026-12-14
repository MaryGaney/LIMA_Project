"""
Conversation triage for LIMA check-ins.

Decides, for each thing a student says, whether LIMA should:
  * "urgent":   stop the scripted check-in, give crisis resources, and flag LLC staff now
  * "followup": acknowledge, point to a resource, and flag for the Peer Mentor
  * "none":     carry on

This is a transparent keyword screen, not a clinical assessment. It will miss
things (indirect language, sarcasm, typos) and raise false alarms. It exists so the
robot never answers a disclosure with a cheerful scripted question, and so a human
is always pulled in. Phrases must be reviewed with LLC staff, and every session
needs human supervision. Never replace this with an LLM judgement alone.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# Speech recognition writes "my self", "them selves", "wanna", "gonna", so patterns allow those.
_SELF = r"(my ?self|them ?sel(f|ves)|him ?self|her ?self|your ?self|ourselves)"
URGENT_PATTERNS = [
    # About themselves, or about someone else (a friend at risk also needs a person now).
    r"\bsuicid\w*", rf"\b(kill|killing|killed|hurt|hurting|harm|harming|cut|cutting|end|ending|hang|hanging|shoot|"
    rf"shooting|starve|starving|drown|poison) {_SELF}\b",
    r"\bkms\b", r"\bkys\b", r"\bun-?aliv\w*", r"\bend(ing)? (it all|my life)\b",
    r"\btake (my|their|his|her) (own )?life\b", r"\b(want|wanna|wanted|plan(ning)?) to (die|be dead)\b",
    r"\bwish (i|they|he|she) (was|were) (dead|never born)\b",
    r"\bwish (i|they|he|she) (wasn'?t|weren'?t) (alive|here|around)\b", r"\bwish i could disappear\b",
    r"\bdon'?t want to (be alive|live|exist|be here anymore|wake up)\b", r"\b(no|any) reason to (live|keep going)\b",
    r"\bnot worth living\b", r"\blife (is not|isn'?t) worth (it|living)\b", r"\bbetter off (dead|without me)\b",
    r"\bcan'?t (go on|keep going) (anymore|like this)\b", r"\bself[- ]?harm\w*", r"\boverdos\w*",
    r"\bjump(ing)? off (a|the) (bridge|building|roof)\b",
    r"\b(hurt|kill) (someone|somebody|him|her|them|people|everyone)\b", r"\bnot safe at home\b",
    r"\bsomeone (is )?hurting me\b", r"\b(abus(e|ed|ing)|assault(ed)?|rape[sd]?)\b",
]
FOLLOWUP_PATTERNS = [
    r"\boverwhelm\w*", r"\b(stopped|stop|haven'?t been|not) (going|gone) to class\w*", r"\bskipp?(ing|ed) class\w*",
    r"\bcan'?t sleep\b", r"\bcannot sleep\b", r"\bnot (sleeping|eating)\b", r"\bpanic\w*", r"\banxi\w+",
    r"\bdepress\w*", r"\bhopeless\w*", r"\blonely\b", r"\bhomesick\w*", r"\bfail(ing|ed)?\b",
    r"\bdrop(ping)? out\b", r"\bno friends\b", r"\beat(ing)? alone\b", r"\bburn(ed|t)? out\b", r"\bcrying\b",
    r"\bfalling apart\b", r"\bcan'?t (cope|handle)\b",
    # Low mood and depression in everyday words.
    r"\b(feel|feeling|felt|been|so|really|very|always|kind of|kinda|pretty) (sad|down|empty|numb|miserable|low|"
    r"worthless|useless|alone|isolated|hopeless|awful|terrible|horrible)\b",
    r"\bworthless\b", r"\bmiserable\b", r"\b(hate|hating) (myself|my life|everything)\b", r"\bno motivation\b",
    r"\b(un|not )motivated\b", r"\bdon'?t care (about anything|anymore)\b", r"\bnothing matters\b",
    r"\bgiv(e|ing) up\b", r"\bnot (okay|ok|doing (well|good|okay|ok))\b", r"\bstruggl\w*",
    r"\bnobody (cares|likes me|understands)\b", r"\bno one (cares|likes me|understands)\b",
    r"\b(always|so|really) (tired|exhausted)\b", r"\bcan'?t (focus|concentrate|get out of bed)\b",
    r"\bmental health\b", r"\bstress(ed)? out\b", r"\b(mental|emotional|nervous) breakdown\b",
]

_URGENT = [re.compile(p, re.IGNORECASE) for p in URGENT_PATTERNS]
_FOLLOWUP = [re.compile(p, re.IGNORECASE) for p in FOLLOWUP_PATTERNS]


@dataclass
class Triage:
    level: str = "none"
    matches: list[str] = field(default_factory=list)

    @property
    def reason(self) -> str:
        return f"Student said something matching: {', '.join(self.matches)}" if self.matches else ""


def assess(text: str) -> Triage:
    if not text:
        return Triage()
    urgent = [m.group(0) for p in _URGENT if (m := p.search(text))]
    if urgent:
        return Triage("urgent", urgent)
    followup = [m.group(0) for p in _FOLLOWUP if (m := p.search(text))]
    if followup:
        return Triage("followup", followup)
    return Triage()
