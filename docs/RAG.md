# RAG building blocks in llama.cpp

> The shipped local knowledge base — extraction, chunking, embedding, FTS + vector retrieval,
> reranking, citations and failure recovery — is documented in
> [`KNOWLEDGE_BASE.md`](KNOWLEDGE_BASE.md). This page only names the upstream pieces it builds on.

llama.cpp has no single “enable RAG” switch. The launcher's knowledge base composes these
server-side capabilities of the selected build:

| Building block | Upstream capability | Used here for |
| --- | --- | --- |
| Embeddings | embeddings endpoint with a dedicated embedding model | indexing chunks and query vectors |
| Reranking | rerank endpoint with a reranker model | optional second-stage ordering of retrieved candidates |
| Prompt caching | prompt/reuse cache flags | cheaper repeated system prompts and retrieved chunks |
| Tool ecosystem | server-side tools / MCP parameters | other Chat/Agent features, not the knowledge base itself |

Which flags and values a build accepts is answered by that build's own `--help` and the
selected model's GGUF metadata — never by a hardcoded flag list. The parameter editor renders
that capability result. Contract details for the integration package and gateway live in
[`LLAMA_CPP_INTEGRATION.md`](LLAMA_CPP_INTEGRATION.md); Agent/MCP security is in
[`AGENT_WORKBENCH.md`](AGENT_WORKBENCH.md) and [`SECURITY_MODEL.md`](SECURITY_MODEL.md).

## Boundaries worth remembering

- The knowledge base is a local feature of LunarShroud, not an engine-level preset/mode.
- Chunking is deterministic (paragraph/line alignment, overlap, heading/page metadata), not a
  semantic model pass; see the measurements and limits in `KNOWLEDGE_BASE.md`.
- There are no tuning presets or VRAM tiers; per-model remembered settings replace presets.
- Embedding/rerank models are chosen from local files; the optional downloader does not choose
  models for you. Outbound network calls follow [`OFFLINE.md`](OFFLINE.md).
