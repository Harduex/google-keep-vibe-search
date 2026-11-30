"""CLIP image processor backed by SQLite attachment bytes and vectors (RM-12)."""

from __future__ import annotations

import io
import os
import warnings
from typing import Any, BinaryIO, Dict, List, Optional, Set, Tuple, Union

# OpenAI CLIP, installed from git — see the `clip` entry in pyproject.toml.
import clip
import numpy as np
import torch
from PIL import Image, UnidentifiedImageError

from app.core.import_progress import report_import_progress
from app.core.redact import safe_exc
from app.store.sqlite import SQLiteStore
from app.store.vector_repo import SQLiteVectorStore

# Suppress warnings that might come from PIL or CLIP
warnings.filterwarnings("ignore", category=UserWarning)
warnings.filterwarnings("ignore", category=FutureWarning)

_CLIP_MODEL_ID = "clip:ViT-B/32"
_CLIP_PREPROC_VERSION = "image_v1"
_DEFAULT_CLIP_DIM = 512
_IMAGE_BATCH_SIZE = 32


def _clip_output_dim(model: Any) -> int:
    visual = getattr(model, "visual", None)
    output_dim = getattr(visual, "output_dim", None)
    if isinstance(output_dim, int) and output_dim > 0:
        return output_dim
    return _DEFAULT_CLIP_DIM


class ImageProcessor:
    """Process note images from SQLite attachment BLOBs using CLIP."""

    INDEX_NAME = "image_index"

    def __init__(
        self,
        store: Optional[SQLiteStore] = None,
        vector_store: Optional[SQLiteVectorStore] = None,
    ):
        self.device = "cuda" if torch.cuda.is_available() else "cpu"
        print(f"CLIP using device: {self.device}")

        self.model, self.preprocess = clip.load(
            "ViT-B/32", device=self.device, download_root=os.environ.get("CLIP_DOWNLOAD_ROOT")
        )
        self.store = store
        self.vector_store = vector_store
        if self.vector_store is None and self.store is not None:
            self.vector_store = SQLiteVectorStore(
                self.store,
                purpose="image",
                model_id=_CLIP_MODEL_ID,
                preprocessing_version=_CLIP_PREPROC_VERSION,
                dimension=_clip_output_dim(self.model),
            )

        # In-memory map keyed strictly by opaque attachment.id.
        self.image_embeddings: Dict[str, np.ndarray] = {}
        self.processed_image_paths: Set[str] = set()
        self.max_query_length = 75

    def process_note_images(
        self,
        notes: List[Dict[str, Any]],
        *,
        expected_generation: Optional[int] = None,
    ) -> Dict[str, np.ndarray]:
        """Load or compute CLIP embeddings from SQLite attachment bytes."""
        self.image_embeddings = {}
        self.processed_image_paths = set()
        if self.store is None:
            return self.image_embeddings

        if self.vector_store is None:
            self.vector_store = SQLiteVectorStore(
                self.store,
                purpose="image",
                model_id=_CLIP_MODEL_ID,
                preprocessing_version=_CLIP_PREPROC_VERSION,
                dimension=_clip_output_dim(self.model),
            )

        doc_ids = [str(n["id"]) for n in notes if n.get("id")]
        att_rows = self.store.list_image_attachments(doc_ids) if doc_ids else []
        aid_to_digest = {str(r["id"]): str(r["payload_digest"]) for r in att_rows}
        gen = (
            int(expected_generation)
            if expected_generation is not None
            else self.store.corpus_generation()
        )
        if self.store.corpus_generation() != gen:
            return self.image_embeddings

        cached = self.vector_store.get(aid_to_digest.values()) if aid_to_digest else {}
        missing_by_digest: Dict[str, str] = {}
        for aid, digest in aid_to_digest.items():
            if digest not in cached and digest not in missing_by_digest:
                missing_by_digest[digest] = aid

        missing = list(missing_by_digest.items())
        embedded = skipped = 0
        report_import_progress("image-embed", current=0, total=len(missing), reused=len(cached))
        try:
            if missing:
                self.vector_store.mark_index_building(self.INDEX_NAME, gen)
            for start in range(0, len(missing), _IMAGE_BATCH_SIZE):
                if self.store.corpus_generation() != gen:
                    return self.image_embeddings
                batch = missing[start : start + _IMAGE_BATCH_SIZE]
                tensors, digests = [], []
                for digest, aid in batch:
                    try:
                        raw_bytes = self.store.get_attachment_bytes(aid)
                        with Image.open(io.BytesIO(raw_bytes)) as image:
                            tensor = self.preprocess(image.convert("RGB"))
                        tensors.append(tensor)
                        digests.append(digest)
                    except (
                        UnidentifiedImageError,
                        OSError,
                        KeyError,
                        ValueError,
                        Image.DecompressionBombError,
                    ) as exc:
                        skipped += 1
                        print(f"Skipping image: {safe_exc(exc)}", flush=True)
                if tensors:
                    rows = self._encode_image_batch(tensors)
                    batch_vectors = dict(zip(digests, rows))
                    with self.store.transaction():
                        if self.store.corpus_generation() != gen:
                            return self.image_embeddings
                        self.vector_store.upsert(batch_vectors)
                    cached.update(batch_vectors)
                    embedded += len(batch_vectors)
                report_import_progress(
                    "image-embed",
                    current=start + len(batch),
                    total=len(missing),
                    saved=embedded,
                    skipped=skipped,
                )
        except Exception:
            self.vector_store.mark_index_failed(self.INDEX_NAME, gen)
            report_import_progress("image-embed-failed", saved=embedded, total=len(missing))
            raise

        published = self.vector_store.publish_index(
            self.INDEX_NAME,
            gen,
            row_count=len(aid_to_digest),
            owner_type="attachment",
            owner_to_digest={
                aid: digest for aid, digest in aid_to_digest.items() if digest in cached
            },
            replace_owners=True,
        )
        if not published:
            return self.image_embeddings

        for aid, digest in aid_to_digest.items():
            vec = cached.get(digest)
            if vec is not None:
                self.image_embeddings[aid] = vec
                self.processed_image_paths.add(aid)

        report_import_progress("image-complete", images=len(self.image_embeddings), skipped=skipped)
        return self.image_embeddings

    def search_images(self, query_text: str, threshold: float = 0.2) -> List[Tuple[str, float]]:
        """Search for images matching ``query_text``, returning ``(attachment_id, score)``."""
        if not self.image_embeddings:
            return []

        if len(query_text) > self.max_query_length:
            print(
                f"Query text truncated from {len(query_text)} to {self.max_query_length} characters"
            )
            query_text = query_text[: self.max_query_length]

        with torch.no_grad():
            text_features = self.model.encode_text(clip.tokenize([query_text]).to(self.device))
            text_features = text_features / text_features.norm(dim=-1, keepdim=True)
            text_features = text_features.cpu().numpy()

        results = []
        for attachment_id, embedding in self.image_embeddings.items():
            similarity = float(np.dot(text_features[0], embedding))
            if similarity > threshold:
                results.append((attachment_id, similarity))

        results.sort(key=lambda x: x[1], reverse=True)
        return results

    def search_with_image(
        self, image_file: Union[str, BinaryIO], threshold: float = 0.2
    ) -> List[Tuple[str, float]]:
        """Search for images similar to the uploaded query image."""
        if not self.image_embeddings:
            return []

        query_embedding = self.encode_uploaded_image(image_file)
        if query_embedding is None:
            return []

        results = []
        for attachment_id, embedding in self.image_embeddings.items():
            similarity = float(np.dot(query_embedding, embedding))
            if similarity > threshold:
                results.append((attachment_id, similarity))

        results.sort(key=lambda x: x[1], reverse=True)
        return results

    def encode_uploaded_image(self, image_file: Union[str, BinaryIO]) -> Optional[np.ndarray]:
        """Generate a normalized CLIP embedding for a path or binary file-like object."""
        try:
            with Image.open(image_file) as img:
                image = self.preprocess(img.convert("RGB"))
            return self._encode_image_batch([image])[0]
        except Exception as e:
            print(f"Error encoding uploaded image: {safe_exc(e)}")
            return None

    def _encode_image_batch(self, images: List[torch.Tensor]) -> np.ndarray:
        batch = torch.stack(images).to(self.device)
        with torch.inference_mode():
            features = self.model.encode_image(batch)
            if features.ndim != 2 or features.shape[0] != len(images):
                raise ValueError("CLIP batch output shape mismatch")
            features = features / features.norm(dim=-1, keepdim=True)
            return np.asarray(features.cpu().numpy(), dtype=np.float32)
