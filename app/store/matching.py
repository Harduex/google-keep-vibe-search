"""Pure, conservative matching of replacement snapshots within one source."""

from dataclasses import dataclass, replace

from app.domain import Document, content_hash, stable_id


@dataclass(frozen=True)
class AmbiguousMatch:
    incoming: Document
    candidate_doc_ids: tuple[str, ...]
    reason: str


@dataclass(frozen=True)
class MatchPlan:
    documents: list[Document]
    ambiguous: list[AmbiguousMatch]
    protected_ids: frozenset[str]


def _unique_assignments(edges):
    """Return forced assignments only for wholly resolved candidate components."""
    pending = {index: set(ids) for index, ids in edges.items() if ids}
    assignments = {}
    while pending:
        seed = next(iter(pending))
        component, targets = {seed}, set(pending[seed])
        while True:
            adjacent = {i for i, ids in pending.items() if ids & targets}
            expanded = targets | set().union(*(pending[i] for i in adjacent))
            if adjacent <= component and expanded == targets:
                break
            component |= adjacent
            targets = expanded
        remaining = {i: set(pending[i]) for i in component}
        resolved = {}
        while remaining:
            singletons = {}
            for i, ids in remaining.items():
                if len(ids) == 1:
                    singletons.setdefault(next(iter(ids)), []).append(i)
            forced = {
                indices[0]: target for target, indices in singletons.items() if len(indices) == 1
            }
            if not forced:
                break
            resolved.update(forced)
            used = set(forced.values())
            remaining = {i: ids - used for i, ids in remaining.items() if i not in forced}
            if any(not ids for ids in remaining.values()):
                break
        if not remaining:
            assignments.update(resolved)
        for i in component:
            pending.pop(i)
    return assignments


def match_replacement(incoming, existing, *, markdown=False, observations=None):
    """Resolve verified identifiers, corroborated anchors and unique bijections.

    Filename and content edges remain competing evidence when creation times
    collide. A timestamp alone never proves a renamed, edited note's identity.
    """
    observations = observations or {}
    edges, suspects, anchors, native_edges = {}, {}, {}, {}
    missing_time_suspects = {}
    for i, doc in enumerate(incoming):
        edges[i], suspects[i], anchors[i], native_edges[i] = set(), set(), set(), set()
        missing_time_suspects[i] = set()
        for old in existing:
            if old.source_key != doc.source_key:
                continue
            filename = doc.external_id == old.external_id or doc.external_id in observations.get(
                old.id, ()
            )
            if doc.source_native_id and doc.source_native_id == old.source_native_id:
                native_edges[i].add(old.id)
                continue
            if markdown:
                if filename:
                    anchors[i].add(old.id)
                    edges[i].add(old.id)
                continue
            same_time = doc.created_usec is not None and doc.created_usec == old.created_usec
            time_conflict = (
                doc.created_usec is not None and old.created_usec is not None and not same_time
            )
            native_conflict = (
                doc.source_native_id
                and old.source_native_id
                and doc.source_native_id != old.source_native_id
            )
            same_text = doc.content_hash == old.content_hash
            if native_conflict:
                if filename:
                    suspects[i].add(old.id)
                continue
            if filename and same_text and not time_conflict:
                anchors[i].add(old.id)
                edges[i].add(old.id)
            elif (filename and same_time) or (same_time and same_text):
                edges[i].add(old.id)
            elif filename or same_time or (same_text and not time_conflict):
                suspects[i].add(old.id)
            elif (doc.created_usec is None or old.created_usec is None) and old.deleted_at is None:
                missing_time_suspects[i].add(old.id)
    matched = _unique_assignments(native_edges)
    native_indices = {i for i, ids in native_edges.items() if ids}
    claimed = set().union(*native_edges.values()) if native_edges else set()
    anchor_edges = {i: ids - claimed for i, ids in anchors.items() if i not in native_indices}
    anchor_matches = _unique_assignments(anchor_edges)
    matched.update(anchor_matches)
    claimed.update(anchor_matches.values())
    remaining = {
        i: ids - claimed for i, ids in edges.items() if i not in matched and i not in native_indices
    }
    strong_matches = set(matched)
    matched.update(_unique_assignments(remaining))
    while True:
        unresolved_targets = set().union(
            *(
                native_edges[i] | edges[i] | suspects[i]
                for i in range(len(incoming))
                if i not in matched
            )
        )
        blocked = {
            i
            for i, target in matched.items()
            if i not in strong_matches and target in unresolved_targets
        }
        if not blocked:
            break
        for i in blocked:
            matched.pop(i)
    documents, ambiguous, protected = [], [], set()
    occupied = {doc.id for doc in existing}
    matched_targets = set(matched.values())
    for i, doc in enumerate(incoming):
        if i in matched:
            documents.append(replace(doc, id=matched[i]))
            continue
        candidates = (
            native_edges[i] | edges[i] | suspects[i] | (missing_time_suspects[i] - matched_targets)
        )
        if candidates:
            protected.update(candidates)
            ambiguous.append(
                AmbiguousMatch(
                    doc, tuple(sorted(candidates)), "insufficient-or-conflicting-evidence"
                )
            )
        else:
            identity = doc.id
            if identity in occupied:
                identity = stable_id(
                    doc.source_key,
                    doc.external_id + ":" + content_hash(str(doc.created_usec), doc.content_hash),
                )
            occupied.add(identity)
            documents.append(replace(doc, id=identity))
    return MatchPlan(documents, ambiguous, frozenset(protected))
