---
name: rtl-lint-check
description: "Run the configured RTL linter and report findings. Use for 'run lint', pre-commit checks, or phase verification. No automatic fixes."
user-invocable: true
---

Lint the requested RTL scope with `preferences.lint` from rat_config.json, unless
the user selects a tool. Use one suitable configured linter; an extra engine is
useful only for a concrete unresolved diagnostic or an explicit multi-tool request.
Do not install or require three engines to repeat a successful check.

Use the deployed wrapper, or its bundled source when the project has no copy:

```bash
lint/scripts/run_lint.sh --tool auto --top {top} -f {filelist} --outdir lint/{scope}
```

The wrapper consumes configured executable/environment/backend settings and handles
filelist includes/defines. SpyGlass requires a recognized goal result, not only a
zero exit. Tool absence, an unknown goal format, or a timeout is not PASS.

Report tool, checked scope, exit/verdict, log path, and findings with file/line/rule/
severity. Group shared root causes without hiding individual affected locations.
Distinguish a style/syntax scan from semantic elaboration. Use lint-checker when
cross-file diagnosis is needed. This action reports findings; fixing belongs to the
implementation or bugfix action and requires affected functional verification.

For a relevant Verilator diagnostic or waiver syntax, read
`references/verilator-warnings.md`. Preserve project naming rules and existing
explicit waivers; do not silence a failure merely to obtain PASS.

The standalone `scripts/check_conventions.sh <file_or_directory>` is an optional
heuristic scan, not the configured lint or a phase gate. It discovers root
`rat_config.json` from the target (or validates `RAT_PROJECT_ROOT`). With
`project.rtl_style` set to the project-owned style document, it reports RAT-only
style rules as not checked and retains the declaration-order scan. Exit 0 then
means only that scan passed, not project-style compliance. Without the setting
it runs the original RAT checks; do not use that fallback against an approved
alternative style. Invalid/conflicting explicit configuration (including duplicate keys or nonstandard JSON constants) exits 2.
The checker validates a single canonical file manifest before scanning. A directory target alias is resolved; in-scope file aliases are counted once. Foreign/nested-project source links, linked descendant directories, nonregular sources, unreadable entries and empty directory scans are errors (exit 2), never a PASS. Use the
project rules and configured lint for actual project findings. Preserve
approved interfaces and do not infer syntax, semantic or functional PASS from
this heuristic.
