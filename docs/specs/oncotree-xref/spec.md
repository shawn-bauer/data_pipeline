# Spec: OncoTree cancer-type cross-reference (WU23)

**Pipeline:** pl-20261210-095821-11d664 · **Design:** `docs/specs/oncotree-xref/design.md` (approved 2026-12-10)

This unit has one work unit, WU23. Its acceptance criteria and work-unit row live in the main spec so that one traceability target covers all of Phase 0:

- Acceptance criteria: AC-0.7.1 to AC-0.7.9, and AC-11.5.1 for the OncoTree load, in `docs/specs/kras-knowledge/spec.md`.
- Work unit: the WU23 row in the same file, with its files, dependencies (WU15, WU16, WU17) and tests.
- Owner decisions: the "WU23 (after WU17) | OncoTree" decision row in the same file.

Check traceability with:

```
uv run --locked python tools/p0_trace_check.py --strict --unit WU23
```

No criteria are defined in this file.
