"""Candidate selection from the observed novelty universe at a temporal cut."""

from __future__ import annotations

import random
from array import array
from bisect import bisect_right
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from heapq import merge
from itertools import combinations

import networkx as nx

from slpe.networks.novelty import NoveltyLedger

DIST_ABSENT = -2
DIST_DISCONNECTED = -1
DIST_FAR = -3


def distance_class(distance: int, cutoff: int | None = None) -> str:
    """Separate absent concepts, disconnected components and paths beyond the limit."""
    if distance == DIST_ABSENT:
        return "absent"
    if distance == DIST_DISCONNECTED:
        return "disconnected"
    limit = cutoff or 5
    return f">{limit}" if distance == DIST_FAR or distance > limit else str(distance)


@dataclass(frozen=True)
class CandidatePair:
    a: str
    b: str
    label: int
    inclusion_prob: float
    distance: int
    same_community: bool | None
    active_endpoints: int = 0
    isolated_endpoints: int = 0
    same_component: bool | None = None
    stratum: str | None = None


def emergent_positive_pairs(
    future_doc_concepts: Mapping[str, Iterable[str]] | Iterable[Iterable[str]],
    ledger: NoveltyLedger,
    *,
    eligible_concepts: set[str] | None = None,
) -> set[frozenset[str]]:
    documents = (
        future_doc_concepts.values()
        if isinstance(future_doc_concepts, Mapping)
        else future_doc_concepts
    )
    eligible = ledger.concepts if eligible_concepts is None else ledger.concepts & eligible_concepts
    return {
        frozenset((a, b))
        for concepts in documents
        for a, b in combinations(sorted(eligible.intersection(concepts)), 2)
        if not ledger.has_cooccurred(a, b)
    }


def pair_distance(g: nx.Graph, a: str, b: str) -> int:
    if a not in g or b not in g:
        return DIST_ABSENT
    try:
        return nx.shortest_path_length(g, a, b)
    except nx.NetworkXNoPath:
        return DIST_DISCONNECTED


class CandidateUniverse:
    """All unordered pairs in V(T) except historical cooccurrences."""

    def __init__(self, ledger, feature_graph, eligible_concepts=None, *, distance_cutoff=None):
        self.graph = feature_graph
        known = ledger.concepts
        eligible = known if eligible_concepts is None else known & set(eligible_concepts)
        self.concepts = sorted(eligible)
        self.index = {concept: i for i, concept in enumerate(self.concepts)}
        self.offsets = [i * (2 * len(self.concepts) - i - 1) // 2
                        for i in range(len(self.concepts))]
        ranks = (self.rank(a, b) for a, b in ledger.iter_pairs()
                 if a in self.index and b in self.index)
        if not getattr(ledger, "ordered_pairs", False):
            ranks = sorted(set(ranks))
        self.blocked = array("Q", ranks)
        self.size = len(self.concepts) * (len(self.concepts) - 1) // 2
        self.size -= len(self.blocked)
        self.components = {
            n: i for i, nodes in enumerate(nx.connected_components(feature_graph)) for n in nodes
        }
        self.communities = {
            n: i for i, nodes in enumerate(nx.community.label_propagation_communities(feature_graph))
            for n in nodes
        } if len(feature_graph) else {}
        self.distance_cutoff = distance_cutoff
        self._source = None
        self._distances = {}

    def rank(self, a, b):
        i, j = sorted((self.index[a], self.index[b]))
        return self.offsets[i] + j - i - 1

    def pair(self, rank):
        i = bisect_right(self.offsets, rank) - 1
        return self.concepts[i], self.concepts[i + rank - self.offsets[i] + 1]

    @staticmethod
    def is_blocked(rank, blocked):
        position = bisect_right(blocked, rank)
        return position > 0 and blocked[position - 1] == rank

    @staticmethod
    def expand_slot(slot, blocked):
        # Binary search the implicit boundary rank[j] - j without another array.
        lo, hi = 0, len(blocked)
        while lo < hi:
            mid = (lo + hi) // 2
            if blocked[mid] - mid <= slot:
                lo = mid + 1
            else:
                hi = mid
        return slot + lo

    def positive_ranks(self, positives):
        return {
            self.rank(a, b)
            for pair in positives if len(pair) == 2
            for a, b in [tuple(pair)]
            if a in self.index and b in self.index and not self.is_blocked(self.rank(a, b), self.blocked)
        }

    def describe(self, a, b, label, probability=1.0):
        if a >= b or a not in self.index or b not in self.index or self.is_blocked(self.rank(a, b), self.blocked):
            raise ValueError("Candidate conflicts with the historical ledger")
        return self._describe(a, b, label, probability)

    def _describe(self, a, b, label, probability=1.0):
        graph = self.graph
        active = int(a in graph) + int(b in graph)
        isolated = sum(1 for node in (a, b) if node in graph and graph.degree(node) == 0)
        same_component = same_community = None
        distance = DIST_ABSENT
        if active == 2:
            same_component = self.components[a] == self.components[b]
            same_community = self.communities[a] == self.communities[b]
            distance = DIST_DISCONNECTED
            if same_component:
                if self._source != a:
                    self._distances = nx.single_source_shortest_path_length(
                        graph, a, cutoff=self.distance_cutoff
                    )
                    self._source = a
                distance = self._distances.get(b, DIST_FAR)
        return CandidatePair(
            a, b, label, probability, distance, same_community, active, isolated, same_component
        )

    def enumerate(self, positives) -> Iterator[CandidatePair]:
        positive_ranks = self.positive_ranks(positives)
        blocked = iter(self.blocked)
        next_blocked = next(blocked, None)
        for rank, (a, b) in enumerate(combinations(self.concepts, 2)):
            if rank == next_blocked:
                next_blocked = next(blocked, None)
            else:
                yield self._describe(a, b, int(rank in positive_ranks))

    def sample(self, positives, size, *, seed=0, design="uniform"):
        """Fixed-size draws without replacement, with exact inclusion probabilities.

        Stratified designs scan the universe with bounded reservoirs per stratum.
        'retrospective' selects all observed positive outcomes with certainty.
        'retrospective_stratified' does the same and splits ``size`` negatives evenly
        over (distance class, community relation) strata.
        """
        if design == "retrospective_stratified":
            return self._sample_retrospective_stratified(positives, size, seed)
        if size < 0 or (size == 0 and design != "retrospective"):
            raise ValueError("Sample size must be positive")
        rng = random.Random(seed)
        if design in {"distance", "community", "distance_community"}:
            counts = {}
            reservoirs = {}
            for pair in self.enumerate(positives):
                distance = distance_class(pair.distance, self.distance_cutoff)
                community = pair.same_community
                key = {"distance": distance, "community": community,
                       "distance_community": (distance, community)}[design]
                n = counts[key] = counts.get(key, 0) + 1
                reservoir = reservoirs.setdefault(key, [])
                if len(reservoir) < size:
                    reservoir.append(pair)
                else:
                    j = rng.randrange(n)
                    if j < size:
                        reservoir[j] = pair
            return sorted(
                (replace(p, inclusion_prob=len(group) / counts[key])
                 for key, group in reservoirs.items() for p in group),
                key=lambda p: (p.a, p.b),
            )
        if design not in {"uniform", "retrospective"}:
            raise ValueError(f"Unknown candidate sampling design: {design}")
        positive_ranks = self.positive_ranks(positives)
        retained = positive_ranks if design == "retrospective" else set()
        blocked = (array("Q", merge(self.blocked, sorted(retained)))
                   if retained else self.blocked)
        population = self.size - len(retained)
        k = min(size, population)
        if not k and population:
            raise ValueError("A positive-only design lacks support for negative pairs")
        # The j-th excluded rank removes one slot from the compressed index space.
        selected = {
            self.expand_slot(slot, blocked)
            for slot in rng.sample(range(population), k)
        }
        return [
            self.describe(*self.pair(rank), int(rank in positive_ranks),
                          1.0 if rank in retained else k / population)
            for rank in sorted(selected | retained)
        ]


    def _sample_retrospective_stratified(self, positives, size, seed):
        if size < 0:
            raise ValueError("Sample size must not be negative")
        rng = random.Random(seed)
        kept, counts, reservoirs = [], {}, {}
        for pair in self.enumerate(positives):
            key = (distance_class(pair.distance, self.distance_cutoff), pair.same_community)
            if pair.label:
                kept.append(replace(pair, stratum=f"positive|{key[0]}|{key[1]}"))
                continue
            n = counts[key] = counts.get(key, 0) + 1
            reservoir = reservoirs.setdefault(key, [])
            if len(reservoir) < size:
                reservoir.append(pair)
            elif (j := rng.randrange(n)) < size:
                reservoir[j] = pair
        # Even allocation; capacity left by small strata flows to the larger ones.
        remaining = size
        order = sorted(counts, key=lambda k: (counts[k], str(k)))
        for position, key in enumerate(order):
            take = min(counts[key], remaining // (len(order) - position))
            remaining -= take
            if not take:
                raise ValueError("Sample size leaves a non-empty stratum without support")
            kept.extend(
                replace(p, inclusion_prob=take / counts[key], stratum=f"negative|{key[0]}|{key[1]}")
                for p in rng.sample(reservoirs[key], take)
            )
        return sorted(kept, key=lambda p: (p.a, p.b))


def enumerate_candidate_pairs(
    ledger, feature_graph, positives, *, eligible_concepts=None,
    distance_cutoff=None, max_candidates=2_000_000,
):
    """Compatibility wrapper for callers requesting a bounded list."""
    universe = CandidateUniverse(ledger, feature_graph, eligible_concepts,
                                 distance_cutoff=distance_cutoff)
    if max_candidates is not None and universe.size > max_candidates:
        return None
    return list(universe.enumerate(positives))


def sample_candidate_pairs(
    ledger, feature_graph, positives, *, n_negatives, seed=0, eligible_concepts=None,
    distance_cutoff=None, stratified=True,
):
    """Fallback for universes too large to enumerate into a list.

    Pass the same ``eligible_concepts`` and ``distance_cutoff`` given to
    ``enumerate_candidate_pairs``. All eligible positives are kept (probability 1);
    each negative records its stratum and inclusion probability.
    """
    universe = CandidateUniverse(ledger, feature_graph, eligible_concepts,
                                 distance_cutoff=distance_cutoff)
    design = "retrospective_stratified" if stratified and n_negatives else "retrospective"
    return universe.sample(positives, n_negatives, seed=seed, design=design)
