# Scientific Knowledge Curation & Semantic Search — Technical Spec

Nov 22, 2026 · @Shawn

This is a draft (v0.1) spec for a platform that turns published articles and public scientific databases into curated, searchable knowledge. It is written so product managers, scientists and engineers can review the same document.

**How to read it**

- **Product and science reviewers:** read the Executive summary, Goals, Key concepts, Architecture overview, Query flow walkthrough, Curation workflow, and Rollout and risks. Every technical section opens with a plain-language explanation of what it does and why it matters.
- **Engineering reviewers:** read everything, including the Appendix, which holds reference configurations.
- **Decisions for review** are collected in the last main section. Each one lists options and a recommended default.

**Assumed environment:** AWS (S3, Glue, Step Functions, Bedrock, OpenSearch, Redshift, Neptune). The design works on other stacks, but service names here are AWS.

## Executive summary

We will build a pipeline that reads scientific literature and public databases, extracts facts such as "compound X inhibits target Y with IC50 Z", links every fact to its exact source sentence, and makes it all searchable by meaning and by precise criteria.

**The problem.** Relevant evidence for a target or compound is scattered across millions of papers, patents and databases. Scientists find it with keyword searches and manual reading. That is slow, misses findings described in different words, and leaves no reusable record.

**The solution in one paragraph.** Documents are collected and stored unchanged. Text and tables are parsed, and every mention of a gene, compound, disease or assay is mapped to a standard ID. Facts are extracted as structured records, each with its source and a confidence score. Curators review the important or uncertain ones. The results go into three complementary stores: a search index (for finding passages), a knowledge graph (for connecting facts) and an analytical database (for filtering and comparing numbers).

**Why three search techniques.** Keyword search catches exact identifiers like "AMG 510". Meaning-based search (embeddings) catches the same idea in different words. Standard vocabularies (ontologies) guarantee that "sotorasib", "AMG 510" and "Lumakras" are treated as one drug, and that a search for lung cancer includes its subtypes. Each covers a gap in the others.

**Expected outcomes**

- Questions that take days of literature review can be answered in minutes, with citations to the source sentences.
- A growing, reusable, curated knowledge base, not one-off searches.
- Trust by design: every answer traces back to its source, and verified facts are visibly marked apart from machine-extracted ones.

**Proposed first step:** a 10–12 week pilot on 2–3 priority targets using open-access literature plus ChEMBL (see Phased rollout).

## Goals, non-goals, users and success metrics

The platform succeeds if scientists trust its answers enough to use them in project decisions. Every goal below serves that.

**Goals**

1. Collect priority literature and database content continuously, with licensing tracked per document.
2. Extract entities and facts (assertions) with sentence-level provenance and confidence scores.
3. Normalize every entity to a standard ID so that synonyms, codes and spellings collapse to one record.
4. Support natural-language search, structured queries and agent/tool access over the same curated data.
5. Give curators an efficient review workflow, and feed their corrections back to improve extraction.

**Non-goals (for this phase)**

- Replacing internal ELN, LIMS or assay data systems. Integration with internal data is a later phase.
- Fully automated, unreviewed publication of facts for high-stakes decisions.
- Generating new scientific hypotheses. The system surfaces and organizes evidence; it does not claim new findings.
- Training foundation models on licensed publisher content.

**Users and what they need**

| User | Typical question | What they need from the system |
| --- | --- | --- |
| Medicinal / computational chemist | "Which covalent KRAS G12C inhibitors report cellular IC50 under 100 nM?" | Structured filtering on compounds, targets and potency values; chemical similarity search |
| Biologist / translational scientist | "What resistance mechanisms are reported for drug Z?" | Natural-language search with cited passages; evidence summaries |
| Curator | "Is this extracted fact correct?" | Side-by-side view of extraction and source text; fast accept/edit/reject |
| Data scientist / analyst | "Export all potency data for target family X" | SQL/API access to curated tables with provenance |
| AI agents and internal tools | Programmatic lookups during multi-step workflows | Stable APIs/MCP tools with predictable schemas |

**Success metrics (pilot targets, to be confirmed)**

| Metric | What it measures | Pilot target |
| --- | --- | --- |
| Retrieval recall@10 | Share of known-relevant passages in the top 10 results | ≥ 0.80 on the gold query set |
| Extraction precision | Share of extracted facts judged correct by curators | ≥ 0.90 for priority fact types |
| Entity normalization accuracy | Mentions mapped to the correct standard ID | ≥ 0.95 for genes and compounds |
| Curation throughput | Facts reviewed per curator-hour | Baseline in pilot, then +50% |
| Time to answer | Time for a scientist to answer a benchmark question | Days to under 30 minutes |
| Adoption | Weekly active scientific users | Set after pilot |

## Key concepts for non-developers

Ten concepts are enough to follow the rest of this spec. Each comes with an everyday analogy and why it matters here.

| Concept | Plain-language meaning | Analogy | Why it matters here |
| --- | --- | --- | --- |
| Medallion layers (Bronze / Silver / Gold) | Three stages of data refinement: raw, cleaned and structured, business-ready | Ore, refined metal, finished jewelry | Raw data is never lost, so we can reprocess when methods improve |
| Entity | A thing the system tracks: a gene, compound, disease, assay, cell line | A noun with an ID card | Facts are only useful if we know exactly which thing they are about |
| Ontology / controlled vocabulary | A curated list of standard terms, their synonyms and their parent/child relationships (e.g., HGNC for genes, MONDO for diseases) | A library catalog with "see also" cards | Makes "AMG 510" and "sotorasib" the same drug, and "NSCLC" a kind of lung cancer |
| Entity linking (normalization) | Mapping each mention in text to its standard ID | Matching nicknames to a person's legal name | Without it, facts about one drug are split across many names |
| Assertion | A single extracted fact: subject, relationship, object, plus context (assay, value, units, conditions) | One row in a lab notebook, with a citation | The unit we curate, store and query |
| Provenance | The record of where a fact came from: document, sentence or table cell, extraction method, date | A footnote with page number | Lets anyone verify any answer; the core of trust |
| Keyword search (BM25) and stemming | Finding documents containing the query's words; stemming treats "inhibits" and "inhibited" as the same word | A book index | Essential for exact identifiers (gene symbols, compound codes) |
| Embedding | A list of numbers representing a passage's meaning; similar meanings get nearby numbers | GPS coordinates for ideas | Finds relevant passages even when they use different words |
| Chunking | Splitting documents into passage-sized pieces before indexing | Cutting a book into index cards | Determines what can be found; too big blurs meaning, too small loses context |
| Hybrid search and reranking | Running keyword and meaning search together, merging results, then having a more careful model re-order the top candidates | Two librarians each pull books, a subject expert picks the best | Consistently gives the best results in technical domains |

**One distinction to keep in mind:** embeddings are good at finding passages about the right topic. They are poor at negation ("inhibits" vs "does not inhibit") and at numbers (5 nM vs 5 µM). Precise questions are answered from the structured, curated assertions, not from embeddings alone.

## Architecture overview

Documents move through four layers. Each layer adds structure and trust, and two shared services (ontologies and human curation) plug into the middle.

&#91;embedded content: pipeline architecture · 4 layers, 2 shared services\]

Ontologies supply the standard IDs used for entity linking in Silver and the synonym list used by the search index. Curator corrections flow back to improve extraction. All four Gold stores share the same entity IDs, so a result in one can be expanded in another.

## Sources and acquisition

We start with open-access literature and free public databases. Licensed content is added only after legal review of its text-mining terms.

**Candidate sources**

| Source | Content | Access method | License consideration | Phase |
| --- | --- | --- | --- | --- |
| PubMed | Abstracts and metadata, about 37M records | Bulk baseline files plus daily updates | Abstracts usable; check publisher terms for display | Pilot |
| PMC Open Access subset | Full text in structured XML (JATS) | Bulk download, OA web service | CC-BY / CC0 subsets freely reusable; non-commercial subsets restricted | Pilot |
| PubTator 3 (NCBI) | Pre-computed gene, chemical, disease, variant annotations on PubMed/PMC | Bulk files, API | Public | Pilot |
| ChEMBL | Curated bioactivity, compounds, targets | Bulk database dump | CC BY-SA | Pilot |
| PubChem, UniProt, PDB | Compounds, proteins, structures | Bulk / API | Public | Pilot |
| bioRxiv / medRxiv | Preprints | API | Varies per preprint license | Expand |
| ClinicalTrials.gov, ClinVar, Open Targets | Trials, variants, target-disease evidence | API / bulk | Public | Expand |
| Publisher full text (Elsevier, Springer Nature, Wiley) | Licensed full text | Publisher text-and-data-mining (TDM) APIs | Contract terms decide storage, display and model use | Expand |
| Patents (USPTO, EPO) | Chemistry and claims, often earlier than papers | Bulk / commercial providers | Public, but parsing is harder | Expand |
| DrugBank, commercial databases | Curated drug data | License | Commercial license | Optional |

**Acquisition requirements**

- Each source has a connector that runs on a schedule (daily for literature, monthly or per release for databases).
- Each connector records what it fetched, when, and from which version, so a run can be audited and repeated.
- Duplicates are detected across sources. A preprint and its later journal version are linked, not double-counted.
- **Every document carries a license tag** (e.g., `CC-BY`, `publisher-TDM-internal`, `restricted`). Downstream steps use this tag to decide what can be stored, shown to users or sent to external AI services.

**Why licensing is a first-class requirement:** publisher agreements often allow internal text mining but restrict redistribution or showing full passages. If license tags are not captured at ingestion, they cannot be enforced later without reprocessing everything.

## Processing pipeline: from raw documents to verified facts

Raw documents pass through five steps: store, parse, recognize and link entities, extract assertions, check quality. Each step writes its output to storage, so any step can be re-run alone.

### Step 1 — Bronze: store the original

**What happens:** every file is saved exactly as received (PDF, XML, HTML, JSON) in S3, with a metadata record: source, retrieval date, identifiers (DOI, PMID, patent number), checksum, license tag.

**Why it matters:** extraction methods will improve. Keeping originals lets us reprocess the whole corpus with a better model without re-downloading, and proves exactly what we based a fact on.

### Step 2 — Silver: parse the document structure

**What happens:** the document is split into title, abstract, sections, paragraphs, tables, figure captions and references.

- Prefer structured XML (PMC JATS) when available: it is far more reliable than PDF.
- PDFs are parsed with GROBID (open source, built for scientific articles) or Amazon Textract, with tables extracted separately.
- Chemical structure images can be converted to structures with optical recognition tools (e.g., DECIMER, MolScribe). These results always go to review.

**Why it matters:** much of the most valuable data (potency values, assay conditions) sits in tables and supplementary files, not running text. Poor table parsing silently loses it.

### Step 3 — Silver: recognize and link entities

**What happens:**

1. **Recognize** mentions of genes, compounds, diseases, variants, cell lines and assays. Use PubTator 3 annotations where they exist; SciSpacy models elsewhere; a large language model (LLM) for rare cases.
2. **Link** each mention to a standard ID from the terminology service (see Track B). Ambiguous mentions, e.g. "ER" (estrogen receptor or endoplasmic reticulum), are resolved using surrounding context, with the candidates and confidence stored.
3. **Compounds** are also converted to a canonical structure identifier (InChIKey) using RDKit, so that names, codes and drawn structures all meet at one record.

**Why it matters:** this step decides whether facts about the same thing end up together. Errors here spread into every downstream store, so it gets its own accuracy metric (target ≥ 0.95 for genes and compounds).

### Step 4 — Silver: extract assertions

**What happens:** an LLM, guided by a fixed template, reads each relevant passage or table and outputs structured facts. Example:

| Field | Example value |
| --- | --- |
| Subject | sotorasib (CHEMBL4535757) |
| Relationship | inhibits |
| Object | KRAS G12C (HGNC:6407, p.G12C) |
| Measurement | IC50 = 0.068 µM (normalized to 68 nM) |
| Context | Cellular assay, NCI-H358 cell line, human |
| Polarity / certainty | Positive, stated (not hedged) |
| Provenance | DOI, Results section, Table 2 row 4, extraction model + prompt version |
| Confidence | 0.91 |

*Example values are illustrative only.*

Rules the extraction must follow:

- **Negation and hedging are captured explicitly.** "Did not inhibit" is stored as a negative result. "May be associated" is stored as speculative. Neither becomes a positive fact.
- **Units are normalized** to a standard (e.g., all potencies in nM, plus pIC50).
- **No fact without provenance.** An assertion that cannot point to a source sentence or table cell is rejected.

**Why an LLM here:** scientific facts are phrased in endless ways. Rule-based extraction cannot keep up; LLMs can, but they make mistakes. That is why every LLM output carries a confidence score and provenance and goes through quality checks and, where needed, human review.

### Step 5 — Silver: quality gates

Automated checks run before anything moves to Gold:

- Template validation: all required fields present, values of the right type.
- Plausibility: potency values within realistic ranges, valid units, valid chemical structures.
- Cross-checks: an extracted value that disagrees with the same measurement in ChEMBL is flagged.
- Anything that fails goes to a **quarantine** area and a review queue, never silently dropped or silently passed.

## The three retrieval tracks

Three techniques each solve a different part of finding things, and all three feed one search index. Track B (ontologies) is built first, because the IDs it produces are used by the other two.

|  | Track A: Keyword search | Track B: Ontologies and entity linking | Track C: Embeddings |
| --- | --- | --- | --- |
| Connects | Forms of the same word (inhibit, inhibits, inhibited) and exact identifiers | Curated equivalents and hierarchies (AMG 510 = sotorasib; NSCLC is a lung cancer) | Related meanings learned from data (inhibitor ≈ antagonist ≈ blocker) |
| Strength | Precise, explainable, great for codes and symbols | Authoritative, verifiable, consistent across sources | Finds relevant text phrased differently from the query |
| Weakness | Misses paraphrases | Only as good as the vocabularies; needs maintenance | Weak on negation, numbers and rare identifiers |
| Built with | OpenSearch text analyzers | Terminology service, PubTator, SciSpacy, Gilda, RDKit | Amazon Bedrock embedding models, OpenSearch vector index |

### Track A — Keyword search with stemming

**Purpose:** reliably find exact terms, especially scientific identifiers that general-purpose tools break.

**Requirements**

- A custom text analyzer that keeps identifiers intact ("G12C", "IC50", "AMG-510") while also indexing their parts ("AMG", "510").
- Light stemming (the `kstem` algorithm) so that word forms match, without aggressive stemming that mangles scientific words.
- A separate unstemmed "exact" field, ranked higher, so exact identifier matches come first.
- Synonym expansion at search time, using the synonym list generated by Track B.
- An analyzer test suite of tricky strings, e.g. "KRAS(G12C)", "IC50=3.2nM", "p53/TP53", "N-methyl", checked before any indexing and after every change.

**Note on lemmatization:** OpenSearch does not do true dictionary-based lemmatization; light stemming is the practical equivalent for search. If true lemmas are needed for analytics, they are computed during processing (spaCy) and stored separately.

### Track B — Ontologies, entity linking and synonyms

**Purpose:** make sure every mention of the same real-world thing resolves to one ID, and that broader terms find narrower ones.

**Source vocabularies**

| Entity type | Primary vocabulary | Cross-references |
| --- | --- | --- |
| Genes / proteins | HGNC | Entrez Gene, UniProt, Ensembl |
| Compounds | ChEMBL + InChIKey (via RDKit) | PubChem, DrugBank, trade and code names |
| Diseases | MONDO | MeSH, NCIt, ICD |
| Variants | HGVS notation | ClinVar, COSMIC |
| Cell lines | Cellosaurus | — |
| Assays | BioAssay Ontology (BAO) | — |
| Pathways / functions | Reactome, Gene Ontology | — |

**Requirements**

- **Terminology service:** one store holding, for every concept, its ID, preferred name, synonyms, parents and children, and cross-references. Recommended start: Postgres tables (simple, cheap); move the hierarchy to Neptune if graph queries demand it.
- **Versioned vocabulary loads:** downloaded monthly, stored in Bronze like any other source, so we know which vocabulary version produced which link.
- **Synonym list for Track A:** generated automatically from the terminology service. It contains **only true equivalents** (same ID). Hierarchies are never encoded as synonyms, because that floods results with loosely related matches.
- **Hierarchy via ancestor IDs:** each indexed passage stores its entities' IDs and their parent IDs, so a search for "lung cancer" matches passages tagged with NSCLC by ID, not by guesswork.
- **Query-side linking:** the same recognition and linking runs on the user's question, turning "KRAS" into `HGNC:6407` for precise filtering and boosting.

### Track C — Embeddings (meaning-based search)

**Purpose:** find passages that discuss the query's idea even when they share few words with it.

**How it works, briefly:** an embedding model converts a passage into a list of about 1,000 numbers that encode its meaning. Passages with similar meanings get similar numbers. At search time the question is converted the same way and the closest passages are returned. The model learned this from hundreds of millions of matched text pairs, not from rules.

**Requirements**

- **Chunking by document structure:** passages of roughly 300–600 tokens (about 1–2 paragraphs) within a section, overlapping by 10–15%. Tables and figure captions are separate chunks.
- **Context header on every chunk** before embedding: title, journal, year, section, and the linked entity IDs. This lets a passage that says only "the compound" still be found by the compound's name.
- **Model chosen by measurement:** shortlist 2–3 models (e.g., Amazon Titan Text Embeddings v2, Cohere Embed, a biomedical model hosted on SageMaker) and pick using our own gold query set, not public leaderboards.
- **Same model for documents and questions.** The model ID is stored with every vector; changing models means re-embedding everything into a new index (see Operations).
- **Batch processing for backfill** (Bedrock batch inference) and real-time calls for new documents.
- **Vector index settings:** HNSW algorithm, cosine similarity, 1,024 dimensions to start. These are tuned against the gold query set.

## Query flow walkthrough

A question goes through seven steps in roughly one to three seconds. Here they are, following one example question.

**Example question:** *"What resistance mechanisms have been reported for covalent KRAS G12C inhibitors since 2020?"*

1. **Understand the question.** Entities are recognized and linked: "KRAS" → `HGNC:6407`; "G12C" → variant p.G12C; "covalent KRAS G12C inhibitors" → a compound class that includes sotorasib and adagrasib. "Since 2020" becomes a date filter. Optionally, an LLM rewrites a vague question into a clearer search query.
2. **Apply filters.** Only content the user may see (license and access rules), published 2020 or later.
3. **Keyword search (Track A).** Finds passages containing "resistance", "G12C", "sotorasib" and their synonyms and word forms. Exact identifier matches rank higher.
4. **Meaning search (Track C).** The question is embedded and the closest passages are found, including ones that say "acquired escape" or "loss of response" rather than "resistance".
5. **Entity boost (Track B).** Passages tagged with the KRAS ID or the compound IDs (or their parent terms) are boosted.
6. **Merge and rerank.** Results from steps 3–5 are merged with Reciprocal Rank Fusion, which rewards passages that rank well in either method. The top 100 then go to a reranking model that reads question and passage together and re-orders them. The top 10 are kept.
7. **Answer with evidence.** For search, the system shows the 10 passages with source, date, evidence level and curation status. For Q&A, an LLM writes a summary **only from those passages**, citing each claim; if nothing relevant is found, it says so instead of guessing. Related structured assertions (e.g., the curated list of reported resistance variants) are shown beside it from the knowledge graph.

**What each layer adds (to be measured in the pilot)**

| Configuration | What it catches | What it misses |
| --- | --- | --- |
| Keyword only | Exact terms and identifiers | Paraphrases, synonyms not in the list |
| Embeddings only | Paraphrases, related concepts | Exact codes, rare identifiers, negation |
| Hybrid (keyword + embeddings + entity boost) | Both of the above | Some ranking noise |
| Hybrid + reranking | Best overall precision in the top results | Adds roughly 100–300 ms per query |

The pilot will report recall and ranking quality for all four configurations on the gold query set, so the value of each layer is shown with data, not assumed.

## Human curation workflow

Curators review a prioritized subset of machine-extracted facts. They do not review everything, and every correction makes the machine better.

**What goes to review (priority order)**

1. Facts about priority targets and compounds (defined by project teams).
2. Low-confidence extractions (below a threshold set in the pilot, e.g., 0.75).
3. Facts that conflict with each other or with a reference database such as ChEMBL.
4. High-impact fact types (e.g., clinical outcomes, resistance mechanisms).
5. A random sample of high-confidence facts, to keep measuring true accuracy.

**The curator's screen**

- The extracted fact on one side, the source sentence or table cell highlighted on the other.
- One-click **Accept**, **Edit** (fix a field, such as the wrong cell line), or **Reject** (with a reason code: wrong entity, wrong value, negation missed, not a finding, other).
- Entity pickers backed by the terminology service, so edits use standard IDs.
- Keyboard shortcuts and batch actions for repetitive cases.

**Evidence grading:** curators tag each accepted fact with an evidence level, using a shared rubric:

| Level | Meaning | Example |
| --- | --- | --- |
| E1 | Clinical evidence | Trial result in patients |
| E2 | In vivo | Mouse xenograft study |
| E3 | Cellular / in vitro | Cell line IC50 |
| E4 | Biochemical / computational | Enzyme assay, docking prediction |
| R | Reported in a review, not primary | Review article citing another paper |

**Quality control:** a sample of items is reviewed by two curators each. Agreement is tracked and disagreements feed updates to the curation guidelines.

**Closing the loop:** every correction is stored with the original extraction. These pairs become (a) test cases for checking new extraction prompts or models and (b) examples for improving them. The goal is that review volume per 1,000 documents falls over time.

**Visibility to users:** every fact displays its status: **Curated** (human-verified), **Machine-extracted** (passed automated checks, not reviewed) or **Disputed**. Users can filter to curated facts only.

**Staffing assumption (to confirm):** 2–3 part-time scientific curators during the pilot. Throughput measured in the pilot sets the plan for scale-up.

## Data model, operations, evaluation and governance

The Gold layer has four stores sharing the same IDs, so a result in one can always be expanded in another.

### Gold stores

| Store | Holds | Best for | Example question |
| --- | --- | --- | --- |
| Search index (OpenSearch) | Passages with text, embeddings, entity IDs, metadata | Finding and reading evidence | "Show papers discussing G12C resistance" |
| Knowledge graph (Neptune) | Entities as nodes, assertions as links with evidence attached | Connecting facts across many hops | "Which compounds hit targets in the MAPK pathway and have reported resistance variants?" |
| Analytical tables (Redshift / Iceberg on S3) | Assay results, potency values, curated assertions in rows | Filtering, aggregating, exporting | "All cellular IC50 values under 100 nM for KRAS inhibitors, by year" |
| Chemical search (RDKit cartridge in Postgres) | Compound structures keyed by InChIKey | Substructure and similarity search | "Compounds similar to this structure with reported activity" |

### Core records (simplified)

- **Document:** ID, DOI/PMID, title, journal, date, source, license tag, version.
- **Entity:** standard ID, type, preferred name, synonyms, parent IDs, vocabulary version.
- **Chunk:** ID, document ID, section, text, entity IDs, ancestor IDs, embedding, embedding model ID.
- **Assertion:** ID, subject entity, relationship, object entity, measurement (value, unit, normalized value), context (assay, cell line, species), polarity, certainty, evidence level, curation status, confidence, provenance (document, section, sentence or table cell, extraction model and prompt version).
- **Curation event:** assertion ID, curator, action, reason code, before/after values, timestamp.

### Operations

| Concern | Approach |
| --- | --- |
| Orchestration | AWS Step Functions (or Airflow on MWAA): parse → link entities → extract → quality check → chunk → embed → index. Each stage writes to S3, so a failed or improved stage is re-run without repeating the others. |
| New content | Daily incremental runs for literature; database refresh on each release. |
| Vocabulary refresh | Monthly: reload vocabularies, rebuild synonym list, update search analyzer (no full re-index), re-link only changed concepts. |
| Model changes | Build a parallel index, re-process, compare on gold sets, then switch traffic with an alias. Old index kept for rollback. |
| Knowledge base releases | Versioned snapshots (e.g., monthly), so an analysis can state "based on KB release 2027-03" and be reproduced. |
| Monitoring | Ingestion freshness, documents processed per day, quarantine rate, review backlog, zero-result query rate, latency per step, cost per 1,000 queries. Alerts on data-quality failures, not just job failures. |

### Evaluation

Evaluation is a standing part of the system, not a one-time test. Without it, changes are guesswork.

- **Gold query set:** 100–200 real questions from scientists, each with known relevant passages. Scored with recall@10 (did we find them?) and nDCG@10 (did we rank them well?).
- **Gold extraction set:** 200–500 annotated passages with the correct entities and assertions. Scored with precision and recall per fact type.
- **Regression rule:** no change to chunking, models, prompts or analyzers ships unless it holds or improves these scores.
- **Ongoing accuracy:** the random curation sample (see Curation) gives a continuous, unbiased estimate of real-world precision.

### Security, licensing and governance

- **Access control:** AWS Lake Formation for tables; query-time filters in search, based on user role and document license tag.
- **License enforcement:** restricted content can be searched but shown only as a snippet with a link, if the license requires it. Content is sent to external AI services only where the license and our data policy allow.
- **Lineage:** every Gold assertion traces back to its Bronze document, vocabulary version and extraction version.
- **AI governance:** prompts and model versions are tracked like code; LLM-generated answers always cite sources and are labeled as AI-generated.
- **Data residency and privacy:** published literature carries little personal data, but clinical sources and any future internal data integration need review against company policy.

## Phased rollout, risks and decisions for review

The recommendation is a narrow pilot that proves accuracy and usefulness on 2–3 targets before investing in breadth.

### Phases

| Phase | Indicative duration | Scope | Exit criteria (gate to next phase) |
| --- | --- | --- | --- |
| 0. Foundations | 3–4 weeks | Terminology service, Bronze ingestion for PMC OA + ChEMBL, gold query and extraction sets drafted with scientists | Gold sets agreed with scientific stakeholders; ingestion running daily |
| 1. Pilot | 10–12 weeks | 2–3 priority targets; parsing, entity linking, assertion extraction, curation UI, hybrid search + reranking, simple search and Q&A interface | Retrieval recall@10 ≥ 0.80; extraction precision ≥ 0.90; positive feedback from ≥ 5 pilot scientists on real questions |
| 2. Expand | 3–6 months | Licensed publisher content, patents, preprints, more entity types, knowledge graph, structured APIs and agent/MCP tools | Metrics hold at larger scale; curation backlog stable; licensing reviewed |
| 3. Scale and integrate | Ongoing | Continuous ingestion across sources, learning from curator feedback, links to internal assay and SAR data | Defined by the platform roadmap |

*Durations are planning estimates to be validated with the engineering team.*

### Risks

| Risk | Impact | Likelihood | Mitigation |
| --- | --- | --- | --- |
| Publisher licensing limits storage, display or AI use | High | Medium | License tags from day one; legal review before Phase 2; start with open access |
| LLM extraction errors (hallucinated or misread facts) | High | Medium | Sentence-level provenance required; confidence scores; quality gates; curation; visible curation status |
| Entity-linking errors spread to every store | High | Medium | Dedicated accuracy metric; ambiguity stored rather than forced; curator correction of links |
| Curation backlog grows faster than review capacity | Medium | High | Priority-based queues; sample-based QA for high-confidence facts; feedback loop to reduce errors at source |
| Poor table and PDF parsing loses key data | Medium | Medium | Prefer XML sources; separate table extraction; measure table recall in gold set |
| Users over-trust AI answers | High | Medium | Citations on every claim; "no evidence found" behavior; curated vs machine labels |
| Cost growth from LLM and embedding volume | Medium | Medium | Tiered processing: cheap recognition on everything, LLM extraction only on priority content; batch pricing |
| Vocabulary drift (renamed genes, new compounds) | Low | High | Monthly versioned refresh; re-link changed concepts only |

### Decisions for review

| # | Decision | Options | Recommended default |
| --- | --- | --- | --- |
| D1 | Pilot targets | Choose 2–3 targets with active project interest and a rich literature | To be nominated by project teams |
| D2 | Embedding model | Titan Text v2; Cohere Embed; biomedical model on SageMaker | Benchmark all three in Phase 0; pick by recall and cost |
| D3 | Knowledge graph in pilot? | Include now; defer to Phase 2 | Defer; use analytical tables in the pilot, add graph in Phase 2 |
| D4 | Curation tool | Build a lightweight custom UI; adapt an annotation tool (e.g., Label Studio, Argilla) | Adapt an existing tool for the pilot; reassess at Phase 2 |
| D5 | Q&A interface | Search-only first; search + LLM answers | Both, with LLM answers restricted to cited passages |
| D6 | Who owns curation | Central curation team; embedded in project teams | Small central team with guidelines; project scientists as reviewers for their targets |
| D7 | Licensed content | Pursue in Phase 2; open access only | Pursue in Phase 2 after legal review |

### Open questions

- Which internal systems (ELN, assay database, registration system) should eventually link to this knowledge base, and with what ID strategy?
- Are there existing commercial curated databases we already license that should be ingested rather than rebuilt?
- What evidence level is required before a fact can be used in a project decision document?
- Which AI services are approved for processing licensed content under our data policy?

## Appendix: technical reference

These are starting configurations for engineering review. Product reviewers can skip this section.

### A1. Search index definition (OpenSearch)

One index combining keyword analysis (Track A), entity fields (Track B) and the vector field (Track C).

```json
PUT /sci-chunks
{
  "settings": {
    "index.knn": true,
    "analysis": {
      "filter": {
        "sci_wdg": { "type": "word_delimiter_graph", "preserve_original": true },
        "sci_syn": { "type": "synonym_graph", "synonyms_path": "analyzers/<package-id>", "updateable": true }
      },
      "analyzer": {
        "sci_index":  { "tokenizer": "whitespace", "filter": ["sci_wdg", "flatten_graph", "lowercase", "kstem"] },
        "sci_search": { "tokenizer": "whitespace", "filter": ["sci_wdg", "lowercase", "sci_syn", "kstem"] },
        "sci_exact":  { "tokenizer": "whitespace", "filter": ["lowercase"] }
      }
    }
  },
  "mappings": {
    "properties": {
      "text": { "type": "text", "analyzer": "sci_index", "search_analyzer": "sci_search",
                "fields": { "exact": { "type": "text", "analyzer": "sci_exact" } } },
      "title": { "type": "text", "analyzer": "sci_index", "search_analyzer": "sci_search" },
      "entity_ids": { "type": "keyword" },
      "entity_ancestors": { "type": "keyword" },
      "doc_id": { "type": "keyword" },
      "pub_year": { "type": "integer" },
      "evidence_level": { "type": "keyword" },
      "license": { "type": "keyword" },
      "embedding_model_id": { "type": "keyword" },
      "embedding": { "type": "knn_vector", "dimension": 1024,
        "method": { "name": "hnsw", "engine": "lucene", "space_type": "cosinesimil",
                    "parameters": { "m": 16, "ef_construction": 256 } } }
    }
  }
}
```

### A2. Result merging (Reciprocal Rank Fusion)

```json
PUT /_search/pipeline/sci-hybrid
{ "phase_results_processors": [
    { "score-ranker-processor": { "combination": { "technique": "rrf" } } } ] }
```

If the OpenSearch version lacks RRF, use the `normalization-processor` with min-max normalization and a weighted mean (start at 0.4 keyword / 0.6 vector), tuned on the gold query set.

### A3. Hybrid query (built by the API after query-side entity linking)

```json
GET /sci-chunks/_search?search_pipeline=sci-hybrid
{
  "size": 100,
  "query": { "hybrid": { "queries": [
    { "bool": {
        "must":   { "multi_match": { "query": "covalent G12C inhibitors resistance",
                                     "fields": ["text", "text.exact^2", "title^1.5"] } },
        "should": { "terms": { "entity_ancestors": ["HGNC:6407"], "boost": 2 } },
        "filter": [ { "range": { "pub_year": { "gte": 2020 } } } ] } },
    { "knn": { "embedding": { "vector": ["<query embedding>"], "k": 100,
               "filter": { "range": { "pub_year": { "gte": 2020 } } } } } }
  ] } }
}
```

The top 100 results then go to a reranker (Cohere Rerank or Amazon Rerank via Bedrock), keeping the top 10.

### A4. Synonym file format (generated from the terminology service)

```
sotorasib, amg 510, amg510, lumakras, lumykras
kras, ki-ras, kras2, rask2
```

Only true equivalents (same standard ID). Hierarchy is handled through `entity_ancestors`, never synonyms.

### A5. Embedding call (Bedrock, Python)

```python
import boto3, json
br = boto3.client("bedrock-runtime")

def embed(text: str, dims: int = 1024):
    resp = br.invoke_model(
        modelId="amazon.titan-embed-text-v2:0",
        body=json.dumps({"inputText": text, "dimensions": dims, "normalize": True}),
    )
    return json.loads(resp["body"].read())["embedding"]
```

### A6. Chunk context header (prepended before embedding)

```
Title: <title> | Journal: <journal> (<year>) | Section: Results
Entities: KRAS (HGNC:6407); sotorasib (CHEMBL4535757)
<chunk text>
```

### A7. Tooling summary

| Function | Primary tools | Alternatives |
| --- | --- | --- |
| Storage / lakehouse | S3, Apache Iceberg, Glue Data Catalog, Lake Formation | Delta Lake |
| Orchestration | Step Functions | Airflow (MWAA), Glue Workflows |
| PDF / document parsing | GROBID, Amazon Textract | Nougat, Docling |
| Entity recognition | PubTator 3, SciSpacy | LLM extraction, BioBERT-family models |
| Entity linking | Gilda, SciSpacy linker, terminology service | EBI OLS |
| Chemistry | RDKit | OpenEye toolkits |
| Assertion extraction | LLM via Amazon Bedrock with structured output | Fine-tuned smaller models for high-volume fact types |
| Embeddings | Bedrock (Titan v2, Cohere Embed) | Domain models on SageMaker |
| Search | OpenSearch (hybrid, k-NN, rerank processor) | Postgres + pgvector |
| Reranking | Cohere Rerank / Amazon Rerank via Bedrock | Open-source cross-encoders |
| Knowledge graph | Amazon Neptune | Neo4j |
| Analytics | Redshift, Athena | — |
| Data quality | Glue Data Quality, Great Expectations | Deequ |
| Curation UI | Label Studio or Argilla (pilot) | Custom web app |
