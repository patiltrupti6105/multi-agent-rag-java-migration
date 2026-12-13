# Knowledge-base architecture plan

`rag/cards/` contains compact migration rules. `rag/documents/sources.yaml`
lists official source pages. The builder fetches those pages, extracts readable
paragraphs and headings, splits long sections into overlapping chunks, and
indexes those chunks alongside verified cards. The local Hugging Face model
`BAAI/bge-small-en-v1.5` creates embeddings for both kinds of text; Chroma
stores the text, vectors, and metadata.

The downloaded pages are read during each build and are not saved as raw files
in Git. Chroma's generated local database is stored under
`data/knowledge_base/chroma/` and must not be committed. `rc-001` is still
skipped because it contains `UNVERIFIED` notes. Internet access is needed to
fetch the official pages and download the Hugging Face model on first use.
Embedding itself runs locally and does not use the Gemini API key.

## Build and search

From the repository root, with the virtual environment active:

```powershell
python -m pip install -r requirements.txt
Copy-Item .env.example .env  # only if .env does not already exist
```

Set the `HF_EMBEDDING_MODEL`, `HF_EMBEDDING_REVISION`, and
`HF_EMBEDDING_DEVICE` values in `.env` if the defaults should change. The
default is `BAAI/bge-small-en-v1.5` on CPU. The first build downloads model
weights from Hugging Face; subsequent runs use the local model cache. Building
fetches official pages and calculates embeddings locally. `GOOGLE_API_KEY` is
still used by Gemini migration agents, but is not needed to build or query the
knowledge base. Then create/update the local index and search it:

```powershell
python -m scripts.build_knowledge_base
python -m scripts.search_knowledge_base "JAXB classes missing on Java 17"
```

The builder uses stable card IDs and content-based document IDs. It replaces
old official-document chunks when rebuilding, so a changed webpage does not
leave stale copies behind. Document sections are split with the configured
model tokenizer into chunks of at most 400 tokens with 50-token overlap. The
model produces 384-dimensional normalized vectors, and Chroma uses cosine
distance. The query path adds BGE's retrieval instruction; document text is
not prefixed. The collection records the provider, model, resolved Hub commit
when available, and vector dimension. For repeatable rebuilds, set
`HF_EMBEDDING_REVISION` to a model commit SHA. Never mix vectors from different models or revisions;
use a new `CHROMA_DB_DIR` and rebuild the full index when changing them.
Search results show retrieved text, its section, and source URL.

## Sources and ingest

1. Admit only primary sources for migration guidance: OpenJDK JEPs, Java SE/JDK
   migration guides, official Apache Maven plugin documentation, and team
   cards whose claims and cited sources have been checked. Keep academic
   related-work references in the paper audit; do not mix them into the
   migration-guidance collection unless the team separately justifies them.
2. Keep stable source IDs, canonical URLs, titles, topic tags, JDK ranges, and
   verification dates in `rag/documents/sources.yaml`.
3. The current HTML reader preserves headings and readable paragraphs/list
   items, then makes heading-labelled chunks of up to 400 BGE tokenizer tokens
   with 50 tokens of overlap. Keep code examples with the section that explains
   them. Keep each short verified YAML card atomic.
4. Exclude draft or `UNVERIFIED` claims from retrieval. A source update or
   content hash change triggers review and re-indexing of affected chunks.

## Chunk record and metadata

Store the chunk text as Chroma's `document`, its vector as the embedding, and
the following flat metadata. Metadata values use Chroma-supported scalar or
homogeneous array types; omit unknown optional fields rather than storing
`null` or nested objects.

| Field | Type | Purpose |
| --- | --- | --- |
| `schema_version` | string | Metadata schema revision |
| `source_id` | string | Stable key for the source manifest |
| `source_type` | string | `official_doc` or `verified_card` |
| `source_url` | string | Canonical source URL |
| `source_title` | string | Human-readable title |
| `locator` | string | Heading, JEP number, page, or YAML field range |
| `chunk_index` | integer | Chunk order within the source |
| `chunk_kind` | string | `rule`, `symptom`, `cause`, `fix`, `example`, or `documentation` |
| `card_id` | string, optional | Related rule-card ID, such as `rc-003` |
| `tags` | string array | Topic labels for filtered retrieval |
| `jdk_from`, `jdk_to` | integer, optional | JDK range when the claim is version-specific |
| `claim_status` | string | Only `verified` chunks enter the retrieval collection |
| `verified_on` | string | ISO date of source/claim review |
| `content_sha256` | string | Detects changed text and supports deterministic IDs |
| `chunker_version` | string | Makes chunking changes auditable |

Use a deterministic Chroma ID derived from `source_id`, `locator`,
`chunk_index`, and `content_sha256`. Chroma collection metadata records provider,
model, resolved revision, vector dimension, and distance metric. Do not mix
vectors from different models, revisions, or dimensions in one collection;
rebuild the collection when embedding spaces change.

Example Chroma record (the ID is separate from flat metadata):

```json
{
  "id": "jep-403:description:0:<content-sha256>",
  "document": "JEP 403 migration guidance text for this chunk...",
  "metadata": {
    "schema_version": "1",
    "source_id": "jep-403",
    "source_type": "official_doc",
    "source_url": "https://openjdk.org/jeps/403",
    "source_title": "JEP 403: Strongly Encapsulate JDK Internals",
    "locator": "Description",
    "chunk_index": 0,
    "chunk_kind": "documentation",
    "tags": ["jdk-17", "reflection", "encapsulation"],
    "jdk_from": 17,
    "jdk_to": 17,
    "claim_status": "verified",
    "verified_on": "2026-12-04",
    "content_sha256": "<content-sha256>",
    "chunker_version": "bge-wordpiece-400-overlap-50-v1"
  }
}
```

## Embeddings and storage

- Use `BAAI/bge-small-en-v1.5` through Sentence Transformers for local English
  text retrieval. It produces normalized 384-dimensional vectors. BGE recommends
  a retrieval instruction for short queries and no instruction for passages.
  The model supports up to 512 tokens, so the chunker caps document text at 400
  tokens to leave room for special tokens and metadata labels.
- Use Chroma's local `PersistentClient` at
  `data/knowledge_base/chroma/` for the initial single-machine prototype.
  Only the source manifest and reviewed source material belong in Git; the
  vector store is reproducible generated state.
- Query with semantic similarity first, optionally filter by `claim_status`,
  JDK range, source type, and tags. Return the top few chunks with card/source
  IDs and provenance alongside the text supplied to the LLM.

## Retrieval evaluation

Before tuning prompts, create a small reviewed query set from real migration
symptoms and project scan findings. Label relevant card/source IDs, then report
Recall@k and MRR (or nDCG if graded relevance is used) for fixed values of k.
Record the query, expected IDs, returned IDs, rank, score, embedding model, and
index version. Add no synthetic success claims; retrieval quality is pending
until this evaluation is run.

## Primary implementation references

- [BGE small English v1.5 model card](https://huggingface.co/BAAI/bge-small-en-v1.5)
- [Sentence Transformers retrieval usage](https://www.sbert.net/docs/sentence_transformer/usage/usage.html)
- [Chroma adding data and metadata](https://docs.trychroma.com/docs/collections/add-data)
- [Chroma clients and persistent storage](https://docs.trychroma.com/docs/run-chroma/clients)
