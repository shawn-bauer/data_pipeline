# Sandbox fixtures (WU14)

Hostile and well-formed XML inputs for `kras.sandbox`. Every `*.xml` file here is plain text and must stay
refused by `kras.sandbox.xml_safe` except `article_ok.xml`.

| File | Attack or purpose |
| --- | --- |
| `xxe_file.xml` | external entity reading a local file (XXE) |
| `xxe_parameter_entity.xml` | external parameter entity pointing at a remote DTD (192.0.2.1 is the documentation range, never routed) |
| `billion_laughs.xml` | nested internal entities (exponential expansion) |
| `quadratic_blowup.xml` | one large entity referenced many times |
| `entity_declaration_internal.xml` | harmless internal entity: still refused |
| `doctype_public_no_subset.xml` | the public DOCTYPE line PubMed files carry: refused today (see the WU16 note in `src/kras/sandbox/xml_safe.py`) |
| `article_ok.xml` | well-formed PubMed-like file with namespaces, tails and mixed content |

Binary bombs (gzip, zip) and oversize files are not committed: `tests/support/sandbox_fixtures.py` builds them
deterministically (fixed mtimes, fixed compression level) in each test's temporary directory.

`parsers/` holds the test parsers that run inside the sandbox container (mounted read-only).
