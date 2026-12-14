# RTL Refactoring Policy

## Refactoring Decision Criteria

- Module >500 lines: consider splitting
- 3+ modules share similar code: extract common module
- Naming inconsistency against approved project rules flagged by rtl-critic: consider a scoped rename only with an approved plan
- Missing parameterization: add parameters for magic numbers
- Refactoring is selective — not all modules need it

## Naming Convention Audit Rules

Refactoring plans MUST include a naming convention audit against the approved project style.
Use the approved project RTL naming and coding style (read applicable project instructions and `project.rtl_style` in root `rat_config.json` when set; see the `systemverilog` skill). RAT defaults apply only where the project has no approved convention. Preserve approved interfaces and behavior; do not rename existing RTL solely to match RAT. Resolve material conflicts before modifying interfaces. Configured lint, functional and semantic verification remain required.
Existing approved interface names are not refactoring targets without an explicit contract change. Cosmetic findings alone are advisory unless the project makes them a gate.

Example refactoring patterns for a project that has explicitly adopted the RAT fallback style (not automatic rename instructions):
- `data_i` -> `i_data`, `valid_o` -> `o_valid` (suffix to prefix)
- `clk_i` -> `clk` or `sys_clk` (suffix clock to conformant name)
- `rst_ni` -> `rst_n` or `sys_rst_n` (suffix reset to conformant name)
- `fifo_inst` -> `u_fifo` (missing instance prefix)
- `reg [7:0] data` -> `logic [7:0] data` (reg to logic)

When renaming ports, prefer **sv-renamer** (https://github.com/babyworm/sv-renamer) when installed:
```bash
# Dry-run preview
sv_renamer.py --dir rtl/ --recursive --prefix i_ --dry-run --report json
# Apply + verify equivalence
sv_renamer.py --dir rtl/ --recursive --prefix i_
sv_semantic_diff.py --before original/ --after rtl/  # formal equivalence check
```
If sv-renamer is not installed, use Grep to find ALL instantiation sites across the codebase
and update them in the same task.

## Equivalence Proof Policy

- Cosmetic/style-only cleanup: lint + smoke simulation sufficient
- Any change touching combinational/sequential logic, reset, clock enable, or constraints intent:
  invoke equivalence-checker (RTL-vs-RTL) before completion
- Formal equivalence via SymbiYosys (requires sv2v conversion first):
  ```bash
  sv2v rtl/{module}/*.sv -o rtl/{module}/{module}_v2v.v
  cd formal/ && sby -f {module}.sby   # .sby must reference _v2v.v, not .sv
  ```

## Escalation & Stop Conditions

- Equivalence check fails → revert to original, report diff to user
- Refactoring plan conflicts with uarch spec → pause, flag to user
- For large module splits, update all instantiation sites in the same task to maintain consistency

## Final Checklist

- [ ] All changed files pass lint (configured lint wrapper)
- [ ] Equivalence verified (formal or smoke sim)
- [ ] No instantiation sites broken
- [ ] Refactoring plan followed exactly
- [ ] Port, clock, reset, instance, generate and identifier naming follow the approved project style (RAT defaults only if absent); existing approved interface names are preserved.
- [ ] Signal declarations legal and consistent with approved project style.
