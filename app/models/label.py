import uuid
from typing import Any, List, Optional

from pydantic import BaseModel, Field


class Label(BaseModel):
    name: str
    gloss: Optional[str] = None
    seed_note_ids: List[str] = Field(default_factory=list)
    prototype_vector: Optional[Any] = None
    source: str = "cluster"
    is_anchor: bool = False

    # Stable identity for one proposal card across streaming, consolidation and the
    # final frame. Tag names are NOT unique (the LLM can name two clusters alike), so
    # nothing that routes a user's click may key on the name.
    proposal_id: str = Field(default_factory=lambda: uuid.uuid4().hex)

    # Keeping these for UI / intermediate compatibility during categorization
    sample_notes: List[dict] = Field(default_factory=list)
    confidence: float = 0.0


class LabelVocabulary(BaseModel):
    labels: List[Label] = Field(default_factory=list)

    def add(self, label: Label):
        self.labels.append(label)

    def add_or_merge(self, label: Label) -> Label:
        target = next((item for item in self.labels if item.name == label.name), None)
        if target is None:
            self.add(label)
            return label
        if target is label:
            return target
        target_count = len(target.seed_note_ids)
        source_count = len(label.seed_note_ids)
        total = target_count + source_count
        if total:
            target.confidence = (
                target.confidence * target_count + label.confidence * source_count
            ) / total
        if source_count > target_count:
            target.sample_notes = label.sample_notes
        target.seed_note_ids = list(dict.fromkeys([*target.seed_note_ids, *label.seed_note_ids]))
        target.is_anchor = target.is_anchor or label.is_anchor
        target.prototype_vector = None
        target.source = "duplicate"
        return target

    def to_proposals(self) -> List[dict]:
        proposals = []
        for lbl in self.labels:
            proposals.append(
                {
                    "proposal_id": lbl.proposal_id,
                    "tag_name": lbl.name,
                    "note_ids": lbl.seed_note_ids,
                    "note_count": len(lbl.seed_note_ids),
                    "sample_notes": lbl.sample_notes,
                    "confidence": lbl.confidence,
                }
            )
        return proposals
