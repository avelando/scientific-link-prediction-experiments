"""Optional cleanup rules, kept apart from the containment ablation.

They act on top of ``normalize_v2`` (which is not modified) and are only used by the
``conservadora_limpa`` configuration:

1. a phrase containing a LaTeX command name is residue of markup;
2. a phrase with a first-person pronoun, or ending in a finite research verb, is a
   piece of discourse ("paper we determine");
3. the head word is not singularized when it is a short upper-case acronym ("AIDS") or
   an invariant noun ("hydrops", "pancreas").

Greek letter names and ordinary mathematical words are deliberately absent.
"""

from __future__ import annotations

from slpe.concepts import normalize_v2

# Command names that are not English words.
LATEX = frozenset("""
backslash bigcup bigcap bigoplus bigotimes boldsymbol cdot cdots geqslant geq leqslant leq
neq emph frac hbox infty langle rangle ldots mathbb mathbf mathcal mathfrak mathit mathrm
mathscr mathsf mbox ominus oplus otimes operatorname overline overrightarrow rightarrow
leftarrow longrightarrow setminus subseteq supseteq subsetneq textbf textit textrm textsf
underline varepsilon varnothing varphi varrho vartheta widehat widetilde
""".split())
PRONOUNS = frozenset(("we", "our"))
FINITE_VERBS = frozenset("""
analyze analyzed consider considered demonstrate demonstrated determine determined discuss
discussed examine examined investigate investigated obtain obtained prove proved reveal
revealed suggest suggested
""".split())
MAX_ACRONYM = 5
INVARIANT = frozenset("""
ascites biceps caries facies feces forceps hydrops lupus mumps pancreas quadriceps rabies
rickets scabies shingles tetanus triceps
""".split())


def surface_tokens(phrase):
    """Words of the phrase with their original case, split as the normalizer splits them."""
    text = normalize_v2._APOSTROPHE.sub("", normalize_v2._POSSESSIVE.sub("", str(phrase)))
    return normalize_v2._WS.sub(" ", normalize_v2._NONWORD.sub(" ", text)).split()


def keeps_final_s(tokens):
    """Whether the last word's "s" must stay. A short upper-case word counts as an
    acronym only when the phrase is not written entirely in capitals."""
    head = tokens[-1]
    if head.lower() in INVARIANT:
        return True
    acronym = head.isupper() and 1 < len(head) <= MAX_ACRONYM
    return acronym and (len(tokens) == 1 or any(not t.isupper() for t in tokens[:-1]))


def clean_decision(phrase, concept, acronyms=None):
    """``(concept or None, rule)`` for a concept already produced by ``normalize_v2``."""
    if concept is None:
        return None, None
    surface = surface_tokens(phrase)
    lowered = [t.lower() for t in surface]
    if any(t in LATEX for t in lowered) or any(t in LATEX for t in concept.split()):
        return None, "latex_residue"
    if any(t in PRONOUNS for t in lowered) or (len(lowered) > 1 and lowered[-1] in FINITE_VERBS):
        return None, "discourse"
    expanded = bool(acronyms) and normalize_v2.clean(phrase) in acronyms
    if surface and not expanded and keeps_final_s(surface):
        tokens = concept.split()
        if tokens[-1] != lowered[-1]:
            return " ".join([*tokens[:-1], lowered[-1]]), "head_not_singularized"
    return concept, None
