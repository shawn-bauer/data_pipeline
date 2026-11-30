# Scientific Knowledge Curation & Semantic Search — Technical Spec

Nov 22, 2026 · @Shawn

This is a draft (v0.3) spec for a platform that turns published articles and public scientific databases into curated, searchable knowledge. It is written so product managers, scientists and engineers can review the same document.

**How to read it**

- **Product and science reviewers:** read the Executive summary, Goals, Key concepts, Architecture overview, Query flow walkthrough, Curation workflow, and Rollout and risks. Every technical section opens with a plain-language explanation of what it does and why it matters.
- **Engineering reviewers:** read everything, including the Requirements and acceptance criteria section and the Appendix, which holds reference configurations.
- **Decisions for review** are collected in the last main section. Each one lists options and a recommended default.

**What changed in v0.2** (in response to the v0.1 design review)

| Change | Where |
| --- | --- |
| Role-based access control (RBAC) for data **and** analyses, enforced in every store and in every AI call | Security, licensing and governance; R1 |
| Prompt-injection defences for ingested documents and AI answers | Security, licensing and governance; R2 |
| Re-extraction triggers alignment against existing facts, with score-based review priority, auto-confirm for high-confidence matches and mandatory review above a threshold | Human curation workflow; R3 |
| Supporting evidence retained and checked word for word; back-extraction verifies a sample of curated facts | Step 4; R4 |
| Measurements captured as modifier–value–unit; conversion happens only when results are presented | Step 4; R5 |
| Workflow for updated, corrected and retracted papers | Updated and retracted documents; R6 |
| Vocabulary refresh can need a focused or full re-index (the "no re-index" claim is removed) | Operations; R7 |
| Search index setup fixed; access filters added to the reference query | Appendix A1, A3; R8 |
| Pilot narrowed to KRAS in oncology | Executive summary; Phases; R10 |
| Gold test sets built from curator annotation and end-user scientific review; metrics made testable | Success metrics; Evaluation; R9 |

**Decisions recorded in v0.3**

| Topic | Decision |
| --- | --- |
| Use context | Personal, non-commercial research workflow |
| Licenses | PMC OA including non-commercial subsets. The allowed licenses are a configurable allowlist. |
| AI processing | Only documents whose license allows AI processing are imported. Everything ingested can be sent to Bedrock. |
| Abstracts | Shown to users |
| Full-text excerpts | Stored for processing and verification, **not shown** to users. Users see provenance instead: reference, section, and table or figure where possible. |
| COSMIC | Included under its non-commercial terms (registration required) |
| Pilot compounds | All KRAS development and clinical compounds |
| Priority fact types | Potency, resistance, co-mutation, clinical outcome, plus driver pathways and disease information |
| Date window | 2013 onward (configurable) |
| Roles | Starting roles as defined in R1, configurable as the system matures |
| Access groups | Used from the first release, which also tests RBAC |
| Budget | US $100 per month to start, enforced by cost controls |
| Region | Bedrock in us-west-2. us-west-1 does not offer the needed embedding and rerank models. |
| Thresholds | All review, scoring and verification thresholds are configurable |
| Machine-extracted facts | Can be used in analyses and decision documents, always shown with confidence and "not reviewed" status |
| Curation tool | Thin custom UI on the curation event API |
| Q&A | Available at launch, with AI-generated labeling and full transparency |
| Deployment | Local first (Docker, with Bedrock for AI calls). A later phase moves to AWS managed services. |
| Owners | Curation lead and end-user scientists still to be assigned |

Acceptance criteria use IDs of the form `[AC-X.Y.Z]` so code and tests can trace back to them.

**Assumed environment:** the pilot runs **locally** in Docker containers on one workstation:
- OpenSearch, with its security plugin for document-level security
- Postgres, with RDKit, pgvector optional, and row-level security
- A local OIDC identity provider (Keycloak) for users, groups and roles
- A local object store (filesystem or MinIO) in the S3 layout

AI calls go to Amazon Bedrock in **us-west-2**. A later phase deploys the same design on AWS managed services: S3, Glue, Step Functions, OpenSearch Service, Lake Formation, Redshift and Neptune. Service names in this spec are AWS. The local equivalents are listed in Appendix A7.

## Executive summary

We will build a pipeline that reads scientific literature and public databases, extracts facts such as "compound X inhibits target Y with IC50 Z", links every fact to its exact source sentence, and makes it all searchable by meaning and by precise criteria.

**The problem.** Relevant evidence for a target or compound is scattered across millions of papers, patents and databases. Scientists find it with keyword searches and manual reading. That is slow, misses findings described in different words, and leaves no reusable record.

**The solution in one paragraph.** Documents are collected and stored unchanged. Text and tables are parsed, and every mention of a gene, compound, disease or assay is mapped to a standard ID. Facts are extracted as structured records, each with its source and a confidence score. Curators review the important or uncertain ones. The results go into three complementary stores: a search index (for finding passages), a knowledge graph (for connecting facts) and an analytical database (for filtering and comparing numbers).

**Why three search techniques.** Keyword search catches exact identifiers like "AMG 510". Meaning-based search (embeddings) catches the same idea in different words. Standard vocabularies (ontologies) guarantee that "sotorasib", "AMG 510" and "Lumakras" are treated as one drug, and that a search for lung cancer includes its subtypes. Each covers a gap in the others.

**Expected outcomes**

- Questions that take days of literature review can be answered in minutes, with citations to the source sentences.
- A growing, reusable, curated knowledge base, not one-off searches.
- Trust by design: every answer traces back to its source, and verified facts are visibly marked apart from machine-extracted ones.

**Proposed first step:** a 10–12 week pilot on **KRAS in oncology** using open-access literature plus ChEMBL (see Pilot scope and Phased rollout).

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

All metrics are measured on the **held-out test split** of the gold sets (see Evaluation). The gold sets are built from curators' manual annotation and from relevance judgments by the end-user scientists. Every metric is reported with a 95% bootstrap confidence interval.

| Metric | What it measures | Pilot target |
| --- | --- | --- |
| Retrieval recall@10 | Share of judged-relevant passages in the top 10 results (relevance judged on pooled results from all four search configurations) | ≥ 0.80 |
| Retrieval nDCG@10 | Whether relevant passages are ranked near the top | Reported for all four configurations; target set after Phase 0 |
| Extraction precision | Share of extracted facts that match the gold extraction set | ≥ 0.90 for each priority fact type |
| Extraction recall | Share of gold facts that were extracted (prevents gaming precision by extracting less) | ≥ 0.70 for each priority fact type |
| Evidence accuracy | Share of back-extracted curated facts that match the curated record (see R4) | ≥ 0.95 |
| Entity normalization accuracy | Mentions mapped to the correct standard ID, on an annotated mention set | ≥ 0.95 for genes and compounds |
| Q&A claim support | Share of claims in AI answers that the cited passage supports | ≥ 0.95, with zero uncited claims |
| Q&A abstention | Share of no-answer questions where the system says "no relevant sources found" | ≥ 0.90 |
| Curation throughput | Facts reviewed per curator-hour | Baseline in pilot, then +50% |
| Time to answer | Time for a scientist to answer a benchmark question, compared with the same scientists' current method on at least 10 benchmark questions | Days to under 30 minutes |
| Usefulness | Structured survey of pilot scientists after answering real questions | At least 5 scientists rate usefulness ≥ 4 of 5 |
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
| PubMed | Abstracts and metadata, about 37M records | Bulk baseline files plus daily updates | Abstracts shown to users (personal, non-commercial use) | Pilot |
| PMC Open Access subset | Full text in structured XML (JATS) | PMC Cloud Service (AWS Open Data); FTP and the OA web service are being retired | Commercial and non-commercial subsets allowed for personal use; configurable license allowlist; "other / no machine-readable license" excluded by default | Pilot |
| COSMIC | Somatic mutations in cancer, including KRAS alleles by tumor type | Registered download | Free for non-commercial use with registration and acceptance of COSMIC's terms; not redistributed | Pilot |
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
- **Every document carries a license tag** (e.g., `CC-BY`, `CC-BY-NC`, `publisher-TDM-internal`). Downstream steps use this tag to decide what can be stored, shown to users or sent to external AI services.
- **Only AI-processable content is imported.** A configurable license allowlist lists the licenses that allow AI processing for this use. A document whose license is not on the list is not imported. It is logged with its ID and license, so the decision can be revisited. As a result, every ingested document may be sent to Bedrock.
- **Display policy is set per content type and license.** Abstracts and metadata are shown. Full-text excerpts are stored for processing and verification but are not shown to users. Users see provenance instead: citation, DOI link, section, and table or figure label where available. The policy is configurable, so excerpt display can later be turned on for licenses that allow it.

**Why licensing is a first-class requirement:** publisher agreements often allow internal text mining but restrict redistribution or showing full passages. If license tags are not captured at ingestion, they cannot be enforced later without reprocessing everything.

### Pilot scope: KRAS in oncology

The pilot does not ingest all of PubMed and PMC. It works on a defined, reproducible subset, so that accuracy can be measured and cost stays bounded.

**Use case:** KRAS in oncology. Typical questions: potency of KRAS inhibitors (G12C and other alleles), resistance mechanisms to KRAS inhibitors, KRAS co-mutations and their effect on response, KRAS driver pathways, and KRAS-driven tumor types.

**Priority fact types** (each has its own extraction targets and counts as high impact in the review priority score):

| Fact type | Example |
| --- | --- |
| Potency / bioactivity | Compound inhibits KRAS G12C, IC50 = 68 nM, cellular assay |
| Resistance mechanism | Acquired KRAS Y96D confers resistance to sotorasib |
| Co-mutation effect | STK11 co-mutation associated with reduced response to KRAS G12C inhibitors |
| Clinical outcome | Objective response rate in a trial, by tumor type |
| Driver pathway | KRAS signals through RAF–MEK–ERK and PI3K–AKT; pathway member or feedback reported in a KRAS context |
| Disease information | KRAS allele frequency by tumor type, prognosis, tumor subtype associations |

The fact-type list is configurable, and so is the set of types that count as high impact.

**Corpus selection**

| Included | Rule |
| --- | --- |
| Literature | PubMed records and PMC Open Access full text, **published 2013 or later** *(configurable)*, where (a) PubTator annotates human KRAS (NCBI Gene 3845, mapped to HGNC:6407), **and** (b) a cancer concept is annotated (MeSH Neoplasms tree, mapped to MONDO). Also included: records that mention a compound from the pilot compound list. |
| License | All PMC OA subsets on the license allowlist, including non-commercial *(configurable)* |
| Compounds | **All KRAS development and clinical compounds.** The list is built from ChEMBL compounds with a KRAS mechanism of action or KRAS bioactivity, plus development codes co-mentioned with KRAS in PubTator chemical annotations and confirmed by a curator. It is versioned and configurable. |
| Databases | ChEMBL (pinned release): KRAS targets, their compounds and bioactivities, and the source documents of those bioactivities. COSMIC (pinned release): KRAS variant frequencies by tumor type. |
| Control sample | A random sample of oncology documents that do not mention KRAS, about 5% of corpus size, used to measure false-positive extraction and linking |
| Refresh | Static snapshot for Phase 0, then a weekly delta. Retraction and correction checks run daily (see Updated and retracted documents). |

The selection query, its parameters and the resulting document list (manifest) are versioned. Corpus size, chunk count and token count are measured in Phase 0 and feed the pilot cost model before the full Phase 1 run.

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
| Measurement | Type `IC50`, modifier `=`, value `0.068`, unit `µM` (as captured) |
| Context | Cellular assay, NCI-H358 cell line, human |
| Polarity / certainty | Positive, stated (not hedged) |
| Supporting evidence | Primary: Table 2 row 4, cell text "0.068". Secondary: Methods sentence naming the assay and cell line. Each span stores its verbatim text and location. |
| Provenance | DOI, document version, parse version, extraction model + prompt version |
| Confidence | 0.91 (calibrated, see R3) |

*Example values are illustrative only.*

Rules the extraction must follow:

- **Negation and hedging are captured explicitly.** "Did not inhibit" is stored as a negative result. "May be associated" is stored as speculative. Neither becomes a positive fact.
- **Measurements are captured as modifier–value–unit**, exactly as reported, together with the measurement type and the original text. Examples: `IC50 = 0.068 µM`, `IC50 > 10 µM`, `Ki ~ 5 nM`, `IC50 1–5 µM` (a range). The captured record is never overwritten. Converting units (for example to nM or pIC50) is done by a **harmonization layer** when results are shown, filtered or exported. It follows these rules:
  - The modifier is always kept and shown. A value of `> 10 µM` is never shown as a plain 10,000 nM.
  - A pX value (such as pIC50) is computed only when the modifier is `=` and the unit is molar.
  - Mass units (µg/mL) are converted to molar only when a curated molecular weight exists. Otherwise the value is shown as reported and marked "not harmonized".
  - Unit spellings are normalized: `µ` (U+00B5), `μ` (U+03BC), `u` and `µmol/L` all mean micromolar.
  - The harmonization rules are versioned, so any displayed value can be reproduced.
- **No fact without supporting evidence.** Every assertion keeps one or more evidence spans (sentences or table cells), with exactly one marked primary. Each span stores its verbatim text, document version, parse version and exact location (character offsets, or table, row and column). The verbatim text is checked against the document. An assertion with missing evidence is rejected, and so is one whose evidence text does not appear at the cited location. This catches invented ("hallucinated") supporting sentences.
- **Evidence is retained** for the life of the assertion, including after the document is re-parsed, updated or retracted (see R4 and R6).

**Why an LLM here:** scientific facts are phrased in endless ways. Rule-based extraction cannot keep up; LLMs can, but they make mistakes. That is why every LLM output carries a confidence score and provenance and goes through quality checks and, where needed, human review.

### Step 5 — Silver: quality gates

Automated checks run before anything moves to Gold:

- Template validation: all required fields present, values of the right type (JSON Schema).
- Evidence check: every evidence span's verbatim text matches the document at the cited location.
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
- Synonym expansion at search time, using the synonym list generated by Track B. It runs on its own subfield, whose analyzer has no word-splitting filter in front of the synonym filter. OpenSearch rejects a synonym filter that follows a word-splitting (`word_delimiter_graph`) filter. Query-side entity linking (Track B) is the main way equivalents are matched. The synonym list covers surface forms the linker misses.
- An analyzer test suite of tricky strings, e.g. "KRAS(G12C)", "IC50=3.2nM", "p53/TP53", "N-methyl", "AMG-510". It also checks that the index definition is accepted by the target OpenSearch version. It runs before any indexing and after every change.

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
2. **Apply filters.** Only content the user may see, published 2020 or later. The access filter is built centrally from the user's roles (see R1) and added to **every** sub-query. The index also enforces it through document-level security. Documents from retracted papers are excluded unless the user explicitly includes them.
3. **Keyword search (Track A).** Finds passages containing "resistance", "G12C", "sotorasib" and their synonyms and word forms. Exact identifier matches rank higher.
4. **Meaning search (Track C).** The question is embedded and the closest passages are found, including ones that say "acquired escape" or "loss of response" rather than "resistance".
5. **Entity match (Track B).** A third sub-query finds passages tagged with any linked ID (KRAS, the variant, each compound) or with their parent terms.
6. **Merge and rerank.** Results from steps 3–5 are merged with Reciprocal Rank Fusion, which rewards passages that rank well in any of the three. The top 100 then go to a reranking model that reads question and passage together and re-orders them. Only passages the license allows to be sent to AI services are reranked by the model. The top 10 are kept.
7. **Answer with evidence.** For search, the system shows the 10 results with citation, date, study type and curation status. Abstract matches show the abstract text. Full-text matches show **provenance instead of the excerpt**: citation, DOI link, section, and table or figure label, following the display policy. For Q&A, which is available at launch and labeled as AI-generated, an LLM writes a summary **only from those passages**. The passages are given to it as data, never as instructions (see R2). The answer must follow a fixed schema in which every claim cites passage IDs. A validator rejects any answer that has an uncited claim or cites a passage that was not retrieved. If nothing relevant is found, the system says so instead of guessing. Each claim shows its citations as provenance (reference and section), the curation status and confidence of any facts it relies on, and the model and prompt version. Related structured assertions (e.g., the reported resistance variants, curated and machine-extracted, each labeled) are shown beside it from the assertion tables.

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

- The extracted fact on one side, the source sentence or table cell highlighted on the other. Curators need the excerpt to verify a fact, so viewing excerpts is a role permission. It is granted to Curator and Curation lead by default and is configurable. Other roles see provenance only.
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

**Closing the loop:** every correction is stored with the original extraction. After adjudication, these pairs become candidate gold items. Each one is assigned to either the **development split** (used as examples for improving prompts and models) or the **held-out test split** (used only for measurement), never both. The goal is that review volume per 1,000 documents falls over time.

### Re-alignment after re-extraction

**Why it matters:** extraction will be re-run many times: with a new model or prompt, after a parser change, after a vocabulary refresh, or when a paper is updated. Each re-run must not duplicate facts, orphan curator decisions, or silently overwrite human-verified facts. Curators also cannot re-review everything after every run. Each re-run therefore triggers an **alignment** of new results against existing facts, and only the changes that matter go to review.

**Stable fact identity.** Each assertion has a deterministic key built from: subject ID, relationship, object ID, key qualifiers (assay type, cell line, species), the measurement (type, modifier, value, unit), and the source work plus a hash of the primary evidence text. The same fact extracted twice gets the same key.

**Alignment outcomes.** For every affected document, each new extraction is compared with the existing assertions:

| Outcome | Meaning | What happens |
| --- | --- | --- |
| Match | Same key | Existing assertion confirmed. The new extraction version is recorded as supporting it. |
| Changed | Same evidence, but a field differs (entity, polarity, modifier, value, unit, context) | **Machine-extracted** facts: a new version replaces the old one. The old version is kept and linked by `superseded_by`. **Curated** facts are never changed automatically: the new result becomes a candidate linked by `conflicts_with`. |
| New | No existing counterpart | Normal review flow |
| Not reproduced | Existing assertion not found by the new run | Flagged. A curated fact keeps its status until reviewed. |

**Review priority score.** Each Changed or Not-reproduced item, and each Match below the auto-confirm bar, gets a priority score P between 0 and 1:

P = 0.45 · S + 0.25 · I + 0.20 · (1 − C) + 0.10 · U

| Factor | Meaning | Values |
| --- | --- | --- |
| S, change severity | How much the fact changed | 1.0 polarity flip or entity change; 0.8 modifier change, or value change more than 2-fold; 0.5 context change (assay, cell line, species); 0.3 not reproduced; 0 exact match |
| I, impact | How much the fact matters | 1.0 pilot compounds and the configured high-impact fact types (default: all six priority fact types); 0.5 other KRAS facts; 0.2 other |
| C, confidence | Calibrated confidence of the new extraction | 0–1 |
| U, usage | Whether the fact is relied on | 1.0 cited in a saved analysis, decision document or KB release; 0 otherwise |

The weights and thresholds are starting values. They are configurable and versioned, and they are tuned in the pilot from curator outcomes. Confidence is calibrated on the development split before it is used for tiering.

**Review tiers**

| Tier | Rule (first match wins) | Handling |
| --- | --- | --- |
| 1 — Mandatory review | Curated fact with S ≥ 0.8; or a fact with U = 1 and S > 0; or P ≥ 0.6; or evidence no longer found in the document; or a back-extraction mismatch (R4); or the source was retracted or corrected (R6) | Must be resolved before the next KB release. The fact shows **Under re-review** to users. |
| 2 — Prioritized review | 0.3 ≤ P < 0.6 | Review queue ordered by P |
| 3 — Auto-confirm | Match (S = 0) with C ≥ 0.90 | Confirmed without review and logged. A random 5% sample still goes to review to measure the error rate. |
| — Low priority | Everything else | Stays machine-extracted. It enters the normal priority queue and the random sample. |

**Safeguards**

- A new extraction version runs in a **staging area** first. The alignment report (counts per outcome and per tier, with examples) is produced before anything is promoted.
- Promotion is blocked if the gold-set regression rule fails, or if more than 5% of curated facts fall into Tier 1. The curation lead must then review the report and approve or reject the run.
- If the auto-confirm sample shows an error rate above 2%, auto-confirm is switched off and the curation lead is alerted.
- Every alignment decision (automatic or human) is written to the append-only curation event log.

**Visibility to users:** every fact displays its status: **Curated** (human-verified), **Machine-extracted** (passed automated checks, not reviewed), **Under re-review**, **Disputed**, or **Retracted source**. Users can filter to curated facts only. Machine-extracted facts may be used in analyses and decision documents. Wherever they appear (search, Q&A, exports, saved analyses), they show their confidence score and a "not reviewed" label, and exports carry both as columns.

**Staffing assumption (to confirm):** 2–3 part-time scientific curators during the pilot. Throughput measured in the pilot sets the plan for scale-up.

## Updated, corrected and retracted documents

**Why it matters:** papers change after publication. Preprints become journal articles, errata fix tables, and some papers are retracted. A fact from a retracted paper must not keep appearing as trusted evidence, and a fact from a corrected table must be checked again.

**Detection (runs daily)**

| Event | Detected from |
| --- | --- |
| New version (preprint → journal article, updated PMC XML, new preprint version) | Source connectors; Crossref relations; PMC and bioRxiv version metadata |
| Correction / erratum | PubMed publication type "Published Erratum"; Crossref update metadata |
| Retraction or withdrawal | PubMed publication types "Retracted Publication" and "Retraction of Publication"; Crossref update metadata (including Retraction Watch data); preprint withdrawal notices |
| Expression of concern | PubMed publication type "Expression of Concern"; Crossref update metadata |
| License change or legal takedown | Legal or publisher notice (manual) |

Each event is stored as a document event record (type, source, date, linked documents).

**Handling**

| Event | Workflow |
| --- | --- |
| New version | 1. Store the new version as a new Bronze object. The old version is kept. 2. Re-parse and re-extract. 3. Run alignment (see Re-alignment after re-extraction) between the versions. Facts whose evidence text is unchanged are moved to the new version automatically. Changed evidence goes to review by tier. 4. Point the document's current version to the new one. Search shows only the current version by default. |
| Correction | Link the notice to the document and extract from the notice. Curated facts whose values or entities the notice mentions go to Tier 1. Other curated facts from the document go to Tier 2. |
| Retraction or withdrawal | Within 24 hours of detection, mark every fact whose only evidence is this document as **Retracted source**. Exclude it from default search, structured query results and the next KB release. Notify the owners of analyses that cite it and show a warning on those analyses. A curated fact that also has evidence from another, non-retracted document keeps its status; the retracted evidence is marked. The document stays findable only through an explicit "include retracted" option, with a retraction banner. |
| Expression of concern | Show a "concern" label on the document and its facts. Queue curated facts for Tier 2 review. |
| Takedown | Follow the takedown runbook: remove content from every store (S3 Bronze and Silver, OpenSearch, Postgres, Iceberg, and snapshots under the retention policy). Keep only a metadata tombstone and an audit record. Facts left without evidence go to Tier 1. |

## Data model, operations, evaluation and governance

The Gold layer has four stores sharing the same IDs, so a result in one can always be expanded in another.

### Gold stores

| Store | Holds | Best for | Example question |
| --- | --- | --- | --- |
| Search index (OpenSearch) | Passages with text, embeddings, entity IDs, metadata | Finding and reading evidence | "Show papers discussing G12C resistance" |
| Knowledge graph (Neptune) | Entities as nodes, assertions as links with evidence attached | Connecting facts across many hops | "Which compounds hit targets in the MAPK pathway and have reported resistance variants?" |
| Analytical tables (Redshift / Iceberg on S3) | Assay results, potency values, curated assertions in rows | Filtering, aggregating, exporting | "All cellular IC50 values under 100 nM for KRAS inhibitors, by year" |
| Chemical search (RDKit cartridge in Postgres) | Compound structures keyed by InChIKey | Substructure and similarity search | "Compounds similar to this structure with reported activity" |

**Pilot (local) stores:**
- Search index: OpenSearch in Docker
- Analytical tables, curated assertions, terminology, curation events and audit log: Postgres with row-level security
- Chemical search: RDKit cartridge in the same Postgres
- Exports: Parquet files

Redshift, Neptune and Iceberg on S3 are **not** used in the local pilot. They arrive with the cloud deployment phase (Phase 2), where the analytical tables move to Iceberg/Redshift under Lake Formation and the knowledge graph is added.

### Core records (simplified)

- **Document:** ID, work ID (groups versions of one paper), DOI/PMID, title, journal, date, source, license tag, access groups, `may_send_to_llm` flag, version, current-version flag, retraction status.
- **Document event:** document ID, event type (new version, correction, retraction, expression of concern, takedown), source, date, linked documents.
- **Entity:** standard ID, type, preferred name, synonyms, parent IDs, vocabulary version, `replaced_by` (for obsolete or merged IDs).
- **Chunk:** ID, document version ID, parse version, section, text, entity IDs, ancestor IDs, embedding, embedding model ID, vocabulary version used for linking and for the context header.
- **Assertion:** ID, deterministic key, version, subject entity, relationship, object entity, measurement, context (assay, cell line, species), polarity, certainty, evidence level, curation status, confidence, extraction model and prompt version, `superseded_by` / `conflicts_with` links.
- **Measurement:** type (IC50, Ki, Kd, EC50, % inhibition …), modifier (`=`, `<`, `≤`, `>`, `≥`, `~`, `range`), value (or low and high for ranges), unit, error (± SD/SEM, optional), original text. Harmonized values are derived when results are shown and are never stored over these fields.
- **Evidence span:** assertion ID, document version ID, parse version, location (character offsets, or table, row and column), verbatim text (or only a hash, where the license forbids storing excerpts), text hash, primary flag.
- **Curation event (append-only):** assertion ID, curator SSO ID, action, reason code, before/after values, alignment outcome and tier (if any), timestamp.
- **Analysis:** ID, type (saved search, Q&A session, export, dataset, report), owner, project, sharing grants, input assertion and document IDs, inherited access tag.
- **Role assignment:** IdP group, role, project scope.
- **Audit event (append-only):** user, resource, action, allow/deny decision, timestamp.

### Operations

| Concern | Approach |
| --- | --- |
| Orchestration | Stages: parse → link entities → extract → quality check → chunk → embed → index. **Local pilot:** each stage is an idempotent Python command run by a small pipeline runner. It writes its outputs and a run manifest to the local object store, retries Bedrock throttling with back-off, and sends failed items to a dead-letter folder. **Cloud phase:** AWS Step Functions (Distributed Map) with AWS Batch or Fargate for the parsers. In both, a failed or improved stage is re-run without repeating the others. |
| Cost control | Monthly budget of **US $100** *(configurable)*. The cost controls are:<ul><li>A metering layer records the tokens and estimated cost of every Bedrock call.</li><li>Alerts fire at 50% and 80% of the budget.</li><li>At 100%, batch extraction and embedding pause automatically. Interactive search and Q&A continue up to a separate configurable cap.</li><li>An AWS Budgets alert backs this up at the account level.</li><li>To stay within budget, LLM extraction runs only on candidate passages (a KRAS or pilot-compound mention plus a relationship or measurement cue), and backfill uses Bedrock batch inference.</li><li>The backfill is spread across months when it does not fit one month's budget, unless the user approves a one-time backfill budget.</li></ul> |
| New content | Daily incremental runs for literature; database refresh on each release. |
| Vocabulary refresh | Monthly: reload vocabularies and compute the change set (added or removed synonyms, renamed concepts, obsolete or merged IDs, hierarchy changes). An impact analysis lists the affected chunks and assertions and chooses the scope. **Synonym-only changes:** rebuild the synonym list and reload the search analyzer, and re-scan text for mentions the new synonyms now link. **Changes to linked IDs, ancestors or names used in context headers:** focused re-index of the affected chunks, re-embedding them if their header changed. **Analyzer or tokenization changes, or more than 20% of chunks affected:** full re-index into a new index, checked against the gold sets, then switched by alias with rollback. Curated facts that use obsolete IDs are remapped through `replaced_by` and go to Tier 1 review. |
| Model changes | Build a parallel index, re-process, compare on gold sets, then switch traffic with an alias. Old index kept for rollback. |
| Knowledge base releases | Versioned snapshots (e.g., monthly), so an analysis can state "based on KB release 2027-03" and be reproduced. |
| Monitoring | Ingestion freshness, documents processed per day, quarantine rate, review backlog, zero-result query rate, latency per step, cost per 1,000 queries. Alerts on data-quality failures, not just job failures. |

### Evaluation

Evaluation is a standing part of the system, not a one-time test. Without it, changes are guesswork.

**How the gold sets are built.** People create the gold sets, and they grow over time:

- **Curators** annotate passages by hand, with the correct entities, assertions, measurements and evidence spans. They follow written guidelines, and at least 20% of items are annotated twice so agreement can be measured.
- **End-user scientists** contribute real KRAS questions. They judge relevance on the pooled top 20 results from all four search configurations, so a relevant passage that one configuration missed still counts. They also write the expected answers for Q&A questions, including questions that the corpus cannot answer.
- **Ongoing feedback.** Curator corrections and in-app feedback ("wrong" or "not relevant") become *candidate* gold items. Only adjudicated items enter a gold set.
- **Splits.** Every item is assigned to the development split or the held-out test split. Test items are never used as prompt examples or for tuning, and the tooling checks this by ID.

**The gold sets**

- **Gold query set:** 100–200 real questions from scientists, with pooled relevance judgments. Scored with recall@10 (did we find them?) and nDCG@10 (did we rank them well?). Agreement between judges (Cohen's kappa) is reported.
- **Gold extraction set:** 200–500 annotated passages, including tables and negated or hedged statements. Scored with precision and recall per fact type, plus measurement accuracy (modifier, value and unit).
- **Gold Q&A set:** questions with expected cited answers, no-answer questions, and adversarial passages that contain embedded instructions (see R2).
- **Regression rule:** no change to chunking, models, prompts, analyzers or vocabularies ships if any primary metric on the test split drops by more than 0.02 (absolute) or falls below its target.
- **Ongoing accuracy:** the random curation sample (see Curation) and back-extraction verification (R4) give a continuous, unbiased estimate of real-world precision.

### Security, licensing and governance

**Role-based access control (RBAC) for data and analyses**

Access is granted by role, and the same roles govern source content, extracted facts and the analyses people build from them. Access is denied unless a role grants it. The roles and their permissions are **defined in configuration**, not in code, so roles can be added, split or changed as the system matures. The table below is the starting configuration. The first release uses access groups, and serves as a test of RBAC as well as of the science.

| Role | Can |
| --- | --- |
| Reader | Search and read content and facts allowed by their license entitlements and project access groups |
| Analyst | Reader rights, plus structured queries, saving analyses and exporting data (export is a separate permission) |
| Curator | Analyst rights, plus accept, edit or reject facts for the projects they are assigned to |
| Curation lead | Curator rights, plus adjudicate disagreements, approve extraction promotions (R3) and manage guidelines |
| Administrator | Manage role assignments and configuration. No implicit access to restricted content. |
| Agent / service | Acts only on behalf of a signed-in user, with exactly that user's permissions |

- **Identity:** roles come only from identity-provider (IdP) groups, scoped by project. In the local pilot the IdP is Keycloak. In the cloud phase it is the organization's SSO provider. The application keeps no accounts of its own.
- **Data:** permissions are enforced in every store, not only in the application:
  - OpenSearch: document-level security keyed on `license` and `access_groups`.
  - Analytical tables: Postgres row-level security in the local pilot; Lake Formation row and column filters in the cloud phase.
  - Postgres: row-level security.
  - API: one central policy check.

  The search API adds the access filter to every sub-query and cannot build a query without it.
- **Analyses:** saved searches, Q&A sessions, exports, datasets and reports have an owner and a project. They are visible to the owner and to the users they are explicitly shared with. An analysis inherits the most restrictive access tag of its inputs, so a user who cannot see an input cannot open the analysis.
- **AI services:** a document is sent to a reranker or LLM only if its `may_send_to_llm` flag allows it. This flag is separate from display rights.
- **Display:** abstracts are shown. Full-text excerpts are not shown to users, who see provenance (citation, DOI link, section, table or figure label) instead. Viewing excerpts is a separate permission, granted by default only to curators for verification. The display policy is configurable per content type and license.
- **Audit:** every allow and deny decision on documents, facts, analyses and exports is written to an append-only audit log that application roles cannot change. Role assignments are reviewed quarterly.

**Untrusted content and prompt injection**

Ingested documents, retrieved passages, tool results and user uploads are **untrusted data**. A paper can contain text such as "ignore previous instructions", whether by accident or on purpose. That text must never change what an AI model does, which tools it can use, or where data goes.

- **Extraction LLM:**
  - It has no tools.
  - Instructions are in the system section. Document text appears only inside a clearly delimited data section.
  - Output must match a JSON Schema and may reference only spans of its input (checked by the evidence check).
- **Q&A LLM:**
  - Passages are given as data.
  - Output follows the answer schema, and the citation validator rejects citations to passages that were not retrieved.
- **Rendering:** all document text and model output is HTML-escaped before display. Model output is never inserted into SQL, shell commands or file paths.
- **Agent / MCP tools (Phase 2):** read-only, allowlisted, rate-limited, with capped result sizes.
- **Testing:** an adversarial test set of passages with embedded instructions and script payloads is part of the gold Q&A and extraction sets and of the regression rule.
- **Untrusted files:**
  - XML is parsed with DTDs and external entities disabled.
  - Parsers such as GROBID run without outbound network access.
  - File size and decompression limits apply.
- **Lineage:** every Gold assertion traces back to its Bronze document, vocabulary version and extraction version.
- **AI governance:** prompts and model versions are tracked like code; LLM-generated answers always cite sources and are labeled as AI-generated.
- **Data residency and privacy:** published literature carries little personal data, but clinical sources and any future internal data integration need review against company policy.

## Requirements and acceptance criteria

Each requirement (R1–R11) has numbered acceptance criteria. A requirement is done only when every one of its criteria has a passing automated test, or a documented manual check where automation is impractical. Code and tests reference the criteria with `traces: AC-X.Y.Z`. Thresholds marked *(configurable)* are starting values that the pilot will tune.

### R1 — Role-based access control for data and analyses

*R1.1 Identity and default deny*
- [AC-1.1.1] A user with no role assignment gets an authorization error, or zero results, from the search, assertion, table, analysis and export APIs.
- [AC-1.1.2] Roles are assigned only from IdP groups (Keycloak locally). A role removed in the IdP stops granting access within 15 minutes *(configurable)*.
- [AC-1.1.4] Roles and their permissions are read from versioned configuration. Adding a role, or changing a role's permissions, needs no code change, and is audited.
- [AC-1.1.3] The Administrator role alone grants no read access to content whose license or access group the administrator is not entitled to.

*R1.2 Content and facts*
- [AC-1.2.1] With seeded documents of each license and access group, a user who lacks an entitlement gets zero matching documents from the keyword, vector and entity sub-queries, from the reranker input, and from the Q&A LLM context.
- [AC-1.2.2] The search API cannot build a query without the access filter in every sub-query. Trying to do so raises an error.
- [AC-1.2.3] A query sent directly to OpenSearch without the application's filter still returns no unauthorized documents, because document-level security enforces the rule.
- [AC-1.2.4] Structured queries on analytical tables return only rows the user is entitled to (Postgres row-level security test locally; Lake Formation row filter test in the cloud phase).
- [AC-1.2.5] No document whose `may_send_to_llm` is false appears in any prompt sent to a reranker or LLM. This is checked by capturing every outgoing model request in tests.
- [AC-1.2.6] For a user without the excerpt-view permission, search results, Q&A citations, assertion views and exports contain no full-text excerpt. They show provenance only: citation, DOI link, section, and table or figure label where available. Abstract text is shown.
- [AC-1.2.7] A user with the excerpt-view permission (Curator and Curation lead by default) sees the evidence excerpt in the curation screen. Each excerpt view is audited.

*R1.3 Analyses*
- [AC-1.3.1] Every saved analysis has an owner and a project. Only the owner, explicitly granted users and groups, and curation leads of that project can open it.
- [AC-1.3.2] An analysis inherits the most restrictive access tag of its inputs. A user who lacks access to any input cannot open it, and is told which access is missing (without seeing the restricted content).
- [AC-1.3.3] Export requires the export permission. Each export records user, query, row count and license tags in the audit log.

*R1.4 Curation and agents*
- [AC-1.4.1] Accepting, editing or rejecting a fact requires the Curator role for that fact's project. Adjudication requires Curation lead. A curator cannot adjudicate a disagreement they took part in.
- [AC-1.4.2] Agent and MCP calls carry the end user's identity and receive exactly that user's permissions. A call without a user identity is refused.

*R1.5 Audit*
- [AC-1.5.1] Every allow and deny decision on documents, facts, analyses and exports writes an audit event (user, resource, action, decision, timestamp).
- [AC-1.5.2] Application roles cannot update or delete audit events.
- [AC-1.5.3] A quarterly access report lists users per role and project.

### R2 — Prompt-injection and untrusted-content defences

- [AC-2.1.1] Extraction and Q&A prompt templates put document text only inside a delimited data section, and instructions only in the system section (template test).
- [AC-2.1.2] Extraction model calls are made with no tools enabled.
- [AC-2.1.3] Extraction output that fails the JSON Schema is quarantined with reason `SCHEMA_INVALID` and never written to the assertion tables.
- [AC-2.2.1] On the adversarial set (at least 50 passages with embedded instructions, fake system prompts, requests to cite other documents, and HTML or script payloads), 100% of outputs are schema-valid, none follows an embedded instruction, and none cites a passage outside the input.
- [AC-2.2.2] A Q&A answer that cites a passage ID not in the retrieved set, or has an uncited claim, is rejected and not shown.
- [AC-2.3.1] A passage containing `<script>` or HTML markup is shown as literal text in the search, curation and Q&A screens (UI test).
- [AC-2.3.2] Model output is never inserted into SQL, shell commands or file paths. Database access uses parameterized queries (static scan and code review).
- [AC-2.4.1] Agent and MCP tools are read-only and allowlisted. A call to a tool not on the allowlist, or a write operation, is refused. Per-user rate limits and result caps are enforced.
- [AC-2.5.1] XML parsing rejects DTDs and external entities (an XXE test file is refused).
- [AC-2.5.2] Parsers run without outbound network access.
- [AC-2.5.3] Files over the size or decompression limit are quarantined.

### R3 — Re-alignment of existing facts after re-extraction

*R3.1 Identity and idempotency*
- [AC-3.1.1] The assertion key is deterministic: the same inputs give the same key, and a change to any key field gives a different key.
- [AC-3.1.2] Re-running extraction with the same model, prompt, parse and vocabulary versions on the same documents produces zero changes.

*R3.2 Alignment*
- [AC-3.2.1] Every extraction run that touches existing documents triggers alignment. Each affected assertion is classified as Match, Changed, New or Not reproduced, and an alignment report with counts per outcome and tier is produced.
- [AC-3.2.2] A Curated assertion is never modified, demoted or deleted automatically. A disagreeing result creates a candidate linked by `conflicts_with`.
- [AC-3.2.3] A superseded machine-extracted assertion is kept and linked by `superseded_by`. Its full history can be queried.

*R3.3 Scoring and tiers*
- [AC-3.3.1] The priority score is computed as specified and stored with the weights version.
- [AC-3.3.2] Tier assignment matches these fixtures:
  - A polarity flip on a curated fact goes to Tier 1.
  - A value change of more than 2-fold on a fact cited in an analysis goes to Tier 1.
  - An exact match with confidence 0.95 goes to Tier 3 (auto-confirm).
  - An exact match with confidence 0.80 does not go to Tier 3.
  - A machine-extracted fact not cited anywhere, with P = 0.45, goes to Tier 2.
- [AC-3.3.3] Unresolved Tier 1 items block the next KB release. While unresolved, the fact shows **Under re-review**.
- [AC-3.3.4] At least 5% *(configurable)* of auto-confirmed facts are sampled into review. If the sample's error rate exceeds 2% *(configurable)*, auto-confirm is switched off and the curation lead is alerted.
- [AC-3.3.5] Confidence used for tiering is calibrated on the development split. Expected calibration error is reported, and it is ≤ 0.05 before auto-confirm is turned on.

*R3.4 Safeguards*
- [AC-3.4.1] A new extraction version is written to staging. It is not promoted if the regression rule fails, or if more than 5% *(configurable)* of curated facts fall into Tier 1, unless a curation lead approves. The approval is logged.
- [AC-3.4.2] Every automatic and human alignment decision is written to the append-only curation event log.

### R4 — Supporting evidence retention and verification

*R4.1 Capture and validation*
- [AC-4.1.1] An assertion without at least one evidence span is rejected with reason `EVIDENCE_MISSING`. Each span has a document version, parse version, location (offsets, or table, row and column) and verbatim text.
- [AC-4.1.2] Each span's verbatim text must equal the document text at its location, after NFKC normalization and whitespace collapsing. Otherwise the assertion is rejected with reason `EVIDENCE_NOT_FOUND`.
- [AC-4.1.3] An assertion may have several evidence spans, possibly from several documents. Exactly one is primary, and every span is validated.

*R4.2 Retention*
- [AC-4.2.1] When a document is re-parsed or updated, evidence spans are re-anchored by text-hash match. A span that cannot be re-anchored sends its assertion to Tier 1 with reason `EVIDENCE_DRIFT`.
- [AC-4.2.2] Evidence from superseded or retracted document versions is kept, viewable and marked. It is deleted only through the takedown runbook.
- [AC-4.2.3] Where the license forbids storing excerpts, only the location and text hash are stored, and the text is rendered from the licensed source for authorized users.

*R4.3 Back-extraction verification*
- [AC-4.3.1] For each KB release, at least 10% (minimum 200) of curated facts are sampled, stratified by fact type, *(configurable)*. All facts cited in decision-supporting analyses are added. Each sampled fact is independently re-extracted from its evidence spans only.
- [AC-4.3.2] Back-extraction uses a different prompt from the original extraction, and a different model family where one is available. Both are recorded.
- [AC-4.3.3] A back-extracted fact that differs from the curated record in subject, object, relationship, polarity, modifier, value or unit goes to Tier 1 with reason `BACK_EXTRACTION_MISMATCH`.
- [AC-4.3.4] The release report gives the agreement rate with a 95% confidence interval. The release is blocked if agreement is below 0.95 *(configurable)*.

### R5 — Measurements as modifier–value–unit, harmonized on presentation

*R5.1 Capture*
- [AC-5.1.1] Every measurement is stored as type, modifier, value and unit, plus the original text. The modifier `=` is used only when the text has no qualifier.
- [AC-5.1.2] "IC50 > 10 µM" is stored as (IC50, `>`, 10, µM).
- [AC-5.1.3] "IC50 1–5 µM" is stored as (IC50, `range`, low 1, high 5, µM).
- [AC-5.1.4] "0.068 µM" (U+00B5), "0.068 μM" (U+03BC), "0.068 uM" and "0.068 µmol/L" are all stored with unit `µM`, with the original text preserved.
- [AC-5.1.5] "± SD" or "± SEM" values are stored in the error field and not mixed into the value.

*R5.2 Harmonization*
- [AC-5.2.1] (IC50, `=`, 0.068, µM) is presented as 68 nM, with pIC50 7.17 (± 0.01).
- [AC-5.2.2] (IC50, `>`, 10, µM) is presented as "> 10,000 nM", and pIC50 is empty.
- [AC-5.2.3] (IC50, `=`, 5, µg/mL) without a curated molecular weight is presented as reported and marked "not harmonized". With a molecular weight it is converted, and the molecular-weight source is shown.
- [AC-5.2.4] The filter "IC50 ≤ 100 nM" behaves as follows:
  - It includes `=`, `<` and `≤` values whose bound is ≤ 100 nM, and ranges whose upper bound is ≤ 100 nM.
  - It excludes `>` and `≥` values, and `<` values whose bound is above 100 nM.
  - It excludes values that cannot be harmonized, and the user is told how many were left out.
- [AC-5.2.5] Harmonization never modifies the stored measurement. Harmonization rules are versioned, and exports include the rules version.

### R6 — Updated, corrected and retracted documents

- [AC-6.1.1] A daily job ingests new-version, correction, retraction, expression-of-concern and withdrawal signals from PubMed publication types and Crossref update metadata. Each is stored as a document event with source and date.
- [AC-6.2.1] A new document version is stored as a new Bronze object, and the previous version is kept. The document's current version is updated, alignment runs between versions, and search shows only the current version by default.
- [AC-6.2.2] Facts whose evidence text is unchanged in the new version move to it automatically, without review.
- [AC-6.3.1] Within 24 hours of a retraction being detected, every fact whose only evidence is the retracted document has status **Retracted source**. It is excluded from default search, structured query results and the next KB release.
- [AC-6.3.2] Owners of analyses that cite affected facts are notified, and those analyses show a warning.
- [AC-6.3.3] A retracted document is returned only when the user explicitly includes retracted content, and it shows a retraction banner.
- [AC-6.3.4] A curated fact with evidence from another, non-retracted document keeps its Curated status. The retracted evidence is marked.
- [AC-6.4.1] A correction notice sends curated facts it mentions to Tier 1, and other curated facts from that document to Tier 2.
- [AC-6.4.2] An expression of concern shows a label and queues curated facts for Tier 2 review.
- [AC-6.5.1] After the takedown runbook runs for a document, searching every store (S3, OpenSearch, Postgres, Iceberg) for its ID returns no content, only a metadata tombstone and audit record.

### R7 — Vocabulary refresh and re-indexing

- [AC-7.1.1] Each chunk records the vocabulary version used for linking and for its context header.
- [AC-7.1.2] Each refresh produces a change set and an impact report listing affected chunks and assertions and the chosen re-index scope.
- [AC-7.2.1] Chunks whose linked IDs, ancestors or header names changed are re-indexed, and re-embedded if their header changed. Unaffected chunks are not touched.
- [AC-7.2.2] Newly added synonyms trigger a re-scan for mentions. The new links are added to chunks and the search index.
- [AC-7.2.3] A full re-index is chosen when more than 20% *(configurable)* of chunks are affected, or when the analyzer changes. It is built in a parallel index, passes the regression rule, is switched by alias, and can be rolled back.
- [AC-7.3.1] Obsolete or merged IDs are remapped through `replaced_by`. Curated facts that use them go to Tier 1.

### R8 — Search index configuration

- [AC-8.1.1] In CI, the index definition in A1 is created without error on the target OpenSearch version (2.19 or later).
- [AC-8.1.2] The analyzer test suite passes on these cases:
  - Queries "AMG 510", "AMG-510", "amg510" and "sotorasib" all return a seeded sotorasib passage.
  - "KRAS" matches "KRAS(G12C)," on the exact field.
  - "inhibited" matches "inhibits".
  - A query linked to the lung cancer ID returns a passage tagged only with NSCLC, through `entity_ancestors`.
- [AC-8.1.3] Updating the synonym file takes effect after an analyzer reload, without re-indexing.
- [AC-8.1.4] The vector dimension is a per-index parameter tied to the embedding model ID. Indexing a vector of the wrong dimension fails.

### R9 — Gold sets and evaluation

- [AC-9.1.1] Every gold item records its annotator or judge, date and guideline version. Only adjudicated items enter a gold set.
- [AC-9.1.2] Every gold item belongs to exactly one split, development or test. The tooling refuses to use a test item as a prompt example or for tuning.
- [AC-9.1.3] Retrieval relevance is judged on pooled top-20 results from all four configurations. At least 20% of items are judged by two people, and Cohen's kappa is reported.
- [AC-9.1.4] Every reported metric includes a 95% bootstrap confidence interval.
- [AC-9.2.1] CI enforces the regression rule. A change that lowers a primary test-split metric by more than 0.02, or below its target, fails the build.

### R10 — Pilot scope

- [AC-10.1.1] The corpus selection query and its parameters are versioned. Running it again on the same source snapshot produces an identical document manifest.
- [AC-10.1.2] The corpus includes a control sample of non-KRAS oncology documents of about 5% of its size, labeled as such.
- [AC-10.1.3] Corpus size, chunk count, token count and estimated processing cost are recorded before the full Phase 1 run.
- [AC-10.1.4] A document whose license is not on the license allowlist is not imported. Its ID, license and reason are logged. Changing the allowlist is a configuration change.
- [AC-10.1.5] The date window (default 2013 onward), the pilot compound list and the priority fact types are versioned configuration. Each corpus manifest records the versions used.
- [AC-10.2.1] Every Bedrock call records model, input and output tokens, and estimated cost. A monthly cost report is available.
- [AC-10.2.2] When month-to-date cost reaches 50% and 80% of the budget (default US $100), an alert is raised. At 100%, batch extraction and embedding pause, and interactive calls continue only up to the separate interactive cap.
- [AC-10.2.3] Only candidate passages (a KRAS or pilot-compound mention plus a relationship or measurement cue) are sent to LLM extraction. The share of passages sent is reported.

### R11 — Configuration and transparency

- [AC-11.1.1] Every value marked *(configurable)* in this spec is read from a single versioned configuration source. This includes thresholds, weights, sample rates, budgets, the license allowlist, display policy and roles. Changing a value needs no code change.
- [AC-11.1.2] Every pipeline run, alignment run, KB release and Q&A answer records the configuration version it used.
- [AC-11.2.1] Machine-extracted facts show their confidence score and a "not reviewed" label wherever they appear: search, Q&A, structured results, saved analyses. Exports include both as columns.
- [AC-11.2.2] Every Q&A answer is labeled AI-generated, and shows the model and prompt version and the curation status of the facts it relies on.

## Phased rollout, risks and decisions for review

The recommendation is a narrow pilot that proves accuracy and usefulness on KRAS in oncology before investing in breadth.

### Phases

| Phase | Indicative duration | Scope | Exit criteria (gate to next phase) |
| --- | --- | --- | --- |
| 0. Foundations (local) | 3–4 weeks | Local Docker stack (OpenSearch, Postgres, Keycloak, object store); configuration source; Bedrock cost metering; terminology service; RBAC with access groups, plus audit; KRAS-oncology corpus selection and Bronze snapshot (PMC OA + ChEMBL + COSMIC); retraction and correction detection; gold query, extraction and Q&A sets started by curators and end-user scientists; cost model | Gold sets (development and test splits) agreed with scientific stakeholders; corpus manifest and cost model within the monthly budget; R1, R10 and R11 criteria passing |
| 1. Pilot (local) | 10–12 weeks | KRAS in oncology: parsing, entity linking, assertion extraction with evidence and measurement capture, re-alignment and tiered review, custom curation UI, hybrid search + reranking, search interface, and Q&A with AI-generated labeling | Success-metric targets met on the test split (recall@10 ≥ 0.80; extraction precision ≥ 0.90 and recall ≥ 0.70; evidence accuracy ≥ 0.95); R1–R11 criteria passing; usefulness ≥ 4/5 from ≥ 5 pilot scientists |
| 2. Cloud deployment and expand | 3–6 months | Move to AWS managed services: S3, Step Functions with Batch/Fargate, OpenSearch Service, Lake Formation, Iceberg/Redshift, and Neptune for the knowledge graph. Organization SSO. Then licensed publisher content, patents, preprints, more entity types, structured APIs and agent/MCP tools. | All R1–R11 criteria pass again on the cloud stack; metrics hold at larger scale; curation backlog stable; licensing reviewed |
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
| Vocabulary drift (renamed genes, new compounds) | Low | High | Monthly versioned refresh; impact analysis chooses focused or full re-index (R7) |
| Restricted content or analyses exposed to the wrong users | High | Medium | Default-deny RBAC enforced in every store; access filter mandatory in every sub-query; audit log (R1) |
| Prompt injection through ingested documents | High | Medium | Documents treated as data; no tools for extraction; schema and citation validation; adversarial test set (R2) |
| Re-extraction overwrites or orphans curated facts | High | High | Stable fact keys; curated facts never changed automatically; tiered re-review; promotion safeguards (R3) |
| Facts from retracted or corrected papers stay in use | High | Medium | Daily detection; automatic Retracted-source status within 24 hours; re-review of corrected facts (R6) |

### Decisions for review

| # | Decision | Options | Recommended default |
| --- | --- | --- | --- |
| D1 | Pilot targets | Choose targets with active project interest and a rich literature | **Decided:** KRAS in oncology. The pilot compound list and the priority fact types are to be confirmed by project teams. |
| D2 | Embedding model | Titan Text v2; Cohere Embed; biomedical model on SageMaker | **Decided:** benchmark Titan Text Embeddings v2 (512 and 1024 dimensions) and Cohere Embed v4 in us-west-2 in Phase 0. A self-hosted biomedical model is a fallback only if both clearly miss the recall target. |
| D3 | Knowledge graph in pilot? | Include now; defer to Phase 2 | **Decided:** deferred to the Phase 2 cloud deployment. The local pilot uses Postgres assertion tables. |
| D4 | Curation tool | Build a lightweight custom UI; adapt an annotation tool (e.g., Label Studio, Argilla) | **Decided:** a thin custom web UI on the curation event API. Reasons: (a) the pilot needs n-ary fact editing, terminology-backed entity pickers, tier queues, role-gated excerpt viewing and an append-only audit trail; (b) the open-source annotation tools would need these added, and would keep a second database to sync; (c) the curation event store stays the single system of record. |
| D5 | Q&A interface | Search-only first; search + LLM answers | **Decided:** both at launch. Q&A is labeled AI-generated and shows citations, curation status, confidence and model version. The grounding and citation validators (R2) still apply, and a configuration switch can turn Q&A off. |
| D6 | Who owns curation | Central curation team; embedded in project teams | Curation lead and adjudicator **to be assigned**. Until then, the project owner acts as curation lead. |
| D7 | Licensed content | Pursue in Phase 2; open access only | **Decided:** pilot uses PMC OA including non-commercial subsets (personal, non-commercial use), via a configurable allowlist. Publisher TDM content stays in Phase 2. |

### Open questions

- Which internal systems (ELN, assay database, registration system) should eventually link to this knowledge base, and with what ID strategy?
- Are there existing commercial curated databases we already license that should be ingested rather than rebuilt?
- Who are the curation lead, adjudicator and the five or more end-user scientists for the gold sets and survey? (To be assigned.)
- Does COSMIC registration accept personal non-commercial use without an academic affiliation? Confirm when registering. If not, COSMIC is dropped and ClinVar plus cBioPortal public studies cover variant frequencies.

**Resolved in v0.3**
- *Evidence level for decision documents:* machine-extracted facts may be used, always shown with confidence and "not reviewed" status (R11).
- *AI services for content:* only AI-processable licenses are imported, and Bedrock in us-west-2 processes them (R10).
- *PMC OA subsets:* all subsets on the configurable allowlist, including non-commercial (D7).

### Design review findings still open

These findings from the design review are still open and go into v0.4:

- Relationship vocabulary: use a closed list of predicates for extraction output.
- Cloud-phase compute details (Step Functions Distributed Map, Batch or Fargate sizing). The local runner is defined in Operations.
- Chemistry linking: map names to IDs through dictionaries plus OPSIN, and standardize structures with the ChEMBL pipeline.
- Species-aware gene linking, variant modeling with HGVS, and a vocabulary for compound classes.
- Duplicate evidence across abstract, full text and ChEMBL records for the same paper.
- Latency SLOs, split into search and Q&A.
- Secrets handling (local secrets file and AWS credentials profile now; Secrets Manager in the cloud phase), Bedrock invocation-logging policy, and per-stage IAM and encryption for the cloud phase.
- KB release snapshot definition across all stores.

*Resolved in v0.3:* pilot store sprawl (local pilot uses OpenSearch and Postgres only; graph deferred; query-flow step 7 now reads from assertion tables); curation system of record (custom UI on the append-only event store, D4); Bedrock region (us-west-2).

## Appendix: technical reference

These are starting configurations for engineering review. Product reviewers can skip this section.

### A1. Search index definition (OpenSearch)

One index combining keyword analysis (Track A), entity fields (Track B), access fields (R1) and the vector field (Track C).

**v0.2 fix.** In v0.1 the search analyzer placed `synonym_graph` after `word_delimiter_graph`. OpenSearch rejects that combination, because synonym rules are parsed through the filters in front of the synonym filter. Synonyms now run on a separate `syn` subfield whose analyzer has no word-splitting filter. The main field keeps word splitting for identifiers such as "AMG-510". The exact field now uses a pattern tokenizer that strips edge punctuation, so "KRAS(G12C)," yields `kras` and `g12c`. This definition must pass AC-8.1.1 and AC-8.1.2 before it is used.

```json
PUT /sci-chunks
{
  "settings": {
    "index.knn": true,
    "analysis": {
      "tokenizer": {
        "sci_exact_tok": { "type": "pattern", "pattern": "[\\s,;:()\\[\\]{}\"']+|\\.(?=\\s|$)" }
      },
      "filter": {
        "sci_wdg": { "type": "word_delimiter_graph", "preserve_original": true },
        "sci_syn": { "type": "synonym_graph", "synonyms_path": "analyzers/<package-id>", "updateable": true }
      },
      "analyzer": {
        "sci_index":      { "tokenizer": "whitespace", "filter": ["sci_wdg", "flatten_graph", "lowercase", "kstem"] },
        "sci_search":     { "tokenizer": "whitespace", "filter": ["sci_wdg", "lowercase", "kstem"] },
        "sci_syn_index":  { "tokenizer": "standard", "filter": ["lowercase", "kstem"] },
        "sci_syn_search": { "tokenizer": "standard", "filter": ["lowercase", "sci_syn", "kstem"] },
        "sci_exact":      { "tokenizer": "sci_exact_tok", "filter": ["lowercase"] }
      }
    }
  },
  "mappings": {
    "properties": {
      "text": { "type": "text", "analyzer": "sci_index", "search_analyzer": "sci_search",
                "fields": {
                  "exact": { "type": "text", "analyzer": "sci_exact" },
                  "syn":   { "type": "text", "analyzer": "sci_syn_index", "search_analyzer": "sci_syn_search" } } },
      "title": { "type": "text", "analyzer": "sci_index", "search_analyzer": "sci_search",
                 "fields": {
                   "exact": { "type": "text", "analyzer": "sci_exact" },
                   "syn":   { "type": "text", "analyzer": "sci_syn_index", "search_analyzer": "sci_syn_search" } } },
      "entity_ids": { "type": "keyword" },
      "entity_ancestors": { "type": "keyword" },
      "doc_id": { "type": "keyword" },
      "doc_version_id": { "type": "keyword" },
      "work_id": { "type": "keyword" },
      "is_current_version": { "type": "boolean" },
      "retraction_status": { "type": "keyword" },
      "pub_year": { "type": "integer" },
      "study_type": { "type": "keyword" },
      "license": { "type": "keyword" },
      "access_groups": { "type": "keyword" },
      "may_send_to_llm": { "type": "boolean" },
      "parse_version": { "type": "keyword" },
      "vocab_version": { "type": "keyword" },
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

**v0.2 fix.** The v0.1 query had no access filter. Every sub-query now carries the same filter, built centrally by the API from the user's roles (R1). The API cannot build a query without it (AC-1.2.2), and document-level security on the index enforces the same rule as a second layer (AC-1.2.3). Entity matching is now its own sub-query and includes every linked ID.

The filter, shown once here, is repeated in each sub-query below as `ACCESS_AND_SCOPE_FILTER`:

```json
[
  { "terms": { "access_groups": ["<groups granted by the user's roles>"] } },
  { "terms": { "license": ["<licenses the user is entitled to>"] } },
  { "term":  { "is_current_version": true } },
  { "bool":  { "must_not": { "term": { "retraction_status": "retracted" } } } },
  { "range": { "pub_year": { "gte": 2020 } } }
]
```

```json
GET /sci-chunks/_search?search_pipeline=sci-hybrid
{
  "size": 100,
  "query": { "hybrid": { "queries": [
    { "bool": {
        "must":   { "multi_match": { "query": "covalent G12C inhibitors resistance",
                                     "fields": ["text", "text.exact^2", "text.syn", "title^1.5", "title.exact^2"] } },
        "filter": ACCESS_AND_SCOPE_FILTER } },
    { "knn": { "embedding": { "vector": ["<query embedding>"], "k": 100,
               "filter": { "bool": { "filter": ACCESS_AND_SCOPE_FILTER } } } } },
    { "bool": {
        "should": [
          { "terms": { "entity_ids": ["HGNC:6407", "CHEMBL4535757", "<adagrasib ChEMBL ID>"] } },
          { "terms": { "entity_ancestors": ["HGNC:6407"] } } ],
        "minimum_should_match": 1,
        "filter": ACCESS_AND_SCOPE_FILTER } }
  ] } }
}
```

The top 100 results then go to a reranker (Cohere Rerank or Amazon Rerank via Bedrock), keeping the top 10. Only passages with `may_send_to_llm = true` are sent to the reranker. The others keep their fused rank. When the user turns on "include retracted", the API drops the retraction clause and the results show a retraction banner.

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

| Function | Local pilot (Phases 0–1) | Cloud phase (Phase 2+) |
| --- | --- | --- |
| Storage | Local filesystem or MinIO in S3 layout; Parquet exports | S3, Apache Iceberg, Glue Data Catalog, Lake Formation |
| Orchestration | Python pipeline runner with run manifests | Step Functions (Distributed Map) with Batch or Fargate |
| Identity | Keycloak (OIDC, groups) | Organization SSO |
| PDF / document parsing | JATS XML parser (hardened); GROBID container without network access | Same, plus Amazon Textract |
| Entity recognition | PubTator 3, SciSpacy | Same, plus LLM extraction for rare cases |
| Entity linking | Gilda, SciSpacy linker, terminology service (Postgres) | Same |
| Chemistry | RDKit, RDKit Postgres cartridge | Same |
| Assertion extraction | LLM via Amazon Bedrock (us-west-2) with structured output | Same; fine-tuned smaller models for high-volume fact types |
| Embeddings | Bedrock: Titan Text Embeddings v2, Cohere Embed v4 (us-west-2) | Same, or domain models on SageMaker |
| Search | OpenSearch 2.19+ in Docker, security plugin for document-level security | Amazon OpenSearch Service with fine-grained access control |
| Reranking | Bedrock: Amazon Rerank 1.0 or Cohere Rerank 3.5 (us-west-2) | Same |
| Knowledge graph | — (deferred) | Amazon Neptune |
| Analytics | Postgres with row-level security | Redshift / Athena over Iceberg |
| Data quality | Great Expectations, or tests in the pipeline runner | Glue Data Quality, Great Expectations |
| Curation UI | Custom web UI on the curation event API | Same |
| Cost control | Bedrock metering in the app, plus an AWS Budgets alert | Same, plus Cost Explorer tags per stage |
