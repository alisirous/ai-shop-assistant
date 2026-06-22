"""RAG layer: load the catalog and policies into ChromaDB and retrieve.

This is the "knowledge" half of the agent. It builds a local vector index over
two kinds of documents:

  - one document per product (name + category + specs + price + stock), and
  - one document per policy file in data/policies/.

Embeddings use ChromaDB's built-in MiniLM model (all-MiniLM-L6-v2), which runs
locally via onnxruntime. The model is downloaded once on first use and then
cached, so the first build needs an internet connection but later runs do not.

Typical usage:
    from app.rag import build_index, retrieve
    build_index()                 # run once after seeding (or to rebuild)
    hits = retrieve("headphones for running")

Run a standalone test (rebuilds the index, then runs a few sample queries):
    python -m app.rag
"""

from __future__ import annotations

import chromadb

from app.catalog import get_backend
from app.config import CHROMA_DIR, DATA_DIR

# Single named collection holds both products and policies. A "type" field in
# each document's metadata distinguishes them so callers can tell them apart.
COLLECTION_NAME = "voltshop"


def _get_client() -> chromadb.ClientAPI:
    """Open (or create) the on-disk ChromaDB store under data/chroma/."""
    return chromadb.PersistentClient(path=str(CHROMA_DIR))


def _product_documents() -> tuple[list[str], list[str], list[dict]]:
    """Build the per-product documents to embed.

    Returns three parallel lists (ids, documents, metadatas) in the shape
    ChromaDB's `add` expects.
    """
    ids: list[str] = []
    documents: list[str] = []
    metadatas: list[dict] = []

    # Source the catalog from whichever backend is active (SQLite or Sheets),
    # so re-running the indexer picks up live edits to a Google Sheet.
    for row in get_backend().get_products():
        # The embedded text reads like a short product description so that
        # natural questions ("good for running", "noise cancelling") match it.
        # Deliberately NO price or stock here: those are volatile and are read
        # live via check_stock, so the index can never serve a stale number.
        document = f"{row['name']} ({row['category']}). {row['specs']}"
        ids.append(f"product:{row['sku']}")
        documents.append(document)
        metadatas.append(
            {
                "type": "product",
                "sku": row["sku"],
                "name": row["name"],
                "category": row["category"],
            }
        )

    return ids, documents, metadatas


def _policy_documents() -> tuple[list[str], list[str], list[dict]]:
    """Build one document per policy file in data/policies/."""
    ids: list[str] = []
    documents: list[str] = []
    metadatas: list[dict] = []

    policies_dir = DATA_DIR / "policies"
    if not policies_dir.exists():
        return ids, documents, metadatas

    for path in sorted(policies_dir.glob("*.txt")):
        name = path.stem  # e.g. "returns", "shipping"
        ids.append(f"policy:{name}")
        documents.append(path.read_text(encoding="utf-8"))
        metadatas.append({"type": "policy", "name": name})

    return ids, documents, metadatas


def build_index() -> int:
    """Build (or rebuild) the vector index from SQLite + policy files.

    Drops any existing collection first so this is safe to re-run after the
    catalog or policies change. Returns the number of documents indexed.
    """
    client = _get_client()

    # Start clean: delete the collection if it already exists, then recreate.
    try:
        client.delete_collection(COLLECTION_NAME)
    except Exception:
        # Collection did not exist yet - nothing to delete.
        pass

    collection = client.create_collection(COLLECTION_NAME)

    ids: list[str] = []
    documents: list[str] = []
    metadatas: list[dict] = []
    for build in (_product_documents, _policy_documents):
        part_ids, part_docs, part_meta = build()
        ids.extend(part_ids)
        documents.extend(part_docs)
        metadatas.extend(part_meta)

    if ids:
        collection.add(ids=ids, documents=documents, metadatas=metadatas)

    return len(ids)


def ensure_index() -> int:
    """Make sure the index exists, building it once if needed.

    Returns the number of documents in the collection. The agent calls this on
    startup so a fresh checkout works without a separate `python -m app.rag`
    step.
    """
    client = _get_client()
    try:
        collection = client.get_collection(COLLECTION_NAME)
        count = collection.count()
        if count > 0:
            return count
    except Exception:
        pass  # Collection missing or empty - build it below.
    return build_index()


def retrieve(query: str, k: int = 4) -> list[dict]:
    """Return the top-k documents most relevant to `query`.

    Each result is a dict with: text, metadata, and distance (lower = closer).
    Raises a clear error if the index has not been built yet.
    """
    client = _get_client()
    try:
        collection = client.get_collection(COLLECTION_NAME)
    except Exception as exc:
        raise RuntimeError(
            "The RAG index does not exist yet. Run `python -m app.rag` "
            "(or call build_index()) after seeding the database."
        ) from exc

    result = collection.query(query_texts=[query], n_results=k)

    # ChromaDB returns parallel lists wrapped in an outer list (one per query).
    documents = result["documents"][0]
    metadatas = result["metadatas"][0]
    distances = result["distances"][0]

    return [
        {"text": doc, "metadata": meta, "distance": dist}
        for doc, meta, dist in zip(documents, metadatas, distances)
    ]


def _run_demo() -> None:
    """Rebuild the index and print results for a few sample queries."""
    count = build_index()
    print(f"Indexed {count} documents into '{COLLECTION_NAME}'.\n")

    sample_queries = [
        "which headphones are good for running?",
        "does the X100 have noise cancelling?",
        "what is your return policy?",
        "I need a lightweight laptop for travel",
    ]

    for query in sample_queries:
        print(f"QUERY: {query}")
        for hit in retrieve(query, k=2):
            meta = hit["metadata"]
            label = meta.get("name") or meta.get("sku") or "?"
            snippet = hit["text"].replace("\n", " ").strip()
            if len(snippet) > 90:
                snippet = snippet[:90] + "..."
            print(
                f"  [{meta['type']:7}] {label:10} "
                f"(distance={hit['distance']:.3f})  {snippet}"
            )
        print()


if __name__ == "__main__":
    _run_demo()
