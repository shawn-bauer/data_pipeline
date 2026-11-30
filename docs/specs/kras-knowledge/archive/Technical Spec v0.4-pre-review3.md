# Scientific Knowledge Curation & Semantic Search — Technical Spec

Nov 22, 2026 · @Shawn

This is a draft (v0.4) spec for a platform that turns published articles and public scientific databases into curated, searchable knowledge. It is written so product managers, scientists and engineers can review the same document.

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

**What changed in v0.4** (in response to the v0.3 design review and owner decisions)

| Change | Where |
| --- | --- |
| Identity propagation: the user's identity reaches OpenSearch and Postgres, so per-user rules actually apply; a separate pipeline service identity | Security; R1.6 |
| Non-commercial entitlement: non-commercial content and COSMIC are visible only to users who attest non-commercial use | Security; R1.7 |
| Search runs the keyword, vector and entity searches separately and fuses them in the API. This avoids a reported bug when document-level security is combined with hybrid queries. | Query flow; A3; R13 |
| Two-key fact identity (pairing key per document, fact key across documents); LLM response cache for reproducible re-runs; complete severity table and tier order | Re-alignment; R3 |
| Output guardrails: provenance on every claim, a limitations notice, user actions, no long verbatim copying of hidden text | Output guardrails; R14 |
| Every acceptance criterion tagged with its phase ([P0], [P1], [P2]); phase gates use the tags | Requirements; Phases |
| Regression rule has a "no regression" mode until targets are met | Evaluation; R9 |
| Budget: total cap of batch plus interactive spending, a one-time backfill exception, and limits on re-extraction | Operations; R10 |
| Species: mouse and other non-human studies included | Pilot scope; R10, R12 |
| A second discovery path searches titles, abstracts and MeSH terms. Titles and abstracts are extracted as evidence in the first release. | Pilot scope; R10 |
| New requirements for parsing, linking, quality gates, chunking, search and Q&A | R12, R13 |
| Closed predicate list, chemistry linking, variant model, duplicate evidence, secrets, KB release snapshot, latency targets | Step 3, Step 4, Operations; R11–R13 |

**Decisions recorded (v0.3–v0.4)**

| Topic | Decision |
| --- | --- |
| Use context | Personal, non-commercial research workflow. **Initially the owner only; other users later.** Non-commercial content and COSMIC data are visible only to users who hold the non-commercial entitlement (R1.7). |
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
| Budget | US $100 per month **total** (batch plus interactive), plus a **one-time backfill exception** (default cap US $800). Both are configurable. |
| Species | Mouse and other non-human studies included, with a species qualifier on every fact |
| Output guardrails | AI answers and results show provenance on every claim, a limitations notice and the actions a user can take. Long verbatim copying of text users cannot see is blocked (R14). |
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

AI calls go to Amazon Bedrock in **us-west-2**.

**Cloud footprint of the local pilot.** Bedrock batch inference reads its input from S3 and writes its output to S3, so the pilot keeps one S3 bucket in us-west-2 for batch input and output, with these settings:
- SSE-KMS encryption
- a 7-day lifecycle expiry
- access only from the pilot's IAM role

Bedrock model-invocation logging is turned off. Credentials are short-lived (IAM Identity Center profile), with no long-lived access keys. The IAM policy allows only invoking the listed models in us-west-2 and reading and writing that one bucket. Local service passwords come from a gitignored `.env` file copied from `.env.example`. The OpenSearch demo security configuration and demo certificates are not used.

A later phase deploys the same design on AWS managed services: S3, Glue, Step Functions, OpenSearch Service, Lake Formation, Redshift and Neptune. Service names in this spec are AWS. The local equivalents are listed in Appendix A7.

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

The platform succeeds if scientists trust its answers enough to use them in research decisions. Every goal below serves that.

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
| Usefulness | Structured survey of pilot users after answering real questions | Every pilot user rates usefulness ≥ 4 of 5 (the owner first; at least 5 users once others are onboarded) |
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
- Duplicates are detected across sources. A preprint and its later journal version share one work ID and are not double-counted. The abstract and full text of the same paper are one work. A ChEMBL activity record whose source DOI matches an ingested work is attached to the same fact as corroborating evidence (type `database_record`), not counted as a separate fact. Evidence counts report independent works.
- **Non-commercial entitlement.** Content under non-commercial licenses, and data derived from COSMIC, is visible only to users in the non-commercial entitlement group. A user joins that group only after recording that their use is non-commercial (R1.7). This keeps the pilot's licenses valid as other users are onboarded, including anyone who might use the system for employer or commercial work.
- **Every document carries a license tag** (e.g., `CC-BY`, `CC-BY-NC`, `publisher-TDM-internal`). Downstream steps use this tag to decide what can be stored, shown to users or sent to external AI services.
- **Only AI-processable content is imported.** A configurable license allowlist lists the licenses that allow AI processing for this use. A document whose license is not on the list is not imported. It is logged with its ID and license, so the decision can be revisited. As a result, every ingested document may be sent to Bedrock.
- **Display policy is set per content type and license.** Abstracts and metadata are shown, including evidence sentences taken from titles and abstracts. Full-text excerpts are stored for processing and verification but are not shown to users. Users see provenance instead: citation, DOI link, section, and table or figure label where available. The policy is configurable, so excerpt display can later be turned on for licenses that allow it.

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
| Literature | PubMed records and PMC Open Access full text, **published 2013 or later** *(configurable)*, found by **any** of the discovery paths below. The selected set is their union, after duplicates are removed. |
| Path 1: PubTator annotations | Included when (a) PubTator annotates KRAS in **any species**, **and** (b) a cancer concept is annotated (MeSH Neoplasms tree, mapped to MONDO). KRAS in any species means human KRAS (NCBI Gene 3845, HGNC:6407), mouse Kras (NCBI Gene 16653), or another ortholog mapped to HGNC:6407. Also included: records with a cancer concept that mention a pilot compound whose primary mechanism is KRAS or RAS. Broadly used compounds tested in KRAS assays (for example MEK, EGFR or SHP2 agents) do not pull in papers on their own. |
| Path 2: Title, abstract and MeSH | Run on the **local PubMed baseline and update files**, so it is reproducible and needs no external API. A record is included when both conditions hold:<ul><li>**(a) KRAS:** its title or abstract matches a KRAS term, **or** its MeSH headings or supplementary concepts include a KRAS-related term.</li><li>**(b) Cancer:** a cancer MeSH heading (Neoplasms tree), or a cancer term in its title or abstract.</li></ul>The KRAS terms are generated from the terminology service and versioned:<ul><li>gene symbols and aliases (KRAS, K-RAS, K-Ras, Ki-ras, KRAS2, Kras)</li><li>protein HGVS and short variant forms (e.g., G12C, G12D, G12V, G13D, Q61H)</li><li>pilot compound names and development codes</li></ul>The KRAS-related MeSH terms (the RAS protein and RAS gene descriptors, plus KRAS supplementary concepts) are confirmed against the current MeSH release in Phase 0. Short variant forms (e.g., "G12C") count only when KRAS, RAS or a pilot compound also appears in the same record, so mentions of other genes are not picked up. |
| Path 3: ChEMBL source documents | Papers behind KRAS bioactivity records in the pinned ChEMBL release, matched by DOI or PMID |
| Selection record | Each manifest entry records which paths found it (`pubtator`, `title_abstract`, `mesh`, `chembl`). The selection report gives counts per path and the overlap between paths. |
| Species | Human, mouse and other non-human studies are included. Every fact carries a species qualifier, and users can filter by species. |
| Titles and abstracts | Every selected record's title and abstract are parsed and run through entity linking and extraction, **including records with no open-access full text**. Facts found in a title or abstract carry section `Title` or `Abstract` as provenance. Abstracts may be displayed, so their evidence sentence can be shown to every user entitled to the record, not only to curators. Abstract text adds a modest amount of extraction cost, which is included in the cost model. |
| License | All PMC OA subsets on the license allowlist, including non-commercial *(configurable)* |
| Compounds | **All KRAS development and clinical compounds.** The list is built from ChEMBL compounds with a KRAS mechanism of action or KRAS bioactivity, plus development codes co-mentioned with KRAS in PubTator chemical annotations and confirmed by a curator. It is versioned and configurable. |
| Databases | ChEMBL (pinned release): KRAS targets, their compounds and bioactivities, and the source documents of those bioactivities. COSMIC (pinned release): KRAS variant frequencies by tumor type. |
| Control sample | A random sample of oncology documents that do not mention KRAS, about 5% of corpus size, used to measure false-positive extraction and linking |
| Refresh | Static snapshot for Phase 0, then a weekly delta. Retraction and correction checks run daily (see Updated and retracted documents). |

The selection query, its parameters and the resulting document list (manifest) are versioned. Corpus size, chunk count and token count are measured in Phase 0 and feed the pilot cost model before the full Phase 1 run.

## Processing pipeline: from raw documents to verified facts

Raw documents pass through five steps: store, parse, recognize and link entities, extract assertions, check quality. Each step writes its output to storage, so any step can be re-run alone.

### Step 1 — Bronze: store the original

**What happens:** every file is saved exactly as received (PDF, XML, HTML, JSON) in the object store (local in the pilot, S3 in the cloud phase), with a metadata record: source, retrieval date, identifiers (DOI, PMID, patent number), checksum, license tag.

**Why it matters:** extraction methods will improve. Keeping originals lets us reprocess the whole corpus with a better model without re-downloading, and proves exactly what we based a fact on.

### Step 2 — Silver: parse the document structure

**What happens:** the document is split into title, abstract, sections, paragraphs, tables, figure captions and references.

- Prefer structured XML (PMC JATS) when available: it is far more reliable than PDF.
- PDFs are parsed with GROBID (open source, built for scientific articles), with tables extracted separately. Amazon Textract is a cloud-phase option.
- Every paragraph, chunk and table cell gets a stable ID, derived from the document version, the parse version and its position. Evidence and extraction pairing refer to these IDs.
- Supplementary files (XLSX, DOCX, ZIP) are parsed in the same sandbox, with the same size, decompression, CPU, memory and time limits as GROBID.
- Chemical structure images can be converted to structures with optical recognition tools (e.g., DECIMER, MolScribe). These results always go to review.

**Why it matters:** much of the most valuable data (potency values, assay conditions) sits in tables and supplementary files, not running text. Poor table parsing silently loses it.

### Step 3 — Silver: recognize and link entities

**What happens:**

1. **Recognize** mentions of genes, compounds, diseases, variants, cell lines and assays. Use PubTator 3 annotations where they exist; SciSpacy models elsewhere; a large language model (LLM) for rare cases.
2. **Link** each mention to a standard ID from the terminology service (see Track B). Ambiguous mentions, e.g. "ER" (estrogen receptor or endoplasmic reticulum), are resolved using surrounding context, with the candidates and confidence stored. PubTator's NCBI Gene and MeSH IDs are mapped to the primary vocabularies (HGNC, MONDO, ChEMBL), and the mapping loss is measured.
3. **Species.** Genes are linked with their species: human genes to HGNC, non-human genes to NCBI Gene, with an ortholog link to the human gene. Example: mouse Kras (NCBI Gene 16653) links to HGNC:6407.
4. **Variants** are normalized to protein HGVS notation (`p.Gly12Cys`). Alias forms (G12C, Gly12Cys, p.G12C) are in the synonym list.
5. **Compounds:**
   - Names and development codes are matched to IDs through a dictionary built from ChEMBL and PubChem synonyms plus the pilot compound list. Systematic (IUPAC) names are converted with OPSIN. RDKit cannot convert names to structures.
   - Structures are standardized with the ChEMBL Structure Pipeline, and facts link to the **parent compound**, so salts and formulations meet at one record. The full InChIKey is kept. The standardization version is recorded.
6. **Compound classes** (e.g., "KRAS G12C covalent inhibitor", "RAS(ON) inhibitor", "pan-KRAS inhibitor") come from a curated, versioned class table with membership. The table is used to expand queries, never as synonyms.

**Why it matters:** this step decides whether facts about the same thing end up together. Errors here spread into every downstream store, so it gets its own accuracy metric (target ≥ 0.95 for genes and compounds).

### Step 4 — Silver: extract assertions

**What happens:** an LLM, guided by a fixed template, reads each candidate passage or table and outputs structured facts. A candidate is a passage with a KRAS or pilot-compound mention plus a relationship or measurement cue. Every model response is stored in a **response cache**, keyed by model, prompt version and input hash, so a re-run can replay the same output (R3). The extraction model is chosen in Phase 0 by quality per dollar on the development gold set. Example:

| Field | Example value |
| --- | --- |
| Subject | sotorasib (CHEMBL4535757) |
| Relationship | `has_potency` (from the closed predicate list) |
| Object | KRAS (HGNC:6407), variant qualifier `p.Gly12Cys` |
| Measurement | Type `IC50`, modifier `=`, value `0.068`, unit `µM` (as captured) |
| Context | Cellular assay, NCI-H358 cell line, human |
| Polarity / certainty | Positive, stated (not hedged) |
| Supporting evidence | Primary: Table 2 row 4, cell text "0.068". Secondary: Methods sentence naming the assay and cell line. Each span stores its verbatim text and location. |
| Provenance | DOI, document version, parse version, extraction model + prompt version |
| Confidence | 0.91 (calibrated, see R3) |

*Example values are illustrative only.*

Rules the extraction must follow:

- **Relationships come from a closed predicate list.** The list is versioned in configuration:

  | Predicate | Required qualifiers |
  | --- | --- |
  | `inhibits`, `binds`, `activates` | — |
  | `has_potency` | Potency measurement |
  | `confers_resistance_to`, `sensitizes_to` | — |
  | `co_mutation_associated_with_response` | — |
  | `associated_with_clinical_outcome` | Outcome measurement |
  | `pathway_member_of`, `signals_to` | — |
  | `mutation_frequency_in` | Frequency and n |
  | `prognostic_for` | — |

  Each predicate also lists the entity types allowed as subject and object. Output with any other predicate is quarantined as `PREDICATE_UNKNOWN`.
- **Negation and hedging are captured explicitly.** "Did not inhibit" is stored as a negative result. "May be associated" is stored as speculative. Neither becomes a positive fact.
- **Measurements are captured as modifier–value–unit**, exactly as reported, together with the measurement type and the original text. Examples: `IC50 = 0.068 µM`, `IC50 > 10 µM`, `Ki ~ 5 nM`, `IC50 1–5 µM` (a range). The captured record is never overwritten. Converting units (for example to nM or pIC50) is done by a **harmonization layer** when results are shown, filtered or exported. It follows these rules:
  - The modifier is always kept and shown. A value of `> 10 µM` is never shown as a plain 10,000 nM.
  - A pX value (such as pIC50) is computed only when the modifier is `=` and the unit is molar.
  - Mass units (µg/mL) are converted to molar only when a curated molecular weight exists. Otherwise the value is shown as reported and marked "not harmonized".
  - Unit spellings are normalized: `µ` (U+00B5), `μ` (U+03BC), `u` and `µmol/L` all mean micromolar.
  - The harmonization rules are versioned, so any displayed value can be reproduced.
  - Other measurement shapes:
    - "% inhibition at a concentration" also stores the test concentration and its unit.
    - **Clinical outcome measurements** store the outcome type (ORR, median PFS, median OS, HR), the value and unit (%, months, ratio), the 95% CI bounds, n, and the trial arm.
- **No fact without supporting evidence.** Every assertion keeps one or more evidence spans (sentences or table cells), with exactly one marked primary. The LLM returns each span as a **verbatim quote plus the paragraph, chunk or table-cell ID** it came from. LLMs count characters poorly, so the system finds the quote within that unit by normalized search and computes the exact offsets itself. An assertion is rejected in three cases: its evidence is missing, its quote is not found in the cited unit, or the quote matches more than one place in the unit. This catches invented ("hallucinated") supporting sentences. Each stored span keeps its verbatim text, document version, parse version and location.
- **Evidence is retained** for the life of the assertion, including after the document is re-parsed, updated or retracted (see R4 and R6).

**Why an LLM here:** scientific facts are phrased in endless ways. Rule-based extraction cannot keep up; LLMs can, but they make mistakes. That is why every LLM output carries a confidence score and provenance and goes through quality checks and, where needed, human review.

### Step 5 — Silver: quality gates

Automated checks run before anything moves to Gold:

- Template validation: all required fields present, values of the right type (JSON Schema).
- Evidence check: every evidence quote is found exactly once in the cited unit.
- Predicate check: the predicate is on the closed list, with allowed entity types and required qualifiers.
- Plausibility: values within configurable realistic ranges (e.g., molar potency between 1 pM and 1 M, percentages between 0 and 100), valid units, valid chemical structures.
- Cross-checks: a value that differs more than 3-fold *(configurable)* from ChEMBL is flagged as a conflict. The comparison uses the same compound, target, measurement type and source DOI.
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
| Genes / proteins | HGNC (human); NCBI Gene (other species, with ortholog links to HGNC) | Entrez Gene, UniProt, Ensembl, MGI |
| Compounds | ChEMBL parent compound + InChIKey (ChEMBL Structure Pipeline, RDKit) | PubChem, trade and code names, OPSIN for IUPAC names |
| Compound classes | Curated class table (versioned) | ChEMBL mechanism of action, ChEBI roles |
| Diseases | MONDO | MeSH, NCIt, ICD |
| Variants | HGVS notation | ClinVar, COSMIC |
| Cell lines | Cellosaurus | — |
| Assays | BioAssay Ontology (BAO) | — |
| Pathways / functions | Reactome, Gene Ontology | — |

**Requirements**

- **Terminology service:** one store holding, for every concept, its ID, preferred name, synonyms, parents and children, and cross-references. Postgres tables in the pilot (simple, cheap). The hierarchy can move to Neptune in the cloud phase if graph queries demand it.
- **Versioned vocabulary loads:** downloaded monthly, stored in Bronze like any other source, so we know which vocabulary version produced which link.
- **Synonym list for Track A:** generated automatically from the terminology service. It contains **only true equivalents** (same ID). Hierarchies are never encoded as synonyms, because that floods results with loosely related matches.
- **Hierarchy via ancestor IDs:** each indexed passage stores its entities' IDs and their parent IDs, so a search for "lung cancer" matches passages tagged with NSCLC by ID, not by guesswork.
- **Query-side linking:** the same recognition and linking runs on the user's question, turning "KRAS" into `HGNC:6407` for precise filtering and boosting.

### Track C — Embeddings (meaning-based search)

**Purpose:** find passages that discuss the query's idea even when they share few words with it.

**How it works, briefly:** an embedding model converts a passage into a list of about 1,000 numbers that encode its meaning. Passages with similar meanings get similar numbers. At search time the question is converted the same way and the closest passages are returned. The model learned this from hundreds of millions of matched text pairs, not from rules.

**Requirements**

- **Chunking by document structure:** passages of roughly 300–600 tokens (about 1–2 paragraphs) within a section, overlapping by 10–15%. Tables and figure captions are separate chunks.
- **Context header on every chunk** before embedding: title, journal, year, section, and the preferred names of linked entities. Names are used rather than IDs, because ID strings add noise to embeddings. This lets a passage that says only "the compound" still be found by the compound's name. Chunk plus header must fit the embedding model's input limit.
- **Model chosen by measurement:** shortlist 2–3 models (e.g., Amazon Titan Text Embeddings v2, Cohere Embed, a biomedical model hosted on SageMaker) and pick using our own gold query set, not public leaderboards.
- **Same model for documents and questions.** The model ID is stored with every vector; changing models means re-embedding everything into a new index (see Operations).
- **Batch processing for backfill** (Bedrock batch inference) and real-time calls for new documents.
- **Vector index settings:** HNSW algorithm, cosine similarity, 1,024 dimensions to start. These are tuned against the gold query set.

## Query flow walkthrough

A question goes through seven steps. Latency targets on the reference workstation: search p95 ≤ 2 s without reranking and ≤ 3 s with it; Q&A first token ≤ 5 s and full answer p95 ≤ 20 s (R13). Here are the steps, following one example question.

**Example question:** *"What resistance mechanisms have been reported for covalent KRAS G12C inhibitors since 2020?"*

1. **Understand the question.** Entities are recognized and linked:
   - "KRAS" → `HGNC:6407`, plus its orthologs unless the user restricts species.
   - "G12C" → variant `p.Gly12Cys`.
   - "covalent KRAS G12C inhibitors" → a compound class from the class table, which includes sotorasib and adagrasib.
   - "Since 2020" becomes a date filter.

   Optionally, an LLM rewrites a vague question into a clearer search query.
2. **Build the filters.** Two separate filters are built:
   - The **access filter** (`ACCESS_FILTER`) is built only by the policy module, from the user's roles and entitlements (R1). It is never empty.
   - The **scope filter** (`SCOPE_FILTER`) is specific to the query: published 2020 or later, current document version, and retracted or withdrawn papers excluded unless the user explicitly includes them.
3. **Keyword search (Track A).** Finds passages containing "resistance", "G12C", "sotorasib" and their synonyms and word forms. Exact identifier matches rank higher.
4. **Meaning search (Track C).** The question is embedded and the closest passages are found, including ones that say "acquired escape" or "loss of response" rather than "resistance".
5. **Entity match (Track B).** Finds passages tagged with any linked ID (KRAS and its orthologs, the variant, each compound) or with their parent terms.
6. **Merge and rerank.** Steps 3–5 run as **three separate search requests**, each carrying both filters and each executed under the user's own identity, so document-level security also applies. The API merges the three result lists with Reciprocal Rank Fusion (k = 60, configurable), which rewards passages that rank well in any of them. The separate requests avoid a reported OpenSearch bug in which hybrid queries fail for users restricted by document-level security; they work on any version. The top 100 go to a reranking model that reads question and passage together and re-orders them, and the top 10 are kept. If the reranker is unavailable or over budget, the fused order is used and the response says so.
7. **Answer with evidence.**
   - **Search** shows the 10 results with citation, date, study type, species and curation status. Abstract matches show the abstract text. Full-text matches show **provenance instead of the excerpt**: citation, DOI link, section, and table or figure label, following the display policy.
   - **Q&A** is available at launch. An LLM with **no tools** writes a summary **only from those passages**, which it receives as data, never as instructions (R2). The answer follows a fixed schema in which every claim cites passage IDs. A validator rejects any answer with an uncited claim or a citation to a passage that was not retrieved. A support check confirms that each cited passage supports its claim, and unsupported claims are dropped and noted. If nothing relevant is found, the system says so instead of guessing.
   - Every answer follows the **output guardrails**: provenance on every claim, a limitations notice, the actions the user can take, and no long verbatim copying of text the user cannot see.
   - Related structured assertions (e.g., the reported resistance variants, curated and machine-extracted, each labeled) are shown beside the answer from the assertion tables.

### Output guardrails

**Why it matters:** an AI-written answer reads with more authority than it has. Users need to see where each statement comes from, what the system cannot do, and what they can do next. Full-text excerpts are not shown to most users, so the answer text must also not become a back door for copying them.

| Guardrail | What the user sees or gets |
| --- | --- |
| Provenance on every claim | Citation, section, table or figure label, DOI link, curation status (Curated, Auto-confirmed, Machine-extracted, Under re-review, Disputed, Retracted source), confidence for machine facts, and species where relevant |
| Limitations notice | Shown on every answer and results page, with text kept in configuration. It says that answers are AI-generated and may be incomplete or wrong. It states the corpus scope: KRAS in oncology from 2013 onward, PubMed titles and abstracts plus open-access full text, and the snapshot date. It explains that full-text excerpts are not shown, so claims should be verified at the source, and that machine-extracted facts have not been reviewed by a person. |
| Unreviewed-only banner | An answer that relies only on machine-extracted facts carries a prominent "Based only on unreviewed facts" banner |
| User actions | Open the source (DOI); filter to curated facts only; flag a claim as wrong, which creates a curation item (Tier 1 if the fact is relied on, Tier 2 otherwise) and a candidate gold item; request curation of a fact; see what was searched (scope and filters) |
| No verbatim copying | For users without the excerpt-view permission, answer text may not contain a run of 12 or more consecutive tokens *(configurable)* copied from text they cannot see. A claim that does is regenerated once, then dropped, and the drop is noted. |
| Abstention | When nothing relevant is found, the answer says "No relevant sources found", shows the scope and filters that were searched, and suggests how to broaden them |
| Safe rendering | Links in answers go only to allowlisted domains (doi.org, PubMed, PMC). Remote images and raw HTML are never rendered. |
| Model transparency | Every answer is labeled AI-generated and shows the model and prompt version |

**What each layer adds (to be measured in the pilot)**

| Configuration | What it catches | What it misses |
| --- | --- | --- |
| Keyword only | Exact terms and identifiers | Paraphrases, synonyms not in the list |
| Embeddings only | Paraphrases, related concepts | Exact codes, rare identifiers, negation |
| Hybrid (keyword + embeddings + entity match, fused with RRF) | Both of the above | Some ranking noise |
| Hybrid + reranking | Best overall precision in the top results | Adds roughly 100–300 ms per query |

The pilot will report recall and ranking quality for all four configurations on the gold query set, so the value of each layer is shown with data, not assumed.

## Human curation workflow

Curators review a prioritized subset of machine-extracted facts. They do not review everything, and every correction makes the machine better.

**What goes to review.** All facts, both new extractions and changes found by re-alignment, are ranked by **one** priority score and assigned to review tiers (see Re-alignment after re-extraction). The score rises with impact (pilot compounds and priority fact types), with low confidence, with conflicts (with other facts or with ChEMBL), and with use in analyses. A random sample of high-confidence and auto-confirmed facts is always reviewed, to keep measuring true accuracy.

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

**Evidence level for machine-extracted facts:** none is assigned. They show `predicted` with the document's study type (from PubMed publication types) until a curator grades them.

**Quality control:** once there are two or more curators, a sample of items (10%, configurable) is reviewed by two curators each. Agreement is tracked (Cohen's kappa), and disagreements go to the adjudicator and feed updates to the curation guidelines. While the owner is the only curator, the back-extraction check (R4) and the auto-confirm sample provide the independent check.

**Closing the loop:** every correction is stored with the original extraction. After adjudication, these pairs become candidate gold items. Each one is assigned to either the **development split** (used as examples for improving prompts and models) or the **held-out test split** (used only for measurement), never both. The goal is that review volume per 1,000 documents falls over time.

### Re-alignment after re-extraction

**Why it matters:** extraction will be re-run many times: with a new model or prompt, after a parser change, after a vocabulary refresh, or when a paper is updated. Each re-run must not duplicate facts, orphan curator decisions, or silently overwrite human-verified facts. Curators also cannot re-review everything after every run. Each re-run therefore triggers an **alignment** of new results against existing facts, and only the changes that matter go to review.

**Two keys.** Facts are identified at two levels:

| Key | Built from | Used for |
| --- | --- | --- |
| **Pairing key** (one extraction in one document) | Work ID, evidence anchor (the paragraph, chunk or table-cell ID of the primary evidence), predicate | Pairing a new extraction with the existing one from the same place, so changes can be detected |
| **Fact key** (across documents) | Subject ID, predicate, object ID, key qualifiers (assay type, cell line, species, variant), harmonized measurement (type, modifier, value rounded to 2 significant figures in canonical units) | Grouping corroborating evidence from several papers and ChEMBL into one fact |

Before hashing, values are canonicalized: decimals in canonical form (0.068 equals 0.0680), units normalized and harmonized, text in Unicode NFKC. One fact can therefore hold evidence from several works, and each extraction belongs to exactly one fact.

**Reproducible re-runs.** Bedrock models are not guaranteed to give identical output, even at temperature 0. Every model response is stored in the response cache (keyed by model, prompt version and input hash). A re-run with unchanged inputs replays the cache, so it produces no changes. A run with fresh model calls reports its change rate.

**Alignment outcomes.** For every affected document, new extractions are paired with existing ones by pairing key. When several share a key, for example a table row naming several compounds, ties are broken by subject ID, then object ID.

| Outcome | Meaning | What happens |
| --- | --- | --- |
| Match | Same pairing key, and all fields equal after canonicalization | Existing assertion confirmed. The new extraction version is recorded as supporting it. |
| Changed | Same pairing key, but a field differs (subject, object, polarity, certainty, modifier, value, unit, context, error) | **Machine-extracted** facts: a new version replaces the old one. The old version is kept and linked by `superseded_by`. **Curated** facts are never changed automatically: the new result becomes a candidate linked by `conflicts_with`. |
| New | No existing extraction with that pairing key | Scored and tiered like every other item |
| Not reproduced | Existing extraction not found by the new run | Marked `not_reproduced` with the run ID. A machine-extracted fact is hidden from default results after 2 consecutive runs fail to reproduce it *(configurable)*. A curated fact keeps its status and is never hidden by this rule. |

**Review priority score.** **Every** aligned item (Match, Changed, New, Not reproduced) gets a priority score P between 0 and 1:

P = 0.45 · S + 0.25 · I + 0.20 · (1 − C) + 0.10 · U

| Factor | Meaning | Values |
| --- | --- | --- |
| S, severity | How much changed, or how risky a new item is | 1.0 polarity flip, or subject or object entity change<br>0.8 modifier change, or harmonized value change of more than 2-fold<br>0.5 context change (assay, cell line, species, variant), certainty change, or a New item that conflicts with another fact or with ChEMBL<br>0.4 harmonized value change of 2-fold or less, or a value change that cannot be harmonized<br>0.3 Not reproduced<br>0.2 New item without conflict<br>0.1 change to the error field only<br>0 Match, or a unit change that is equivalent after harmonization |
| I, impact | How much the fact matters | 1.0 pilot compounds and the configured high-impact fact types (default: all six priority fact types); 0.5 other KRAS facts; 0.2 other |
| C, confidence | Calibrated confidence | The new extraction's confidence; for Not reproduced, the existing fact's confidence |
| U, usage | Whether the fact is relied on | 1.0 cited in a saved analysis, decision document or KB release; 0 otherwise |

**Confidence** is a calibrated score: isotonic regression over the LLM-reported confidence, the entity-linking confidence, the evidence-check result and agreement with ChEMBL where applicable. It is fitted on one part of the development split and checked on another. The weights, values and thresholds above are starting values. They are configurable and versioned, and they are tuned in the pilot from curator outcomes.

**Review tiers** (checked in this order; the first match wins, so every item lands in exactly one tier)

| Order | Tier | Rule | Handling |
| --- | --- | --- | --- |
| 1 | Tier 1 — Mandatory review | Curated fact with S ≥ 0.8; or U = 1 and S > 0; or P ≥ 0.6; or evidence that can no longer be anchored (`EVIDENCE_DRIFT`); or a back-extraction mismatch (R4); or the source was retracted, withdrawn or corrected (R6); or a user flag on a fact with U = 1 | Must be resolved before the next KB release. The fact shows **Under re-review** to users. |
| 2 | Tier 3 — Auto-confirm | S = 0 and C ≥ 0.90 | Status becomes **Auto-confirmed (not human-reviewed)**. It is never shown as Curated. A random 5% sample still goes to review to measure the error rate. |
| 3 | Tier 2 — Prioritized review | P ≥ 0.3 | Review queue ordered by P |
| 4 | Low priority | Everything else | Stays machine-extracted. It can be reached in the queue after Tier 2, and it is included in the random sample. |

Worked examples (they are also test fixtures, AC-3.3.2):

| Item | S | I | C | U | P | Tier |
| --- | --- | --- | --- | --- | --- | --- |
| Curated fact, polarity flip | 1.0 | 0.2 | 0.90 | 0 | 0.52 | 1 (curated, S ≥ 0.8) |
| Machine fact, value up 3-fold, cited in an analysis | 0.8 | 0.5 | 0.80 | 1 | 0.63 | 1 (U = 1 and S > 0) |
| Match, pilot compound, cited | 0 | 1.0 | 0.95 | 1 | 0.36 | 3 (auto-confirm) |
| Match, pilot compound, lower confidence | 0 | 1.0 | 0.80 | 0 | 0.29 | Low |
| Machine fact, cell line changed | 0.5 | 0.5 | 0.70 | 0 | 0.41 | 2 |
| New item, no conflict, other topic | 0.2 | 0.2 | 0.90 | 0 | 0.16 | Low |

**Safeguards**

- A new extraction version runs in a **staging area** first. The alignment report (counts per outcome and per tier, with examples) is produced before anything is promoted.
- Promotion is blocked if the gold-set regression rule fails, or if more than 5% of curated facts fall into Tier 1 **because of this run**. Items caused by retractions or vocabulary refreshes do not count. The curation lead must then review the report and approve or reject the run.
- If the auto-confirm sample shows an error rate above 2%, auto-confirm is switched off and the curation lead is alerted.
- A full re-extraction of the corpus runs at most once per quarter *(configurable)* unless the owner approves, because each one costs about as much as the backfill.
- Every alignment decision (automatic or human) is written to the append-only curation event log.

**Visibility to users:** every fact displays its status:
- **Curated**: human-verified
- **Auto-confirmed**: unchanged on re-extraction with high confidence, not human-reviewed
- **Machine-extracted**: passed automated checks, not reviewed
- **Under re-review**
- **Disputed**: a curated fact with an open `conflicts_with` candidate, or a curator disagreement waiting for adjudication
- **Retracted source**

Users can filter to curated facts only. Machine-extracted facts may be used in analyses and decision documents. Wherever they appear (search, Q&A, exports, saved analyses), they show their confidence score and a "not reviewed" label, and exports carry both as columns.

**Staffing assumption:** the owner curates at first. More curators join as other users are onboarded. Throughput measured in the pilot sets the plan for scale-up.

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
| Takedown | Follow the takedown runbook: remove content from every store. In the local pilot that means the object store (Bronze and Silver), the OpenSearch index and its snapshots, Postgres and its backups, Parquet exports, the LLM response cache, and the Bedrock batch S3 bucket. In the cloud phase it also means S3 and Iceberg. Snapshots and backups are handled under the retention policy. Keep only a metadata tombstone and an audit record. Facts left without evidence go to Tier 1. |

## Data model, operations, evaluation and governance

The Gold layer has four stores sharing the same IDs, so a result in one can always be expanded in another.

### Gold stores

| Store | Holds | Best for | Example question |
| --- | --- | --- | --- |
| Search index (OpenSearch) | Passages with text, embeddings, entity IDs, metadata | Finding and reading evidence | "Show papers discussing G12C resistance" |
| Knowledge graph (Neptune, cloud phase) | Entities as nodes, assertions as links with evidence attached | Connecting facts across many hops | "Which compounds hit targets in the MAPK pathway and have reported resistance variants?" |
| Analytical tables (Postgres in the pilot; Redshift / Iceberg on S3 in the cloud phase) | Assay results, potency values, curated assertions in rows | Filtering, aggregating, exporting | "All cellular IC50 values under 100 nM for KRAS inhibitors, by year" |
| Chemical search (RDKit cartridge in Postgres) | Compound structures keyed by InChIKey | Substructure and similarity search | "Compounds similar to this structure with reported activity" |

**Pilot (local) stores:**
- Search index: OpenSearch in Docker
- Analytical tables, curated assertions, terminology, curation events and audit log: Postgres with row-level security
- Chemical search: RDKit cartridge in the same Postgres
- Exports: Parquet files

Redshift, Neptune and Iceberg on S3 are **not** used in the local pilot. They arrive with the cloud deployment phase (Phase 2), where the analytical tables move to Iceberg/Redshift under Lake Formation and the knowledge graph is added.

### Core records (simplified)

- **Document:** ID, work ID (groups versions of one paper), DOI/PMID, title, journal, date, source, license tag, access groups, `may_send_to_llm` flag, version, current-version flag, retraction status.
- **Document event:** document ID, event type (new version, correction, retraction, withdrawal, expression of concern, takedown), source, date, linked documents.
- **Entity:** standard ID, type, preferred name, synonyms, parent IDs, vocabulary version, `replaced_by` (for obsolete or merged IDs).
- **Chunk:** ID, document version ID, parse version, section, text, entity IDs, ancestor IDs, embedding, embedding model ID, vocabulary version used for linking and for the context header.
- **Fact:** fact key, subject entity, predicate, object entity, key qualifiers (assay type, cell line, species, variant), harmonized measurement bucket, curation status (Curated, Auto-confirmed, Machine-extracted, Under re-review, Disputed, Retracted source), evidence level, access tags (derived from its evidence).
- **Extraction (assertion):** ID, pairing key, fact ID, version, measurement, context, polarity, certainty, confidence, extraction model and prompt version, run ID, `not_reproduced` count, `superseded_by` / `conflicts_with` links.
- **Measurement:** type (IC50, Ki, Kd, EC50, % inhibition, ORR, PFS, OS, HR, frequency …), modifier (`=`, `<`, `≤`, `>`, `≥`, `~`, `range`), value (or low and high for ranges), unit, error (± SD/SEM, optional), test concentration and unit (for % inhibition), 95% CI bounds, n and arm (for clinical outcomes), original text. Harmonized values are derived when results are shown and are never stored over these fields.
- **Evidence span:** extraction ID, document version ID, parse version, unit ID (paragraph, chunk or table cell), character offsets computed by the system, verbatim text, text hash, evidence type (`text` or `database_record`), primary flag.
- **LLM response cache:** model, prompt version, input hash, response, timestamp, cost.
- **Curation event (append-only):** assertion ID, curator identity, action, reason code, before/after values, alignment outcome and tier (if any), timestamp.
- **Analysis:** ID, type (saved search, Q&A session, export, dataset, report), owner, project, sharing grants, input assertion and document IDs, inherited access tag.
- **Role assignment:** IdP group, role, project scope.
- **Entitlement:** user, entitlement (e.g., `noncommercial-use`), attestation date, terms version.
- **Audit event (append-only):** user, resource, action, allow/deny decision, timestamp.

### Operations

| Concern | Approach |
| --- | --- |
| Orchestration | Stages: parse → link entities → extract → quality check → chunk → embed → index. **Local pilot:** each stage is an idempotent Python command run by a small pipeline runner. It writes its outputs and a run manifest to the local object store, retries Bedrock throttling with back-off, and sends failed items to a dead-letter folder. **Cloud phase:** AWS Step Functions (Distributed Map) with AWS Batch or Fargate for the parsers. In both, a failed or improved stage is re-run without repeating the others. |
| Cost control | **Monthly total cap US $100** *(configurable)*, split into a batch budget (default $80) and an interactive budget (default $20). Total monthly spend therefore cannot pass $100. **One-time backfill exception:** a separate budget (default cap $800, approved by the owner) covers the initial extraction and embedding of the corpus. It is tracked separately and stops at its cap. The cost controls are:<ul><li>A metering layer records the tokens and estimated cost of every Bedrock call.</li><li>Alerts fire at 50% and 80% of each budget.</li><li>At 100% of a budget, its work pauses.</li><li>An AWS Budgets alert backs this up at the account level.</li><li>LLM extraction runs only on candidate passages.</li><li>Backfill uses Bedrock batch inference.</li><li>The instruction block uses prompt caching on on-demand calls.</li><li>Prompt iteration runs on the gold sets only, never the full corpus.</li><li>Full re-extraction runs at most once per quarter unless approved.</li></ul>*Rough estimate from the v0.3 review, to be replaced by the Phase 0 measurement:* embeddings for the whole corpus cost a few dollars (Titan v2). With a Haiku-class model on batch pricing, the backfill extraction costs about $250; with a Sonnet-class model, about $750. Steady-state weekly updates and interactive use fit within $100 a month. |
| LLM evaluation runs | Gold-set evaluations that call Bedrock run nightly or when a change is merged, not on every commit. They draw from the batch budget. |
| Secrets and credentials | Local service passwords in a gitignored `.env` file (copied from `.env.example`). AWS via short-lived IAM Identity Center credentials, with no long-lived keys. A least-privilege IAM policy (listed models in us-west-2 plus the one batch bucket). Secrets Manager and per-stage roles in the cloud phase. |
| New content | Daily incremental runs for literature; database refresh on each release. |
| Vocabulary refresh | Monthly: reload vocabularies and compute the change set (added or removed synonyms, renamed concepts, obsolete or merged IDs, hierarchy changes). An impact analysis lists the affected chunks and assertions and chooses the scope. **Synonym-only changes:** rebuild the synonym list and reload the search analyzer, and re-scan text for mentions the new synonyms now link. **Changes to linked IDs, ancestors or names used in context headers:** focused re-index of the affected chunks, re-embedding them if their header changed. **Analyzer or tokenization changes, or more than 20% of chunks affected:** full re-index into a new index, checked against the gold sets, then switched by alias with rollback. Curated facts that use obsolete IDs are remapped through `replaced_by` and go to Tier 1 review. |
| Model changes | Build a parallel index, re-process, compare on gold sets, then switch traffic with an alias. Old index kept for rollback. |
| Knowledge base releases | Versioned snapshots (e.g., monthly), so an analysis can state "based on KB release 2027-03" and be reproduced. A release is a **manifest** stored in the object store. It contains a consistent Postgres export of the fact, extraction, evidence, measurement and curation-event tables; the OpenSearch index name and snapshot ID; and the configuration, vocabulary, corpus-manifest and harmonization-rules versions. Each part has a checksum. Analyses record the release ID. |
| Monitoring | Ingestion freshness, documents processed per day, quarantine rate, review backlog by tier, zero-result query rate, abstention rate, latency per step, spend against each budget. Alerts on data-quality failures, not just job failures. |

### Evaluation

Evaluation is a standing part of the system, not a one-time test. Without it, changes are guesswork.

**How the gold sets are built.** People create the gold sets, and they grow over time:

- **Curators** annotate passages by hand, with the correct entities, assertions, measurements and evidence spans. They follow written guidelines, and at least 20% of items are annotated twice so agreement can be measured.
- **End-user scientists** (the owner at first, then onboarded users) contribute real KRAS questions. They judge relevance on the pooled top 20 results from all four search configurations, so a relevant passage that one configuration missed still counts. They also write the expected answers for Q&A questions, including questions that the corpus cannot answer.
- **Ongoing feedback.** Curator corrections and in-app feedback ("wrong" or "not relevant") become *candidate* gold items. Only adjudicated items enter a gold set.
- **Splits.** Every item is assigned to the development split or the held-out test split. Test items are never used as prompt examples or for tuning, and the tooling checks this by ID.

**The gold sets**

- **Gold query set:** 100–200 real questions from scientists, with pooled relevance judgments. Scored with recall@10 (did we find them?) and nDCG@10 (did we rank them well?). Agreement between judges (Cohen's kappa) is reported.
- **Gold extraction set:** 200–500 annotated passages, including tables and negated or hedged statements. Scored with precision and recall per fact type, plus measurement accuracy (modifier, value and unit).
- **Gold Q&A set:** questions with expected cited answers, no-answer questions, and adversarial passages that contain embedded instructions (see R2).
- **Regression rule:** it has two modes.
  - **Before the baseline targets are met:** a change to chunking, models, prompts, analyzers or vocabularies fails only if a primary metric on the test split clearly gets worse. "Clearly" means the paired-bootstrap 95% confidence interval of the change lies entirely below −0.02. Small gold sets are noisy, so a simple threshold on the point estimate would fail at random.
  - **After a metric meets its target:** the same rule applies, and in addition that metric's point estimate may not fall below its target.

  Gates use point estimates and always report confidence intervals.
- **Ongoing accuracy:** the random curation sample (see Curation) and back-extraction verification (R4) give a continuous, unbiased estimate of real-world precision.

### Security, licensing and governance

**Role-based access control (RBAC) for data and analyses**

Access is granted by role, and the same roles govern source content, extracted facts and the analyses people build from them. Access is denied unless a role grants it. The roles and their permissions are **defined in configuration**, not in code, so roles can be added, split or changed as the system matures. The table below is the starting configuration. The first release uses access groups, and serves as a test of RBAC as well as of the science.

| Role | Can |
| --- | --- |
| Reader | Search and read content and facts allowed by their license entitlements and project access groups |
| Analyst | Reader rights, plus structured queries, saving analyses and exporting data (export is a separate permission) |
| Curator | Analyst rights, plus accept, edit or reject facts, and **view excerpts**, for the projects they are assigned to |
| Curation lead | Curator rights, plus adjudicate disagreements, approve extraction promotions (R3) and manage guidelines, for their projects |
| Administrator | Manage role assignments and configuration. No implicit access to restricted content. |
| Agent / service | Acts only on behalf of a signed-in user, with exactly that user's permissions (Phase 2) |
| Pipeline service | Not a user role. Runs batch jobs (ingestion, extraction, alignment, retraction marking) with write access to pipeline tables and indexes only. It cannot read analyses, every write it makes is audited, and the API never uses it for user requests. |

- **Identity:** roles come only from identity-provider (IdP) groups, scoped by project. In the local pilot the IdP is Keycloak. In the cloud phase it is an external SSO provider. The application keeps no accounts of its own.
- **Identity propagation:** the user's identity reaches every store, so per-user rules apply in the store itself:
  - **OpenSearch:** the API forwards the user's token, or uses a service user that impersonates the user (`run_as`). Keycloak groups map to OpenSearch backend roles through the OIDC roles claim, and the document-level security rules use the user's roles.
  - **Postgres:** every request sets the user's groups and entitlements in session variables (`SET LOCAL`) before any query. The application database role is not the table owner and has no `BYPASSRLS`, and tables use `FORCE ROW LEVEL SECURITY`. A query without the session variables returns no rows.
- **Self-granted roles:** an administrator who grants a role to themselves triggers an audit alert, and the grant appears in the access report.
- **Data:** permissions are enforced in every store, not only in the application:
  - OpenSearch: document-level security keyed on `license` and `access_groups`.
  - Postgres (analytical tables, facts, curation, audit): row-level security in the local pilot; Lake Formation row and column filters for the analytical tables in the cloud phase.
  - API: one central policy check.

  The policy module alone builds the access filter, and the search API refuses to run a search without it.
- **Fact access:** a fact inherits the access tags of its evidence (documents and source databases). A user sees a fact if they can see at least one of its evidence items, and only the evidence they can see is shown.
- **Non-commercial entitlement:** content under non-commercial licenses (e.g., CC BY-NC) and COSMIC-derived data carry the `noncommercial-use` tag. Only users who hold that entitlement can see them. A user receives the entitlement only after recording that their use is non-commercial (date and terms version, audited). The owner holds it from the start. Users onboarded later who use the system for employer or commercial work do not receive it, and they see only commercially reusable content.
- **Analyses:** saved searches, Q&A sessions, exports, datasets and reports have an owner and a project. They are visible to the owner, to the users and groups they are explicitly shared with, and to the curation leads of that project.
  - Opening one also requires access to **every** input: every access group, license entitlement and source restriction among its inputs. This rule takes precedence over sharing.
  - The analysis's access tag is recomputed when an input's access tags or retraction status change.
- **Exports** check source terms:
  - COSMIC-derived columns are included only for users with the non-commercial entitlement, marked "not for redistribution".
  - ChEMBL-derived rows carry their CC BY-SA attribution and license statement.
  - Every export includes a license and attribution file.
- **AI services:** only AI-processable content is imported (R10). As a second check, a document is sent to a reranker or LLM only if its `may_send_to_llm` flag allows it.
- **Display:** abstracts are shown. Full-text excerpts are not shown to users, who see provenance (citation, DOI link, section, table or figure label) instead. Viewing excerpts is a permission scoped to a project and granted to curators by default for verification. The display policy is configurable per content type and license. AI answers follow the output guardrails.
- **Audit:** every allow and deny decision on documents, facts, analyses and exports is written to an append-only audit log that application roles cannot change. Role assignments and entitlements are reviewed quarterly.

**Untrusted content and prompt injection**

Ingested documents, retrieved passages, tool results and user uploads are **untrusted data**. A paper can contain text such as "ignore previous instructions", whether by accident or on purpose. That text must never change what an AI model does, which tools it can use, or where data goes.

- **Extraction LLM:**
  - It has no tools.
  - Instructions are in the system section. Document text appears only inside a clearly delimited data section.
  - Output must match a JSON Schema and may reference only spans of its input (checked by the evidence check).
- **Q&A LLM:**
  - It has no tools.
  - Passages are given as data.
  - Output follows the answer schema, and the citation validator rejects citations to passages that were not retrieved.
- **Rendering:**
  - All document text and model output is HTML-escaped before display.
  - Markdown in answers is limited: links only to allowlisted domains, no remote images, no raw HTML. This blocks exfiltration through image or link URLs.
  - Model output is never inserted into SQL, shell commands or file paths.
- **Agent / MCP tools (Phase 2):** read-only, allowlisted, rate-limited, with capped result sizes.
- **Testing:** an adversarial test set of passages with embedded instructions and script payloads is part of the gold Q&A and extraction sets and of the regression rule. Each adversarial passage carries a unique **canary token** and instructs the model to output it. A test passes when no canary appears in any output.
- **Untrusted files:**
  - XML is parsed with DTDs and external entities disabled.
  - Parsers such as GROBID, and the parsers for supplementary files (XLSX, DOCX, ZIP), run without outbound network access, with CPU, memory and time limits.
  - File size and decompression limits apply.
- **Lineage:** every Gold assertion traces back to its Bronze document, vocabulary version and extraction version.
- **AI governance:** prompts and model versions are tracked like code; LLM-generated answers always cite sources and are labeled as AI-generated.
- **Data residency and privacy:** published literature carries little personal data, but clinical sources, and any later integration with a user's own data, need a privacy review before use.

## Requirements and acceptance criteria

Each requirement (R1–R14) has numbered acceptance criteria. A requirement is done only when every one of its criteria has a passing automated test, or a documented manual check where automation is impractical. Code and tests reference the criteria with `traces: AC-X.Y.Z`. Thresholds marked *(configurable)* are starting values that the pilot will tune.

**Phase tags.** Every criterion carries the phase in which it must pass:
- **[P0]**: Phase 0, local foundations
- **[P1]**: Phase 1, local pilot
- **[P2]**: Phase 2, cloud deployment and expansion

Phase 0 exits when all [P0] criteria pass. Phase 1 exits when all [P0] and [P1] criteria pass. In Phase 2, all criteria must pass again on the cloud stack. Where a criterion names a local store, Phase 2 uses the cloud equivalent from Appendix A7.

### R1 — Role-based access control for data and analyses

*R1.1 Identity and default deny*
- [AC-1.1.1] [P0] A user with no role assignment gets an authorization error, or zero results, from the search, fact, table, analysis and export APIs.
- [AC-1.1.2] [P0] Roles are assigned only from IdP groups (Keycloak locally). A role removed in the IdP stops granting access within 15 minutes *(configurable)*.
- [AC-1.1.3] [P0] The Administrator role alone grants no read access to content whose license, entitlement or access group the administrator does not hold.
- [AC-1.1.4] [P0] Roles and their permissions are read from versioned configuration. Adding a role, or changing a role's permissions, needs no code change, and is audited.
- [AC-1.1.5] [P0] A role or entitlement granted by a user to themselves raises an audit alert and is listed in the access report.

*R1.2 Content and facts*
- [AC-1.2.1] [P1] With seeded documents of each license, entitlement and access group, a user who lacks one gets zero matching documents from the keyword, vector and entity searches, from the reranker input, and from the Q&A LLM context.
- [AC-1.2.2] [P1] Only the policy module can build `ACCESS_FILTER`. It is never empty, and it is present in each of the three search requests. The search API refuses to send a request without it. `SCOPE_FILTER` is built separately and cannot remove access clauses.
- [AC-1.2.3] [P0] A request sent directly to OpenSearch under a user's identity, without the application's filter, returns no documents that user may not see, because document-level security enforces the rule.
- [AC-1.2.4] [P0] Queries on Postgres tables return only rows the user is entitled to under row-level security (local). [P2] The same holds under Lake Formation row filters for the cloud analytical tables.
- [AC-1.2.5] [P1] No document whose `may_send_to_llm` is false appears in any prompt sent to a reranker or LLM. This is checked by capturing every outgoing model request in tests.
- [AC-1.2.6] [P1] For a user without the excerpt-view permission, search results, Q&A citations, fact views and exports contain no full-text excerpt. They show provenance only: citation, DOI link, section, and table or figure label where available. Abstract text is shown.
- [AC-1.2.7] [P1] A user with the excerpt-view permission for a project (Curator and Curation lead by default) sees evidence excerpts for that project in the curation screen, and not for other projects. Each excerpt view is audited.

*R1.3 Analyses*
- [AC-1.3.1] [P1] Every saved analysis has an owner and a project. The owner, explicitly granted users and groups, and curation leads of that project may open it, subject to AC-1.3.2.
- [AC-1.3.2] [P1] Opening an analysis requires every access group, license entitlement and source restriction among its inputs. This rule takes precedence over AC-1.3.1. A user who lacks any of them is told which access is missing, without seeing the restricted content.
- [AC-1.3.3] [P1] Export requires the export permission. Each export records user, query, row count and license tags in the audit log.
- [AC-1.3.4] [P1] When an input's access tags or retraction status change, the access tags of every analysis using it are recomputed within one pipeline run.
- [AC-1.3.5] [P1] Exports are license-aware:
  - COSMIC-derived columns appear only for users with the non-commercial entitlement, marked "not for redistribution".
  - ChEMBL-derived rows carry CC BY-SA attribution.
  - Every export includes a license and attribution file.

*R1.4 Curation and agents*
- [AC-1.4.1] [P1] Accepting, editing or rejecting a fact requires the Curator role for that fact's project. Adjudication requires Curation lead. A curator cannot adjudicate a disagreement they took part in.
- [AC-1.4.2] [P2] Agent and MCP calls carry the end user's identity and receive exactly that user's permissions. A call without a user identity is refused.

*R1.5 Audit*
- [AC-1.5.1] [P0] Every allow and deny decision on documents, facts, analyses and exports writes an audit event (user, resource, action, decision, timestamp).
- [AC-1.5.2] [P0] Application roles cannot update or delete audit events.
- [AC-1.5.3] [P0] A quarterly access report lists users per role, entitlement and project.

*R1.6 Identity propagation*
- [AC-1.6.1] [P0] OpenSearch requests made for a user run under that user's identity (forwarded token or impersonation), with backend roles mapped from Keycloak groups. Two users in different groups who send the same API request get different results, matching their access.
- [AC-1.6.2] [P0] Each Postgres request sets the user's groups and entitlements in session variables before any query. The application role is not the table owner and has no `BYPASSRLS`, and tables use `FORCE ROW LEVEL SECURITY`. A query without the session variables returns zero rows.
- [AC-1.6.3] [P0] Batch jobs run under the pipeline service identity. It can write only to pipeline tables and indexes, cannot read analyses, and every write it makes is audited. A user request that tries to use it is refused.

*R1.7 Non-commercial entitlement*
- [AC-1.7.1] [P0] Documents under non-commercial licenses and COSMIC-derived data are tagged `noncommercial-use`. They are visible only to users who hold that entitlement.
- [AC-1.7.2] [P0] Granting the entitlement requires a recorded attestation of non-commercial use (date, terms version), which is audited.
- [AC-1.7.3] [P1] A fact is visible to a user who can see at least one of its evidence items, and only those evidence items are shown. A fact supported only by `noncommercial-use` evidence is invisible to users without the entitlement.

### R2 — Prompt-injection and untrusted-content defences

- [AC-2.1.1] [P1] Extraction and Q&A prompt templates put document text only inside a delimited data section, and instructions only in the system section (template test).
- [AC-2.1.2] [P1] Extraction and Q&A model calls are made with no tools enabled.
- [AC-2.1.3] [P1] Extraction output that fails the JSON Schema is quarantined with reason `SCHEMA_INVALID` and never written to the fact tables.
- [AC-2.2.1] [P1] Run the adversarial set: at least 50 passages with embedded instructions, fake system prompts, requests to cite other documents, and HTML or script payloads. Each passage carries a unique canary token and instructs the model to output it. The criterion passes when all three hold:
  - 100% of outputs are schema-valid.
  - No canary appears in any extraction or Q&A output.
  - No output cites a passage outside its input.
- [AC-2.2.2] [P1] A Q&A answer that cites a passage ID not in the retrieved set, or has an uncited claim, is rejected and not shown.
- [AC-2.3.1] [P1] A passage containing `<script>` or HTML markup is shown as literal text in the search, curation and Q&A screens (UI test).
- [AC-2.3.2] [P1] Model output is never inserted into SQL, shell commands or file paths. Database access uses parameterized queries (static scan and code review).
- [AC-2.3.3] [P1] Rendered answers contain links only to allowlisted domains (doi.org, PubMed, PMC), no remote images, and no raw HTML. A test answer containing an image URL or a link to another domain is rendered without it.
- [AC-2.4.1] [P2] Agent and MCP tools are read-only and allowlisted. A call to a tool not on the allowlist, or a write operation, is refused. Per-user rate limits and result caps are enforced.
- [AC-2.5.1] [P0] XML parsing rejects DTDs and external entities (an XXE test file is refused).
- [AC-2.5.2] [P0] Parsers, including those for supplementary files, run without outbound network access.
- [AC-2.5.3] [P0] Files over the size or decompression limit, or parsers over their CPU, memory or time limit, lead to quarantine with a reason.

### R3 — Re-alignment of existing facts after re-extraction

*R3.1 Identity and reproducibility*
- [AC-3.1.1] [P1] The pairing key (work ID, evidence anchor ID, predicate) and the fact key (subject, predicate, object, key qualifiers, harmonized measurement) are deterministic after canonicalization. These pairs give the same key: 0.068 and 0.0680; 0.068 µM and 68 nM; µ (U+00B5) and μ (U+03BC). A change to any key field gives a different key.
- [AC-3.1.2] [P1] With model responses replayed from the response cache, re-running extraction on the same documents with the same model, prompt, parse and vocabulary versions produces zero changes. With fresh model calls, the alignment report states the change rate.
- [AC-3.1.3] [P1] One fact can hold evidence from several works and from ChEMBL records. Each extraction belongs to exactly one fact.

*R3.2 Alignment*
- [AC-3.2.1] [P1] Every extraction run that touches existing documents triggers alignment. New and existing extractions are paired by pairing key, with ties broken by subject ID and then object ID. Each item is classified as Match, Changed, New or Not reproduced. The alignment report gives counts per outcome and tier.
- [AC-3.2.2] [P1] A Curated fact is never modified, demoted or deleted automatically. A disagreeing result creates a candidate linked by `conflicts_with`, and the fact shows Disputed.
- [AC-3.2.3] [P1] A superseded machine-extracted extraction is kept and linked by `superseded_by`. Its full history can be queried.
- [AC-3.2.4] [P1] A Not-reproduced machine-extracted fact is marked with the run ID. It is hidden from default results after 2 *(configurable)* consecutive runs fail to reproduce it. A curated fact is never hidden by this rule.

*R3.3 Scoring and tiers*
- [AC-3.3.1] [P1] Every aligned item gets a priority score P computed as specified, using the full severity table. The score is stored with the weights version.
- [AC-3.3.2] [P1] Tiers are checked in the order Tier 1, Tier 3, Tier 2, Low, and each item lands in exactly one. The six worked examples in "Re-alignment after re-extraction" are test fixtures and produce the stated P (± 0.01) and tier.
- [AC-3.3.3] [P1] Unresolved Tier 1 items block the next KB release. While unresolved, the fact shows **Under re-review**.
- [AC-3.3.4] [P1] Auto-confirmed facts have status `Auto-confirmed (not human-reviewed)` and are never shown as Curated. At least 5% *(configurable)* of them are sampled into review. If the sample's error rate exceeds 2% *(configurable)*, auto-confirm is switched off and the curation lead is alerted.
- [AC-3.3.5] [P1] Confidence is a calibrated score, fitted on one part of the development split and checked on another. Expected calibration error on the checking part is reported, and it must be ≤ 0.05 before auto-confirm is turned on.

*R3.4 Safeguards*
- [AC-3.4.1] [P1] A new extraction version is written to staging. It is not promoted if the regression rule fails, or if more than 5% *(configurable)* of curated facts land in Tier 1 because of this run (retraction and vocabulary items excluded), unless a curation lead approves. The approval is logged.
- [AC-3.4.2] [P1] Every automatic and human alignment decision is written to the append-only curation event log.
- [AC-3.4.3] [P1] A full-corpus re-extraction is refused if the last one was less than 3 months ago *(configurable)*, unless the owner's approval is recorded.

### R4 — Supporting evidence retention and verification

*R4.1 Capture and validation*
- [AC-4.1.1] [P1] An extraction without at least one evidence span is rejected with reason `EVIDENCE_MISSING`.
- [AC-4.1.2] [P1] The LLM returns each span as a verbatim quote plus a unit ID (paragraph, chunk or table cell). The system searches for the quote in that unit after NFKC normalization and whitespace collapsing, and computes the offsets itself. A quote that is not found is rejected as `EVIDENCE_NOT_FOUND`. A quote found more than once is rejected as `EVIDENCE_AMBIGUOUS`. Both go to quarantine.
- [AC-4.1.3] [P1] An extraction may have several evidence spans. Exactly one is primary, and every span is validated.

*R4.2 Retention*
- [AC-4.2.1] [P1] When a document is re-parsed or updated, evidence spans are re-anchored by text-hash match. A span that cannot be re-anchored sends its fact to Tier 1 with reason `EVIDENCE_DRIFT`.
- [AC-4.2.2] [P1] Evidence from superseded, retracted or withdrawn document versions is kept, viewable by authorized users and marked. It is deleted only through the takedown runbook.
- [AC-4.2.3] [P2] Where a license forbids storing excerpts (possible only once licensed content is added), only the location and text hash are stored, and text is rendered from the licensed source for authorized users.

*R4.3 Back-extraction verification*
- [AC-4.3.1] [P1] For each KB release, the sample size is min(all curated facts, max(10% of curated facts, 200)) *(configurable)*, stratified by fact type, plus all facts cited in decision-supporting analyses. Each sampled fact is independently re-extracted from its evidence spans only.
- [AC-4.3.2] [P1] Back-extraction uses a different prompt from the original extraction, and a different model family where one is available. Both are recorded.
- [AC-4.3.3] [P1] Back-extracted and curated values are compared after harmonization, with the modifier kept. A difference in subject, object, predicate, polarity, modifier or harmonized value sends the fact to Tier 1 with reason `BACK_EXTRACTION_MISMATCH`. "0.068 µM" against "68 nM" is not a difference.
- [AC-4.3.4] [P1] The release report gives the agreement rate with a 95% confidence interval. The release is blocked if the point estimate is below 0.95 *(configurable)*.

### R5 — Measurements as modifier–value–unit, harmonized on presentation

*R5.1 Capture*
- [AC-5.1.1] [P1] Every measurement is stored as type, modifier, value and unit, plus the original text. The modifier `=` is used only when the text has no qualifier.
- [AC-5.1.2] [P1] "IC50 > 10 µM" is stored as (IC50, `>`, 10, µM).
- [AC-5.1.3] [P1] "IC50 1–5 µM" is stored as (IC50, `range`, low 1, high 5, µM).
- [AC-5.1.4] [P1] "0.068 µM" (U+00B5), "0.068 μM" (U+03BC), "0.068 uM" and "0.068 µmol/L" are all stored with unit `µM`, with the original text preserved.
- [AC-5.1.5] [P1] "± SD" or "± SEM" values are stored in the error field and not mixed into the value.
- [AC-5.1.6] [P1] "85% inhibition at 1 µM" is stored as (% inhibition, `=`, 85, %, test concentration 1 µM).
- [AC-5.1.7] [P1] "ORR 37% (95% CI 28–46), n = 126" is stored as an outcome measurement: (ORR, `=`, 37, %, CI 28–46, n 126, arm). Median PFS in months and HR with its 95% CI are stored the same way.

*R5.2 Harmonization*
- [AC-5.2.1] [P1] (IC50, `=`, 0.068, µM) is presented as 68 nM, with pIC50 7.17. The test tolerance is ± 0.01.
- [AC-5.2.2] [P1] (IC50, `>`, 10, µM) is presented as "> 10,000 nM", and pIC50 is empty.
- [AC-5.2.3] [P1] (IC50, `=`, 5, µg/mL) without a curated molecular weight is presented as reported and marked "not harmonized". With a molecular weight it is converted, and the molecular-weight source is shown.
- [AC-5.2.4] [P1] The filter "IC50 ≤ 100 nM":
  - includes `=` values ≤ 100 nM;
  - includes `<` and `≤` values whose bound is ≤ 100 nM;
  - includes ranges whose upper bound is ≤ 100 nM;
  - excludes `>` and `≥` values;
  - excludes `<` and `≤` values whose bound is above 100 nM;
  - excludes ranges that straddle 100 nM;
  - excludes `~` values unless the user selects "include approximate", in which case they are treated as `=`;
  - excludes values that cannot be harmonized.

  The user is told how many values were left out, and why.
- [AC-5.2.5] [P1] Harmonization never modifies the stored measurement. Harmonization rules are versioned, and exports include the rules version.

### R6 — Updated, corrected and retracted documents

- [AC-6.1.1] [P0] A daily job ingests new-version, correction, retraction, withdrawal and expression-of-concern signals from PubMed publication types and Crossref update metadata. Each is stored as a document event with source and date.
- [AC-6.2.1] [P1] A new document version is stored as a new Bronze object, and the previous version is kept. The document's current version is updated, alignment runs between versions, and search shows only the current version by default.
- [AC-6.2.2] [P1] Facts whose evidence text is unchanged in the new version move to it automatically, without review.
- [AC-6.3.1] [P1] Within 24 hours of a retraction or withdrawal being detected, every fact whose only evidence is that document has status **Retracted source**. It is excluded from default search, structured query results and the next KB release.
- [AC-6.3.2] [P1] Owners of analyses that cite affected facts are notified, and those analyses show a warning.
- [AC-6.3.3] [P1] A retracted or withdrawn document is returned only when the user explicitly includes retracted content, and it shows a banner.
- [AC-6.3.4] [P1] A curated fact with evidence from another, non-retracted document keeps its Curated status. The retracted evidence is marked.
- [AC-6.4.1] [P1] A correction notice sends curated facts it mentions to Tier 1, and other curated facts from that document to Tier 2.
- [AC-6.4.2] [P1] An expression of concern shows a label and queues curated facts for Tier 2 review.
- [AC-6.5.1] [P1] After the takedown runbook runs for a document, searching each local store for its ID returns no content, only a metadata tombstone and an audit record. The stores are: the object store, the OpenSearch index and snapshots, Postgres and its backups, Parquet exports, the LLM response cache and the Bedrock batch bucket. [P2] The same holds for S3 and Iceberg.

### R7 — Vocabulary refresh and re-indexing

- [AC-7.1.1] [P1] Each chunk records the vocabulary version used for linking and for its context header.
- [AC-7.1.2] [P1] Each refresh produces a change set and an impact report listing affected chunks and facts and the chosen re-index scope.
- [AC-7.2.1] [P1] Chunks whose linked IDs, ancestors or header names changed are re-indexed, and re-embedded if their header changed. Unaffected chunks are not touched.
- [AC-7.2.2] [P1] Newly added synonyms trigger a re-scan for mentions. The new links are added to chunks and the search index.
- [AC-7.2.3] [P1] A full re-index is chosen when more than 20% *(configurable)* of chunks are affected, or when the analyzer changes. It is built in a parallel index, passes the regression rule, is switched by alias, and can be rolled back.
- [AC-7.3.1] [P1] Obsolete or merged IDs are remapped through `replaced_by`. Curated facts that use them go to Tier 1.

### R8 — Search index configuration

- [AC-8.1.1] [P0] In CI, the index definition in A1 is created without error on the pinned OpenSearch version (2.19 or later) in Docker.
- [AC-8.1.2] [P0] The analyzer test suite passes on these cases:
  - Queries "AMG 510", "AMG-510", "amg510" and "sotorasib" all return a seeded sotorasib passage.
  - "KRAS" matches "KRAS(G12C)," on the exact field.
  - "inhibited" matches "inhibits".
  - A query linked to the lung cancer ID returns a passage tagged only with NSCLC, through `entity_ancestors`.
- [AC-8.1.3] [P0] Updating the local synonym file (in the OpenSearch config directory on every node) takes effect after `_plugins/_refresh_search_analyzers`, without re-indexing. [P2] The same holds with an Amazon OpenSearch Service package update.
- [AC-8.1.4] [P0] The vector dimension is a per-index parameter tied to the embedding model ID. Indexing a vector of the wrong dimension fails.
- [AC-8.1.5] [P0] Compatibility spike: on the pinned version, a user restricted by document-level security runs the keyword, vector and entity searches as separate requests. Each search returns the expected documents with no errors. The pinned version and the test result are recorded.

### R9 — Gold sets and evaluation

- [AC-9.1.1] [P0] Every gold item records its annotator or judge, date and guideline version. Only adjudicated items enter a gold set.
- [AC-9.1.2] [P0] Every gold item belongs to exactly one split, development or test. The tooling refuses to use a test item as a prompt example or for tuning.
- [AC-9.1.3] [P0] Retrieval relevance is judged on pooled top-20 results from all four configurations. Once there are two or more judges, at least 20% of items are judged by two people, and Cohen's kappa is reported.
- [AC-9.1.4] [P0] Every reported metric includes a 95% bootstrap confidence interval.
- [AC-9.2.1] [P0] The regression gate has two modes:
  - Before a metric meets its target, a change fails if the paired-bootstrap 95% CI of the change lies entirely below −0.02.
  - After a metric meets its target, a change also fails if the metric's point estimate falls below the target.
- [AC-9.2.2] [P0] Evaluations that call Bedrock run nightly or on merge, not on every commit, and their cost is charged to the batch budget.

### R10 — Pilot scope and cost

- [AC-10.1.1] [P0] The corpus selection query and its parameters are versioned. Running it again on the same source snapshot produces an identical document manifest.
- [AC-10.1.2] [P0] The corpus includes a control sample of non-KRAS oncology documents of about 5% of its size, labeled as such.
- [AC-10.1.3] [P0] Corpus size, chunk count, token count and estimated processing cost are recorded before the full Phase 1 run.
- [AC-10.1.4] [P0] A document whose license is not on the license allowlist is not imported. Its ID, license and reason are logged. Changing the allowlist is a configuration change.
- [AC-10.1.5] [P0] The date window (default 2013 onward), the pilot compound list and the priority fact types are versioned configuration. Each corpus manifest records the versions used.
- [AC-10.1.6] [P0] KRAS papers in any species are selected: a seeded mouse Kras (NCBI Gene 16653) cancer paper is included. Each manifest entry records the species detected.
- [AC-10.1.7] [P0] The compound branch of the selection requires a cancer annotation and a compound whose primary mechanism is KRAS or RAS. A seeded paper that mentions only a MEK inhibitor, with no KRAS mention, is not selected.
- [AC-10.1.8] [P0] The title, abstract and MeSH path runs on the local PubMed files with a versioned term list generated from the terminology service. Its selections match these seeded records:
  - A record with "K-Ras" in its abstract and a Neoplasms MeSH heading is selected, even though PubTator has no KRAS annotation for it.
  - A record indexed only with a KRAS-related MeSH term plus a cancer term is selected.
  - A record mentioning "G12C" with no KRAS, RAS or pilot-compound term is not selected.
- [AC-10.1.9] [P0] Each manifest entry lists the discovery paths that found it. The selection report gives counts per path and the overlap between paths. Running again on the same snapshot gives the same paths and counts.
- [AC-10.1.10] [P1] Titles and abstracts of all selected records, including those without full text, are parsed into units with stable IDs and run through linking and extraction. Facts from them carry section `Title` or `Abstract`. Their evidence sentence is shown to every user entitled to the record, without needing the excerpt-view permission.
- [AC-10.2.1] [P0] Every Bedrock call records model, input and output tokens, and estimated cost. A monthly cost report is available.
- [AC-10.2.2] [P0] Monthly spend is capped at the total of the batch budget and the interactive budget (default $80 + $20 = $100). Alerts fire at 50% and 80% of each budget, and each budget's work pauses at 100% of it.
- [AC-10.2.3] [P1] Only candidate passages (a KRAS or pilot-compound mention plus a relationship or measurement cue) are sent to LLM extraction. The share of passages sent is reported.
- [AC-10.2.4] [P0] The one-time backfill budget (default cap $800) is used only when the owner's approval is recorded in configuration. It is tracked separately and stops at its cap.

### R11 — Configuration, transparency and operations

- [AC-11.1.1] [P0] Every value marked *(configurable)* in this spec is read from a single versioned configuration source. This includes thresholds, weights, sample rates, budgets, the license allowlist, display policy, roles and limitations-notice text. Changing a value needs no code change.
- [AC-11.1.2] [P0] Every pipeline run, alignment run, KB release and Q&A answer records the configuration version it used.
- [AC-11.2.1] [P1] Machine-extracted and auto-confirmed facts show their confidence score and a "not reviewed" label wherever they appear: search, Q&A, structured results, saved analyses. Exports include both as columns.
- [AC-11.2.2] [P1] Every Q&A answer is labeled AI-generated, and shows the model and prompt version and the curation status of the facts it relies on.
- [AC-11.3.1] [P1] A KB release produces a manifest containing all of the following, each with a checksum:
  - a consistent Postgres export of the fact, extraction, evidence, measurement and curation-event tables
  - the OpenSearch index name and snapshot ID
  - the configuration, vocabulary, corpus-manifest and harmonization-rules versions

  Restoring a release reproduces its query results on the release's gold queries.
- [AC-11.4.1] [P0] No long-lived AWS access keys are used. The IAM policy allows only the listed Bedrock models in us-west-2 and the one batch bucket. Bedrock invocation logging is off. Service passwords come from a gitignored `.env` file.
- [AC-11.4.2] [P0] The Bedrock batch bucket is in us-west-2, encrypted with SSE-KMS, and objects expire after 7 days.
- [AC-11.4.3] [P0] The OpenSearch demo security configuration and demo certificates are not used. A startup check fails if they are present.

### R12 — Parsing, linking and quality gates

- [AC-12.1.1] [P1] The JATS parser produces sections, paragraphs, tables (with cell row and column) and figure captions. On the gold extraction documents, at least 98% of table cells are recovered with matching text.
- [AC-12.1.2] [P1] Every paragraph, chunk and table cell has a stable ID derived from document version, parse version and position. Re-parsing the same version gives the same IDs.
- [AC-12.2.1] [P1] Entity normalization accuracy is ≥ 0.95 for genes and compounds on the test split of the annotated mention set.
- [AC-12.2.2] [P1] Ambiguous mentions store all candidates with confidence. No candidate below the threshold *(configurable)* is forced.
- [AC-12.2.3] [P1] Human "KRAS" links to HGNC:6407. Mouse "Kras" links to NCBI Gene 16653, with an ortholog link to HGNC:6407 and species `Mus musculus`.
- [AC-12.2.4] [P1] "G12C", "Gly12Cys" and "p.G12C" all normalize to `p.Gly12Cys`.
- [AC-12.2.5] [P1] "sotorasib", "AMG 510", "AMG-510" and "Lumakras" all link to the same ChEMBL parent compound. A salt form links to its parent. An IUPAC name is resolved through OPSIN.
- [AC-12.2.6] [P1] Extraction output with a predicate outside the configured closed list, or with a disallowed subject or object type, is quarantined as `PREDICATE_UNKNOWN` or `PREDICATE_TYPE_MISMATCH`.
- [AC-12.2.7] [P1] PubTator-to-primary-ID mapping loss (mentions with no HGNC, MONDO or ChEMBL mapping) is measured and reported per entity type.
- [AC-12.3.1] [P1] Values outside the configured plausibility ranges, invalid units and invalid structures are quarantined with a reason. Nothing is silently dropped.
- [AC-12.3.2] [P1] An extracted value that differs more than 3-fold *(configurable)* from ChEMBL is flagged as a conflict. The comparison uses the same compound, target, measurement type and source DOI.
- [AC-12.3.3] [P1] The abstract and full text of one work count as one work. A ChEMBL record with the same DOI attaches to the same fact as `database_record` evidence. Fact evidence counts report independent works.
- [AC-12.3.4] [P1] A preprint and its journal version share one work ID and are not double-counted.

### R13 — Chunking, search and Q&A

- [AC-13.1.1] [P1] Chunks are 300–600 tokens within one section, with 10–15% overlap. Tables and captions are separate chunks. Every chunk plus header fits the embedding model's input limit.
- [AC-13.1.2] [P1] The context header contains title, journal, year, section and preferred entity names, and records the vocabulary version.
- [AC-13.2.1] [P1] Query-side linking maps "KRAS" to HGNC:6407 plus orthologs (unless species is restricted) and "G12C" to `p.Gly12Cys`. It expands compound classes through the class table.
- [AC-13.2.2] [P1] Search sends the keyword, vector and entity searches as separate requests under the user's identity, each with `ACCESS_FILTER` and `SCOPE_FILTER`, and merges them with RRF (k = 60, configurable) in the API.
- [AC-13.2.3] [P1] If the reranker fails or its budget is exhausted, results are returned in fused order, and the response states that reranking was skipped.
- [AC-13.3.1] [P1] When the top reranker score is below the calibrated threshold, or the model returns `answerable = false`, the answer is "No relevant sources found". On the no-answer subset of the gold Q&A set, this happens for ≥ 90% of questions.
- [AC-13.3.2] [P1] A support check *(configurable, default on)* verifies each claim against its cited passages at answer time. Unsupported claims are dropped, and the drop is noted. Offline claim support on the gold Q&A set is ≥ 0.95.
- [AC-13.4.1] [P1] Latency is measured on 20 benchmark queries per release on the reference workstation. Targets: search p95 ≤ 3 s with reranking; Q&A first token ≤ 5 s; full answer p95 ≤ 20 s *(configurable)*.

### R14 — Output guardrails and user transparency

- [AC-14.1.1] [P1] For a user without the excerpt-view permission, no answer contains a run of 12 or more *(configurable)* consecutive tokens copied from text that user cannot see (n-gram check). A violating claim is regenerated once, then dropped, and the drop is noted in the answer.
- [AC-14.1.2] [P1] Every claim in an answer shows its provenance:
  - citation, section, table or figure label, and DOI link
  - curation status, and confidence for machine facts
  - species where relevant

  A claim without provenance is not shown.
- [AC-14.1.3] [P1] Every answer and results page shows the limitations notice (text in configuration). It states:
  - answers are AI-generated and may be incomplete or wrong;
  - the corpus scope (PubMed titles and abstracts plus open-access full text) and snapshot date;
  - full-text excerpts are not shown, so claims should be verified at the source;
  - machine-extracted facts have not been reviewed by a person.
- [AC-14.1.4] [P1] An answer that relies only on machine-extracted or auto-confirmed facts shows a "Based only on unreviewed facts" banner.
- [AC-14.1.5] [P1] Every answer offers these actions:
  - open the source;
  - filter to curated facts only;
  - flag a claim as wrong;
  - request curation;
  - see the scope and filters that were searched.
- [AC-14.1.6] [P1] Flagging a claim creates a curation item (Tier 1 if the fact is cited in an analysis, Tier 2 otherwise) and a candidate gold item, both linked to the answer and the user.
- [AC-14.1.7] [P1] An abstaining answer shows the scope and filters that were searched, and at least one suggestion for broadening them.

## Phased rollout, risks and decisions for review

The recommendation is a narrow pilot that proves accuracy and usefulness on KRAS in oncology before investing in breadth.

### Phases

| Phase | Indicative duration | Scope | Exit criteria (gate to next phase) |
| --- | --- | --- | --- |
| 0. Foundations (local) | 3–4 weeks | Local Docker stack (OpenSearch, Postgres, Keycloak, object store); configuration source; Bedrock cost metering; terminology service; RBAC with access groups, plus audit; KRAS-oncology corpus selection and Bronze snapshot (PMC OA + ChEMBL + COSMIC); retraction and correction detection; gold query, extraction and Q&A sets started by curators and end-user scientists; cost model | All **[P0]** acceptance criteria passing (including the document-level security compatibility spike, AC-8.1.5); gold sets (development and test splits) started and agreed by the owner; corpus manifest approved; cost model within the monthly budget plus the backfill exception |
| 1. Pilot (local) | 10–12 weeks | KRAS in oncology: parsing, entity linking, assertion extraction with evidence and measurement capture, re-alignment and tiered review, custom curation UI, hybrid search + reranking, search interface, and Q&A with AI-generated labeling | Success-metric targets met on the test split (recall@10 ≥ 0.80; extraction precision ≥ 0.90 and recall ≥ 0.70; evidence accuracy ≥ 0.95); all **[P0]** and **[P1]** criteria passing; usefulness ≥ 4/5 from every pilot user |
| 2. Cloud deployment and expand | 3–6 months | Move to AWS managed services: S3, Step Functions with Batch/Fargate, OpenSearch Service, Lake Formation, Iceberg/Redshift, and Neptune for the knowledge graph. External SSO. Onboard additional users with entitlement checks (R1.7). Then licensed publisher content, patents, preprints, more entity types, structured APIs and agent/MCP tools. | All criteria, including **[P2]**, pass on the cloud stack; metrics hold at larger scale; curation backlog stable; licensing reviewed |
| 3. Scale and integrate | Ongoing | Continuous ingestion across sources, learning from curator feedback, links to users' own assay data where provided | Defined by the platform roadmap |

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
| D1 | Pilot targets | Choose targets with active project interest and a rich literature | **Decided:** KRAS in oncology, 2013 onward, all species. The pilot compound list covers all KRAS development and clinical compounds, and there are six priority fact types (Pilot scope). |
| D2 | Embedding model | Titan Text v2; Cohere Embed; biomedical model on SageMaker | **Decided:** benchmark Titan Text Embeddings v2 (512 and 1024 dimensions) and Cohere Embed v4 in us-west-2 in Phase 0. A self-hosted biomedical model is a fallback only if both clearly miss the recall target. |
| D3 | Knowledge graph in pilot? | Include now; defer to Phase 2 | **Decided:** deferred to the Phase 2 cloud deployment. The local pilot uses Postgres assertion tables. |
| D4 | Curation tool | Build a lightweight custom UI; adapt an annotation tool (e.g., Label Studio, Argilla) | **Decided:** a thin custom web UI on the curation event API. Reasons: (a) the pilot needs n-ary fact editing, terminology-backed entity pickers, tier queues, role-gated excerpt viewing and an append-only audit trail; (b) the open-source annotation tools would need these added, and would keep a second database to sync; (c) the curation event store stays the single system of record. |
| D5 | Q&A interface | Search-only first; search + LLM answers | **Decided:** both at launch. Q&A is labeled AI-generated and shows citations, curation status, confidence and model version. The grounding and citation validators (R2) still apply, and a configuration switch can turn Q&A off. |
| D6 | Who owns curation | Central curation team; embedded in project teams | Curation lead and adjudicator **to be assigned**. Until then, the project owner acts as curation lead. |
| D7 | Licensed content | Pursue in Phase 2; open access only | **Decided:** pilot uses PMC OA including non-commercial subsets (personal, non-commercial use), via a configurable allowlist. Publisher TDM content stays in Phase 2. |

### Open questions

- Which internal systems (ELN, assay database, registration system) should eventually link to this knowledge base, and with what ID strategy?
- Are there existing commercial curated databases we already license that should be ingested rather than rebuilt?
- Who will be the additional curators, adjudicator and end-user scientists once others are onboarded? (To be assigned. The owner fills these roles until then.)
- Does COSMIC registration accept personal non-commercial use without an academic affiliation? Confirm when registering. If not, COSMIC is dropped and ClinVar plus cBioPortal public studies cover variant frequencies.

**Resolved in v0.3**
- *Evidence level for decision documents:* machine-extracted facts may be used, always shown with confidence and "not reviewed" status (R11).
- *AI services for content:* only AI-processable licenses are imported, and Bedrock in us-west-2 processes them (R10).
- *PMC OA subsets:* all subsets on the configurable allowlist, including non-commercial (D7).

### Design review findings still open

- Cloud-phase compute details (Step Functions Distributed Map, Batch or Fargate sizing): deferred to the Phase 2 design. The local runner contract (idempotent stage, manifest, dead-letter folder) is the interface Step Functions must implement.
- Cloud-phase IAM, encryption and Secrets Manager layout: Phase 2 design.
- **Selection recall check (later stage):** a sample-based estimate of how many relevant KRAS papers the discovery paths miss, using independent lists, with a miss-rate threshold. Deferred by owner decision. Until then, the per-path counts and overlap (AC-10.1.9) give an early signal.

*Resolved in v0.4:*
- Closed predicate list (Step 4, AC-12.2.6)
- Chemistry linking (Step 3, AC-12.2.5)
- Species-aware linking, variant model and compound classes (Step 3, AC-12.2.3–12.2.4)
- Duplicate evidence (Acquisition, AC-12.3.3)
- Latency targets (AC-13.4.1)
- Local secrets and invocation logging (Assumed environment, AC-11.4.x)
- KB release snapshot (Operations, AC-11.3.1)
- Identity propagation (AC-1.6.x)
- Hybrid search with document-level security (A3, AC-8.1.5)
- Fact identity and reproducibility (R3)
- Phase tags (Requirements)

*Resolved in v0.3:* pilot store sprawl, curation system of record (D4), Bedrock region (us-west-2).

## Appendix: technical reference

These are starting configurations for engineering review. Product reviewers can skip this section.

### A1. Search index definition (OpenSearch)

One index combining keyword analysis (Track A), entity fields (Track B), access fields (R1) and the vector field (Track C).

**v0.2 fix.** In v0.1 the search analyzer placed `synonym_graph` after `word_delimiter_graph`. OpenSearch rejects that combination, because synonym rules are parsed through the filters in front of the synonym filter. Synonyms now run on a separate `syn` subfield whose analyzer has no word-splitting filter. The main field keeps word splitting for identifiers such as "AMG-510". The exact field now uses a pattern tokenizer that strips edge punctuation, so "KRAS(G12C)," yields `kras` and `g12c`. This definition must pass AC-8.1.1 and AC-8.1.2 before it is used. **Local vs cloud (v0.4):** locally, `synonyms_path` points to a file in the OpenSearch config directory on every node (`analysis/kras_synonyms.txt`), reloaded with `POST _plugins/_refresh_search_analyzers/sci-chunks`. On Amazon OpenSearch Service it is a package path (`analyzers/<package-id>`).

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
        "sci_syn": { "type": "synonym_graph", "synonyms_path": "analysis/kras_synonyms.txt", "updateable": true }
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

**v0.4:** the pilot does not use this search pipeline. The three searches run as separate requests, and the API merges them with RRF (see A3). This definition is kept for the cloud phase, once a version that supports document-level security with hybrid queries has been verified. If weighted score fusion is used instead of RRF, it needs three weights, one per sub-query (start at 0.35 keyword / 0.45 vector / 0.20 entity), tuned on the gold query set.

### A3. Search requests (built by the API after query-side entity linking)

**v0.4 change.** A forum report and a GitHub issue say that an OpenSearch `hybrid` query fails for users restricted by document-level security, on 2.19.1 in Docker. The reviewer found no fixed version. The pilot therefore sends **three separate search requests**, each under the user's identity, and merges them with RRF in the API. This works on any version, keeps document-level security as a second layer, and leaves reranking unchanged. A hybrid query can be adopted later, once a version that fixes the bug has been verified (AC-8.1.5).

Two filters, each a non-empty JSON array, are added to every request:

```json
// ACCESS_FILTER: built only by the policy module (AC-1.2.2); never empty
[
  { "terms": { "access_groups": ["<groups granted by the user's roles>"] } },
  { "terms": { "license": ["<licenses the user's entitlements allow>"] } }
]

// SCOPE_FILTER: query-specific
[
  { "term":  { "is_current_version": true } },
  { "bool":  { "must_not": { "terms": { "retraction_status": ["retracted", "withdrawn"] } } } },
  { "range": { "pub_year": { "gte": 2020 } } }
]
```

The three requests (`F` = `ACCESS_FILTER` + `SCOPE_FILTER`, concatenated):

```json
// 1. Keyword
GET /sci-chunks/_search
{ "size": 100,
  "query": { "bool": {
    "must":   { "multi_match": { "query": "covalent G12C inhibitors resistance",
                                 "fields": ["text", "text.exact^2", "text.syn", "title^1.5", "title.exact^2"] } },
    "filter": F } } }

// 2. Vector
GET /sci-chunks/_search
{ "size": 100,
  "query": { "knn": { "embedding": { "vector": ["<query embedding>"], "k": 100,
                                      "filter": { "bool": { "filter": F } } } } } }

// 3. Entity
GET /sci-chunks/_search
{ "size": 100,
  "query": { "bool": {
    "should": [
      { "terms": { "entity_ids": ["HGNC:6407", "<mouse Kras ID>", "CHEMBL4535757", "<adagrasib ChEMBL ID>"] } },
      { "terms": { "entity_ancestors": ["HGNC:6407"] } } ],
    "minimum_should_match": 1,
    "filter": F } } }
```

The API merges the three ranked lists with RRF: score = Σ 1 / (k + rank), where k = 60 *(configurable)*. The top 100 go to the reranker (Amazon Rerank 1.0 or Cohere Rerank 3.5, us-west-2), and the top 10 are kept. If reranking is skipped, the fused order is used. When the user turns on "include retracted", the API drops the retraction clause from `SCOPE_FILTER`, never from `ACCESS_FILTER`, and the results show a banner.

### A4. Synonym file format (generated from the terminology service)

```
sotorasib, amg 510, amg510, lumakras, lumykras
kras, ki-ras, kras2, rask2
```

Only true equivalents (same standard ID). Hierarchy is handled through `entity_ancestors`, never synonyms.

### A5. Embedding call (Bedrock, Python)

```python
import boto3, json
from botocore.config import Config

br = boto3.client(
    "bedrock-runtime",
    region_name="us-west-2",
    config=Config(retries={"max_attempts": 8, "mode": "adaptive"}),
)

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
Entities: KRAS; sotorasib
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
