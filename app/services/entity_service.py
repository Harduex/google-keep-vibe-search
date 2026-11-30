"""Entity resolution service persisted in SQLite (RM-12 Task 003)."""

from __future__ import annotations

import hashlib
from typing import Any, Dict, List, Optional, Set, Tuple

import networkx as nx

from app.domain import ChangeSet, Document


class EntityService:
    """Extracts entities from notes, clusters aliases, and persists graph in SQLite."""

    ENTITY_LABELS = {"PERSON", "GPE", "ORG", "PRODUCT"}
    INDEX_NAME = "entity_index"

    def __init__(
        self,
        notes: Optional[List[Dict[str, Any]]] = None,
        *,
        sqlite_store=None,
        documents: Optional[List[Document]] = None,
        expected_generation: Optional[int] = None,
    ):
        import spacy

        try:
            self.nlp = spacy.load("en_core_web_sm")
        except OSError:
            print("[entity] Downloading spaCy model 'en_core_web_sm'...")
            spacy.cli.download("en_core_web_sm")
            self.nlp = spacy.load("en_core_web_sm")

        self.entity_index: Dict[str, Set[str]] = {}
        self.alias_map: Dict[str, str] = {}
        self.canonical_labels: Dict[str, str] = {}
        self.sqlite_store = sqlite_store

        if self.sqlite_store is not None:
            if expected_generation is not None and self.sqlite_store.corpus_generation() != int(
                expected_generation
            ):
                return
            if self._try_load_from_sqlite():
                print(
                    f"[entities] Loaded entity index from SQLite ({len(self.entity_index)} entities)"
                )
                return
            if documents is not None:
                self.build(
                    documents,
                    sqlite_store=self.sqlite_store,
                    expected_generation=expected_generation,
                )
                return
            if notes is not None:
                gen = self.sqlite_store.corpus_generation()
                raw_entities = self._extract_entities(notes)
                self._cluster_entities(raw_entities)
                self.sqlite_store.publish_entity_index(
                    gen,
                    self.entity_index,
                    self.alias_map,
                    self.canonical_labels,
                    content_hash=self._index_hash(),
                    index_name=self.INDEX_NAME,
                )
                return
        elif notes is not None:
            raw_entities = self._extract_entities(notes)
            self._cluster_entities(raw_entities)
            print(
                f"[entities] Built entity index: {len(self.entity_index)} entities from {len(notes)} notes"
            )

    def _try_load_from_sqlite(self) -> bool:
        if self.sqlite_store is None:
            return False
        state = self.sqlite_store.get_index_state(self.INDEX_NAME)
        if state is None or state.get("status") != "ready":
            return False
        if int(state.get("corpus_generation", -1)) != self.sqlite_store.corpus_generation():
            return False
        self.entity_index, self.alias_map, self.canonical_labels = (
            self.sqlite_store.load_entity_index()
        )
        return True

    def _index_hash(self) -> str:
        return hashlib.blake2s(
            "\n".join(sorted(self.entity_index.keys())).encode("utf-8"),
            digest_size=16,
        ).hexdigest()

    # ------------------------------------------------------------------ #
    # Store-backed incremental interface (build / apply)
    # ------------------------------------------------------------------ #

    def build(
        self,
        documents: List[Document],
        sqlite_store=None,
        *,
        expected_generation: Optional[int] = None,
    ) -> bool:
        """Rebuild or load entity index from SQLite with generation check."""
        if sqlite_store is not None:
            self.sqlite_store = sqlite_store

        gen = (
            expected_generation
            if expected_generation is not None
            else (self.sqlite_store.corpus_generation() if self.sqlite_store is not None else None)
        )
        if self.sqlite_store is not None:
            if gen is not None and self.sqlite_store.corpus_generation() != int(gen):
                return False
            if expected_generation is None and self._try_load_from_sqlite():
                return True
            if gen is not None:
                self.sqlite_store.set_index_state(
                    self.INDEX_NAME,
                    corpus_generation=int(gen),
                    status="building",
                )

        notes = [_doc_to_note_dict(d) for d in documents]
        self.entity_index = {}
        self.alias_map = {}
        self.canonical_labels = {}
        try:
            raw_entities = self._extract_entities(notes)
            self._cluster_entities(raw_entities)
        except Exception:
            if self.sqlite_store is not None and gen is not None:
                with self.sqlite_store.transaction():
                    existing = self.sqlite_store.get_index_state(self.INDEX_NAME)
                    if not (
                        existing is not None
                        and existing.get("status") == "ready"
                        and int(existing.get("corpus_generation", 0)) > int(gen)
                    ):
                        self.sqlite_store.set_index_state(
                            self.INDEX_NAME,
                            corpus_generation=int(gen),
                            status="failed",
                        )
            raise

        if self.sqlite_store is not None and gen is not None:
            return self.sqlite_store.publish_entity_index(
                int(gen),
                self.entity_index,
                self.alias_map,
                self.canonical_labels,
                content_hash=self._index_hash(),
                index_name=self.INDEX_NAME,
            )
        return True

    def apply(
        self,
        change_set: ChangeSet,
        sqlite_store=None,
        *,
        expected_generation: Optional[int] = None,
    ) -> bool:
        """Incremental update: extract entities only from ``added ∪ updated``."""
        if sqlite_store is not None:
            self.sqlite_store = sqlite_store

        gen = (
            expected_generation
            if expected_generation is not None
            else (self.sqlite_store.corpus_generation() if self.sqlite_store is not None else None)
        )
        if self.sqlite_store is not None and gen is not None:
            if self.sqlite_store.corpus_generation() != int(gen):
                return False

        for doc in change_set.removed:
            self._purge_doc_id(doc.id)
        for doc in change_set.updated:
            self._purge_doc_id(doc.id)

        changed = list(change_set.added) + list(change_set.updated)
        if changed:
            notes = [_doc_to_note_dict(d) for d in changed]
            raw = self._extract_entities(notes)
            self._merge_entities(raw)

        if self.sqlite_store is not None and gen is not None:
            return self.sqlite_store.publish_entity_index(
                int(gen),
                self.entity_index,
                self.alias_map,
                self.canonical_labels,
                content_hash=self._index_hash(),
                index_name=self.INDEX_NAME,
            )
        return True

    def _purge_doc_id(self, doc_id: str) -> None:
        if not doc_id:
            return
        removed_canonicals = False
        for canonical in list(self.entity_index.keys()):
            ids = self.entity_index[canonical]
            if doc_id in ids:
                ids.discard(doc_id)
                if not ids:
                    del self.entity_index[canonical]
                    removed_canonicals = True
        if removed_canonicals:
            self.alias_map = {
                surface: canon
                for surface, canon in self.alias_map.items()
                if canon in self.entity_index
            }
            if hasattr(self, "canonical_labels"):
                self.canonical_labels = {
                    canon: label
                    for canon, label in self.canonical_labels.items()
                    if canon in self.entity_index
                }

    def _merge_entities(self, raw_entities: Dict[str, List[Tuple[str, str]]]) -> None:
        import jellyfish

        mention_notes: Dict[str, Dict[str, Set[str]]] = {}
        for note_id, entities in raw_entities.items():
            for surface, label in entities:
                mention_notes.setdefault(label, {}).setdefault(surface, set()).add(note_id)

        existing_by_label: Dict[str, List[str]] = {}
        for surface, canonical in self.alias_map.items():
            label = self._canonical_label(canonical)
            existing_by_label.setdefault(label, []).append(surface)

        for label, surfaces_dict in mention_notes.items():
            for surface, note_ids in surfaces_dict.items():
                key = surface.lower()
                canonical = self.alias_map.get(key)
                if canonical is None:
                    bucket = existing_by_label.get(label, [])
                    for other in bucket:
                        if (
                            jellyfish.jaro_winkler_similarity(surface.lower(), other.lower())
                            >= 0.75
                        ):
                            canonical = self.alias_map[other.lower()]
                            break
                    if canonical is None:
                        canonical = surface
                        self.canonical_labels[canonical] = label
                    self.alias_map[key] = canonical
                    existing_by_label.setdefault(label, []).append(surface)
                self.entity_index.setdefault(canonical, set()).update(note_ids)

    def _canonical_label(self, canonical: str) -> str:
        cached = getattr(self, "canonical_labels", {}).get(canonical)
        if cached:
            return cached
        doc = self.nlp(canonical)
        for ent in doc.ents:
            if ent.label_ in self.ENTITY_LABELS:
                return ent.label_
        return ""

    def _extract_entities(self, notes: List[Dict[str, Any]]) -> Dict[str, List[Tuple[str, str]]]:
        results: Dict[str, List[Tuple[str, str]]] = {}
        total = len(notes)
        for i, note in enumerate(notes):
            if total and i % 500 == 0:
                print(f"  [entity] Processing notes: {i}/{total} ({i * 100 // total}%)")
            text = (note.get("title", "") + " " + note.get("content", ""))[:5000]
            doc = self.nlp(text)
            entities = [
                (ent.text, ent.label_) for ent in doc.ents if ent.label_ in self.ENTITY_LABELS
            ]
            if entities:
                results[note.get("id", "")] = entities
        print(f"  [entity] Processing notes: {total}/{total} (100%)")
        return results

    def _cluster_entities(self, raw_entities: Dict[str, List[Tuple[str, str]]]):
        import jellyfish

        if not hasattr(self, "canonical_labels"):
            self.canonical_labels = {}

        mention_notes: Dict[str, Dict[str, Set[str]]] = {}
        for note_id, entities in raw_entities.items():
            for surface, label in entities:
                mention_notes.setdefault(label, {}).setdefault(surface, set()).add(note_id)

        for label, surfaces_dict in mention_notes.items():
            surfaces = list(surfaces_dict.keys())
            if len(surfaces) <= 1:
                for surface, note_ids in surfaces_dict.items():
                    canonical = surface
                    self.entity_index[canonical] = note_ids
                    self.alias_map[surface.lower()] = canonical
                    self.canonical_labels[canonical] = label
                continue

            blocks: Dict[str, List[str]] = {}
            for s in surfaces:
                prefix = s.lower()[:3]
                blocks.setdefault(prefix, []).append(s)

            graph = nx.Graph()
            graph.add_nodes_from(surfaces)

            for block_surfaces in blocks.values():
                for i in range(len(block_surfaces)):
                    for j in range(i + 1, len(block_surfaces)):
                        a, b = block_surfaces[i], block_surfaces[j]
                        score = jellyfish.jaro_winkler_similarity(a.lower(), b.lower())
                        if score >= 0.75:
                            graph.add_edge(a, b)

            for component in nx.connected_components(graph):
                sorted_by_freq = sorted(
                    component,
                    key=lambda s: len(surfaces_dict[s]),
                    reverse=True,
                )
                canonical = sorted_by_freq[0]
                all_note_ids: Set[str] = set()
                for surface in component:
                    all_note_ids.update(surfaces_dict[surface])
                    self.alias_map[surface.lower()] = canonical
                self.entity_index[canonical] = all_note_ids
                self.canonical_labels[canonical] = label

    def extract_from_query(self, query: str) -> List[str]:
        doc = self.nlp(query)
        canonicals = []
        for ent in doc.ents:
            if ent.label_ in self.ENTITY_LABELS:
                canonical = self.alias_map.get(ent.text.lower())
                if canonical:
                    canonicals.append(canonical)
        return canonicals

    def find_notes(self, canonical_entities: List[str]) -> Set[str]:
        result: Set[str] = set()
        for canonical in canonical_entities:
            if canonical in self.entity_index:
                result.update(self.entity_index[canonical])
        return result

    def get_entity_signal(self, query: str) -> List[Tuple[str, float]]:
        canonicals = self.extract_from_query(query)
        if not canonicals:
            return []
        note_ids = self.find_notes(canonicals)
        return [(nid, 1.0) for nid in note_ids]


def _doc_to_note_dict(doc: Document) -> Dict[str, Any]:
    return {
        "id": doc.id,
        "title": doc.title or "",
        "content": doc.body or "",
    }
