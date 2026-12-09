"""License normalisation and the import gate (AC-10.1.4, AC-10.1.13).

Sources spell licenses in many ways (PMC OA file list: ``CC BY``, ``CC BY-NC``, ``NO-CC CODE``;
Europe PMC and publishers: ``cc-by``, ``CC-BY-4.0``, license URLs). ``normalise_license`` maps
them deterministically to one class name; ``LicenseGate`` compares the class with the
configured ``selection.license_allowlist``. The allowlist is configuration only: changing it
changes the decisions with no code change (the stage that applies the gate declares the key, so
a changed allowlist also invalidates earlier decision outputs).

Rules, in order:

1. missing, empty or whitespace: class ``MISSING``, not allowed;
2. a string that is, as a whole, a Creative Commons URL (``[https://][www.]creativecommons.org/
   licenses/<terms>[/<version>][/][legalcode]`` or ``publicdomain/zero[/<version>][/]``) is read
   like the terms it names. A URL that is only part of the text (``CC BY-NC-ND (formerly
   creativecommons.org/licenses/by/4.0/)``) or on a look-alike host never decides the class: it
   goes the token route below and, being no known spelling, ends as ``UNKNOWN``;
3. the text is lower-cased and runs of spaces, underscores and slashes become ``-``; a trailing
   version (``-4.0``, ``-3``) is dropped, since the allowlist is per class, not per version;
4. the result must be one of the table below, otherwise class ``UNKNOWN`` (not allowed).

Normalisation table (input after rule 3 -> class):

=====================================  ==================
``cc0``, ``cc0-1.0``, ``cc-zero``       ``CC0``
``cc-by``                               ``CC-BY``
``cc-by-sa``                            ``CC-BY-SA``
``cc-by-nc``                            ``CC-BY-NC``
``cc-by-nc-sa``                         ``CC-BY-NC-SA``
``cc-by-nd``                            ``CC-BY-ND``
``cc-by-nc-nd``                         ``CC-BY-NC-ND``
``no-cc-code``, ``no-cc``, ``none``     ``NO-CC``  (PMC: no machine-readable license)
``other``, ``unknown``                  ``NO-CC``
anything else                           ``UNKNOWN``
=====================================  ==================

ND classes and ``NO-CC`` are recognised so that decisions name them, but none is on the default
allowlist. ``pubmed-abstract`` is NOT produced from a source string: it is assigned by the
PubMed connector to titles and abstracts only (``ABSTRACT_CLASS``), so a document cannot claim
it by spelling it in its metadata. Public-domain wording without a CC0 dedication
(``public domain``) is ``UNKNOWN``: it is not machine-verifiable as a license grant.

The allowlist itself may name only ``ALLOWLISTABLE_CLASSES``: the CC classes the table
produces (not ``NO-CC``) and ``pubmed-abstract``. ``MISSING``, ``UNKNOWN``, ``NO-CC`` and any
other string make ``LicenseGate`` construction fail (and the configuration schema refuse to
load), so no edit of the allowlist can import a document that has no usable license.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from kras.config.canonical import canonical_bytes
from kras.config.schema import ALLOWLISTABLE_LICENSE_CLASSES
from kras.config.types import LoadedConfig
from kras.runner.objectstore import ObjectStore, safe_name
from kras.sandbox.quarantine import clean_text

log = logging.getLogger(__name__)

ABSTRACT_CLASS = "pubmed-abstract"
CLASS_MISSING = "MISSING"
CLASS_UNKNOWN = "UNKNOWN"
CLASS_NO_CC = "NO-CC"
MAX_RAW_CHARS = 200
ALLOWLISTABLE_CLASSES: tuple[str, ...] = ALLOWLISTABLE_LICENSE_CLASSES

# Applied with ``fullmatch`` to the whole stripped, lower-cased string, never ``search``: a CC
# URL inside other text, or on a look-alike host, must not decide the class.
_CC_URL = re.compile(
    r"(?:https?://)?(?:www\.)?creativecommons\.org/"
    r"(?:licenses/(?P<terms>[a-z]+(?:-[a-z]+)*)|publicdomain/(?P<pd>zero))"
    r"(?:/(?:\d+(?:\.\d+)?)?)?(?:/?legalcode)?/?"
)
_SEPARATORS = re.compile(r"[\s_/]+")
_VERSION = re.compile(r"-v?\d+(?:\.\d+)?$")
_CC0 = re.compile(r"cc0(?:-1\.0|-universal)?")

_TABLE: Mapping[str, str] = {
    "cc0": "CC0",
    "cc-zero": "CC0",
    "cc-by": "CC-BY",
    "cc-by-sa": "CC-BY-SA",
    "cc-by-nc": "CC-BY-NC",
    "cc-by-nc-sa": "CC-BY-NC-SA",
    "cc-by-nd": "CC-BY-ND",
    "cc-by-nc-nd": "CC-BY-NC-ND",
    "no-cc-code": CLASS_NO_CC,
    "no-cc": CLASS_NO_CC,
    "none": CLASS_NO_CC,
    "other": CLASS_NO_CC,
    "unknown": CLASS_NO_CC,
}


# traces: AC-10.1.4
def normalise_license(raw: str | None) -> str:
    """The license class of a source's license string (see the module docstring)."""
    if raw is None or not raw.strip():
        return CLASS_MISSING
    text = raw.strip().lower()
    url = _CC_URL.fullmatch(text)
    if url:
        text = "cc0" if url.group("pd") else f"cc-{url.group('terms')}"
    text = _SEPARATORS.sub("-", text).strip("-")
    if _CC0.fullmatch(text):  # "cc0-1.0", "cc0-universal": the dedication itself
        text = "cc0"
    text = _VERSION.sub("", text)
    return _TABLE.get(text, CLASS_UNKNOWN)


@dataclass(frozen=True)
class ImportDecision:
    """Whether one document (or one part of a work) is imported, and why.

    ``doc_id`` names the document or part, for example ``PMID:123#abstract`` or
    ``PMC:PMC1234567#fulltext``; ``part`` is ``abstract`` or ``fulltext`` (or ``record`` for a
    whole-document decision).
    """

    doc_id: str
    source: str
    part: str
    license_raw: str | None
    license_class: str
    allowed: bool
    reason: str

    @property
    def work_id(self) -> str:
        """The work this part belongs to (the ``doc_id`` without its ``#part`` suffix)."""
        return self.doc_id.partition("#")[0]

    def to_record(self) -> dict[str, Any]:
        return {
            "doc_id": self.doc_id,
            "work_id": self.work_id,
            "source": self.source,
            "part": self.part,
            "license_raw": self.license_raw,
            "license_class": self.license_class,
            "allowed": self.allowed,
            "reason": self.reason,
        }


def log_refusal(decision: ImportDecision) -> None:
    """Log one refused document in the gate's escaped format: ID, license and reason.

    Every refusal path uses this (license, empty record, deleted record, conflicting list rows),
    so no refusal is missing from the log. ``%r`` on ids and the raw license, ``clean_text`` on
    the rest: they can come from remote files (log forging)."""
    log.info(
        "license gate: not imported %r (%s, part %s): license %r class %s: %s",
        decision.doc_id,
        clean_text(decision.source, MAX_RAW_CHARS),
        clean_text(decision.part, MAX_RAW_CHARS),
        decision.license_raw,
        clean_text(decision.license_class, MAX_RAW_CHARS),
        clean_text(decision.reason, MAX_RAW_CHARS * 2),
    )


class LicenseGate:
    """Decides imports against an allowlist of license classes (configuration)."""

    def __init__(self, allowlist: Collection[str]) -> None:
        bad = sorted(set(allowlist) - set(ALLOWLISTABLE_CLASSES))
        if bad:
            raise ValueError(
                f"license allowlist names classes that cannot be allowed: {bad}; "
                f"the gate accepts only {sorted(ALLOWLISTABLE_CLASSES)}"
            )
        self._allowlist = frozenset(allowlist)

    @property
    def allowlist(self) -> frozenset[str]:
        return self._allowlist

    def check_config(self, cfg: LoadedConfig) -> None:
        """Raise ``ValueError`` unless this gate's allowlist is exactly the configured
        ``selection.license_allowlist``. A stage that declares that key calls this with the
        runner's config, so the gate that decides and the config that fingerprints the stage's
        outputs cannot drift apart."""
        configured = frozenset(cfg.get("selection.license_allowlist"))
        if configured != self._allowlist:
            raise ValueError(
                "the license gate does not match the configuration: gate "
                f"{sorted(self._allowlist)} vs selection.license_allowlist "
                f"{sorted(configured)}; build the gate from the same config the runner uses"
            )

    def refuse(
        self,
        *,
        doc_id: str,
        source: str,
        part: str,
        license_class: str,
        reason: str,
        license_raw: str | None = None,
    ) -> ImportDecision:
        """A refusal that is not about the allowlist (no text to import, conflicting list
        rows). Not allowed whatever the allowlist says, and logged like any refusal."""
        shown = None if license_raw is None else clean_text(license_raw, MAX_RAW_CHARS)
        decision = ImportDecision(
            doc_id, source, part, shown, license_class, False, reason
        )
        log_refusal(decision)
        return decision

    # traces: AC-10.1.4, AC-10.1.13
    def decide(
        self,
        *,
        doc_id: str,
        source: str,
        license_raw: str | None,
        part: str = "record",
        license_class: str | None = None,
    ) -> ImportDecision:
        """Decide one document. ``license_class`` is given only for classes the connector
        itself assigns (``pubmed-abstract``); otherwise the class comes from ``license_raw``.
        A document that is not allowed is logged with its ID, license and reason."""
        cls = (
            license_class
            if license_class is not None
            else normalise_license(license_raw)
        )
        shown = None if license_raw is None else clean_text(license_raw, MAX_RAW_CHARS)
        if cls in self._allowlist:
            decision = ImportDecision(
                doc_id, source, part, shown, cls, True, "license is on the allowlist"
            )
        else:
            decision = ImportDecision(
                doc_id, source, part, shown, cls, False, _reason(cls, shown)
            )
            log_refusal(decision)
        return decision


def _reason(cls: str, shown: str | None) -> str:
    if cls == CLASS_MISSING:
        return "license is missing; documents without a license are not imported"
    if cls == CLASS_UNKNOWN:
        return f"license {shown!r} is not recognised; unrecognised licenses are not imported"
    return f"license class {cls} is not on the license allowlist"


def decisions_key(source: str, run_id: str) -> str:
    """Object key of a stored decision list: ``import-decisions/<source>/<run_id>.json``."""
    return f"import-decisions/{safe_name(source, 'source')}/{safe_name(run_id, 'run id')}.json"


# traces: AC-10.1.4
def write_decisions(
    store: ObjectStore, source: str, run_id: str, decisions: Iterable[ImportDecision]
) -> str:
    """Record the decisions of one run (every document, allowed or not) and return the key."""
    rows = [d.to_record() for d in decisions]
    key = decisions_key(source, run_id)
    store.put_if_absent(key, canonical_bytes(rows))
    return key
