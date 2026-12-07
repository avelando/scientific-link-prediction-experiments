"""Conservative concept normalization applied after YAKE (version 2).

Every rule acts on one phrase of one document. Phrases are never merged because they
share words. The original normalizer in ``extract.py`` is kept unchanged so that both
configurations can be compared on identical YAKE output.

Rules
-----
1. Possessives are removed before punctuation ("Alzheimer's disease").
2. Only the head (last) word of a phrase is singularized, so modifiers such as
   "Higgs" in "Higgs boson" are never altered.
3. An acronym is expanded only when the same document defines it.
4. A phrase that occurs only inside a longer extracted phrase of the same document
   is a fragment, as is a phrase ending in a dangling verb.
5. A phrase made exclusively of generic academic words is dropped; any phrase with
   at least one other word is kept whole.
"""

from __future__ import annotations

import re

_POSSESSIVE = re.compile(r"(?<=\w)['’‘´`]s\b", re.IGNORECASE)
_APOSTROPHE = re.compile(r"(?<=s)['’](?=\s|$)")
_NONWORD = re.compile(r"[^\w\s]|_")
_WS = re.compile(r"\s+")
_NUMBER = re.compile(r"^\d+([.,]\d+)?$")

# Words whose final "s" is not a plural inflection.
_KEEP = frozenset("""
analysis apparatus atlas axis basis bias biogas bonus campus canvas chaos chassis consensus
corpus corps cosmos crisis diabetes diagnosis emphasis ethics gas genus glass herpes
hypothesis lens means measles mitosis news nexus nucleus oasis physics plus process
radius rabies sepsis series species status synapsis synthesis thesis thorax virus focus
locus modulus calculus stimulus syllabus torus surplus fetus sinus plexus cactus
higgs stokes mills reynolds hodges jones galois bayes gibbs weiss descartes james williams
adams roberts evans peters sanders yates
""".split())
_IRREGULAR = {
    "analyses": "analysis", "hypotheses": "hypothesis", "syntheses": "synthesis",
    "diagnoses": "diagnosis", "theses": "thesis", "crises": "crisis", "axes": "axis",
    "matrices": "matrix", "indices": "index", "vertices": "vertex", "appendices": "appendix",
    "criteria": "criterion", "phenomena": "phenomenon", "nuclei": "nucleus", "radii": "radius",
    "gases": "gas", "lenses": "lens", "viruses": "virus", "biases": "bias", "foci": "focus",
    "statuses": "status", "movies": "movie", "cookies": "cookie", "children": "child",
}

# Academic boilerplate. Reviewed against frequent single-word concepts of the
# development domain (Computer Science, 2013-2016); see docs/normalizacao-conceitos-v2.md.
GENERIC = frozenset("""
abstract aim analysis approach area article aspect author background based better case
comparative conclusion context data describe described different effect effective existing
finding good group importance important include introduction issue main method methodology
model new note novel nowaday number objective overview paper present presented problem
propose proposed purpose recent recently research result review set show shown study summary
survey technique time type used using various way work year
""".split())
# A phrase ending in one of these is a truncated sentence ("algorithm based").
DANGLING = frozenset("based using used proposed propose present presented show shown "
                     "describe described".split())


def singular(token):
    if token in _IRREGULAR:
        return _IRREGULAR[token]
    if len(token) <= 3 or token in _KEEP or not token.endswith("s"):
        return token
    if token.endswith(("ss", "us", "is", "ics", "ous")):
        return token
    if token.endswith("ies") and len(token) > 4:
        return token[:-3] + "y"
    if token.endswith(("sses", "xes", "ches", "shes", "zzes")):
        return token[:-2]
    return token[:-1]


def clean(phrase):
    """Lower-case, drop possessives and punctuation, singularize the head word only."""
    text = _APOSTROPHE.sub("", _POSSESSIVE.sub("", str(phrase).lower()))
    tokens = _WS.sub(" ", _NONWORD.sub(" ", text)).split()
    while tokens and tokens[0] in ("the", "a", "an"):
        tokens = tokens[1:]
    if tokens:
        tokens[-1] = singular(tokens[-1])
    return " ".join(tokens)


_PARENTHESIS = re.compile(r"\(([A-Za-z][A-Za-z0-9-]{1,9})\)")
_WORD = re.compile(r"[A-Za-z0-9'’]+")


def acronym_definitions(text):
    """``{acronym: long form}`` for "long form (LF)" patterns written in this text.

    The initials of the preceding words must spell the acronym exactly, with at most
    the connectors "of", "and", "the", "for", "in" or "on" skipped.
    """
    found = {}
    for match in _PARENTHESIS.finditer(text or ""):
        acronym = match[1]
        if acronym.endswith("s") and acronym[:-1].isupper():
            acronym = acronym[:-1]
        letters = [c for c in acronym if c.isalpha()]
        if sum(c.isupper() for c in letters) < 2 or len(letters) < 2:
            continue
        before = text[max(0, match.start() - 120):match.start()]
        words = [part for word in before.split() for part in word.split("-") if part]
        need = [c.lower() for c in letters]
        chosen = []
        for word in reversed(words):
            if not need:
                break
            if not _WORD.fullmatch(word):
                break
            chosen.append(word)
            if word[0].lower() == need[-1]:
                need.pop()
            elif word.lower() not in ("of", "and", "the", "for", "in", "on"):
                break
        if not need and len(chosen) >= 2:
            long_form = clean(" ".join(reversed(chosen)))
            if long_form:
                found[acronym.lower()] = long_form
    return found


def only_inside_longer(text, phrases):
    """Phrases whose every occurrence in the text lies inside a longer extracted phrase."""
    lowered = (text or "").lower()
    surfaces = [p.lower() for p in phrases]
    result = []
    for phrase, surface in zip(phrases, surfaces):
        pattern = re.compile(rf"(?<![\w-]){re.escape(surface)}(?![\w-])")
        spans = [m.span() for p in surfaces
                 if len(p.split()) > len(surface.split()) and pattern.search(p)
                 for m in re.finditer(re.escape(p), lowered)]
        occurrences = [m.span() for m in pattern.finditer(lowered)]
        if spans and occurrences and all(
            any(a <= start and end <= b for a, b in spans) for start, end in occurrences
        ):
            result.append(phrase)
    return result


def normalize(phrase, acronyms=None, *, generic=GENERIC):
    """Normalized concept for one raw phrase, or ``None`` when it is not a concept."""
    concept = clean(phrase)
    if acronyms:
        concept = acronyms.get(concept, concept)
    tokens = concept.split()
    if not tokens or len(concept) < 3 or (len(tokens) > 1 and tokens[-1] in DANGLING):
        return None
    if all(t in generic or _NUMBER.match(t) for t in tokens):
        return None
    return concept


def document_concepts(phrases, acronyms, inside, *, generic=GENERIC, min_chars=3):
    """``[(raw phrase, concept or None, rule)]`` for one document, in YAKE order."""
    fragments = set(inside)
    result = []
    for phrase in phrases:
        if phrase in fragments:
            result.append((phrase, None, "fragment"))
            continue
        concept = normalize(phrase, acronyms, generic=generic)
        if concept is None or len(concept) < min_chars:
            result.append((phrase, None, "generic_or_short"))
        else:
            expanded = bool(acronyms) and clean(phrase) in acronyms
            result.append((phrase, concept, "acronym" if expanded else "kept"))
    return result
