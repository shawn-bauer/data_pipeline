"""Covers the KRAS2 alias species: the synthetic term list has the gene alias KRAS2 with
human species 9606. It is the precondition of the N31 species test in ``test_round5.py``
(a gene form with a letter-digit boundary and a species). (This file started as a scratch probe;
it is kept as a real test because files cannot be deleted from the pipeline. Delete it if you
prefer: ``test_round5.py`` does not import it.)"""

from __future__ import annotations

import pytest

from tests.support import selection_files as sf


# traces: AC-10.1.6
def test_the_term_list_has_a_gene_alias_with_a_letter_digit_boundary(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    world = sf.build_world(tmp_path_factory.mktemp("raw"))
    rows = {(r.term, r.species) for r in world.term_list.rows if r.kind == "gene_alias"}
    assert ("KRAS2", 9606) in rows
