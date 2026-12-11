"""Corpus selection and manifests (WU18; AC-10.1.1 to AC-10.1.15).

``paths`` runs discovery Paths 1 to 3, ``manifest`` builds the versioned manifest (header,
duplicate merging, licence reconciliation), ``control_sample`` draws the seeded control sample,
``report`` summarises per-path counts and overlap, and ``precision_sample`` supports the
owner's Path-2 precision check. Everything is a pure function of its inputs.
"""
