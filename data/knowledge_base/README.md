# Knowledge-base architecture plan

`rag/cards/` is the source of compact migration rules. The first local
knowledge-base implementation is in `src/rag/knowledge_base.py`, with commands
in `scripts/build_knowledge_base.py` and `scripts/search_knowledge_base.py`.
It reads verified cards, creates Gemini embeddings, and stores card text and
metadata in a persistent Chroma collection. The local database is generated
state and must not be committed. It will be created after Chroma is installed
and a Gemini API key is set in the ignored `.env` file.

The first index includes verified cards only. `rc-001` is skipped because it
still contains `UNVERIFIED` notes. The index stores the card's guidance text,
topic/version labels, and official source links; it does not download or copy
whole webpages.

## Build and search

From the repository root, with the virtual environment active:

```powershell
python -m pip install -r requirements.txt
Copy-Item .env.example .env  # only if .env does not already exist
```

Put your Gemini key in `.env` on the `GOOGLE_API_KEY=` line. The key is used
only to request embeddings and is not printed or written to the Chroma records.
Then create/update the local index and search it:

```powershell
python -m scripts.build_knowledge_base
python -m scripts.search_knowledge_base "JAXB classes missing on Java 17"
```

The first command reuses card IDs, so rerunning it updates existing records
instead of creating duplicates. `GEMINI_EMBEDDING_MODEL` defaults to
`gemini-embedding-001`; use a new database directory if you later change the
embedding model. Retrieved matches show the card text and its source URLs.

## Sources and ingest

1. Admit only primary sources for migration guidance: OpenJDK JEPs, Java SE/JDK
   migration guides, official Apache Maven plugin documentation, and team
   cards whose claims and cited sources have been checked. Keep academic
   related-work references in the paper audit; do not mix them into the
   migration-guidance collection unless the team separately justifies them.
2. Keep a source manifest with a stable `source_id`, canonical URL, title,
   source type, publication/update date when available, collection date, and
   content hash. Save cleaned extracts only when redistribution is permitted;
   otherwise store the URL and the exact section/anchor locator.
3. Normalize HTML/PDF text without removing headings, code, version numbers,
   warnings, or links. Split long pages on heading boundaries into roughly
   400–700-token chunks with 60–100 tokens of overlap. Keep code examples with
   the section that explains them. Keep each short verified YAML card atomic;
   split a long card only at field boundaries and retain its `card_id`.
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
`chunk_index`, and `content_sha256`. Keep embedding configuration in a separate
collection manifest: provider, model, task type, vector dimension, and build
timestamp. Do not mix vectors from different models or dimensions in one
collection; rebuild the collection when embedding spaces change.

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
    "chunker_version": "heading-700-overlap-80-v1"
  }
}
```

## Embeddings and storage

- Prototype with Google's stable `gemini-embedding-001` text embedding model.
  Embed source chunks as `RETRIEVAL_DOCUMENT` and user/error queries as
  `RETRIEVAL_QUERY`. Keep the model and dimension identical for document and
  query vectors. The model has a 2,048-token input limit and supports 128–3,072
  output dimensions; the final dimension remains a team decision to measure.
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

- [Gemini embeddings](https://ai.google.dev/gemini-api/docs/embeddings)
- [Chroma adding data and metadata](https://docs.trychroma.com/docs/collections/add-data)
- [Chroma clients and persistent storage](https://docs.trychroma.com/docs/run-chroma/clients)
