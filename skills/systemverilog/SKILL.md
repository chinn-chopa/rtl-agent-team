---
name: systemverilog
description: "Project conventions for agents writing SystemVerilog RTL and verification code."
user-invocable: false
---

## Project conventions

Resolve the target project root using the existing project-root convention. Read its
approved interface/μArch contracts and applicable project instructions (AGENTS.md,
CLAUDE.md, scoped rules and referenced coding standards). In root `rat_config.json`,
optional `project.rtl_style` names an existing, readable UTF-8 project-relative style
document (for example `docs/rtl-style.md`). Read that document when set. It is the
explicit project selection for the standalone RAT checker; it does not replace
project lint configuration or host instruction scoping. Do not guess rules from
filenames or assume a generated RAT rule is an independent project standard.

Approved interfaces (names, direction, width, semantics) are binding. Apply the
project-owned style to new and modified code; resolve conflicts in approved
rules with the owner before changing the affected interface or claiming style
compliance. A missing setting is not permission to override an existing project
standard: when using the standalone checker, register that standard first or
report the RAT-only scan as not applicable. For example, add
`"rtl_style": "docs/rtl-style.md"` inside the existing `project` object.
Missing, invalid or conflicting selected documents must not be reported as a
project-style PASS. An explicit selection must be a nonempty readable UTF-8
file contained in the project; duplicate config keys, invalid paths and
conflicting roots are configuration errors. When no project rules exist, use the
RAT defaults below. Do not rename existing interfaces to satisfy RAT defaults.
Never change reset polarity, timing, protocol or behavior for style. Keep
configured lint, compilation, simulation and all semantic/functional gates.

Use IEEE 1800-2009 for synthesizable RTL and IEEE 1800-2012 for verification
unless the project specifies a different supported language mode.

### RAT defaults (only where no approved project convention applies)

The RAT default follows lowRISC style with these naming conventions:

- Prefix ports with `i_`, `o_` or `io_`. Clocks and active-low asynchronous resets use
  `clk` and `rst_n` or `{domain}_clk` and `{domain}_rst_n`.
- Use `snake_case` for modules and signals, `ALL_CAPS` for parameters, macros and enum
  values, and `L_` plus `ALL_CAPS` for local parameters. Use `_e` for enum types and
  `_t` for other typedefs.
- Prefix RTL instances with `u_` and generate blocks with `gen_`. UVM class handles use `m_`.
- Put one module in its matching `.sv` file. Use `*_pkg.sv` for shared types,
  `*_if.sv` for interfaces, `tb_*.sv` for testbenches and `sva_*.sv` for assertion binds.

Use the [module scaffold](templates/module-template.sv) for ANSI ports, declaration order,
`logic`, `always_ff`, `always_comb` and case defaults. Declare types and signals before
their first reference. See the [coding guide](references/coding-style-guide.md) for
detailed RTL conventions and [examples](examples/good-vs-bad.sv) for lint findings.

## Implementing the microarchitecture

Meet the specified throughput, interface latency and operator schedule. Where the schedule
leaves operator count open, share operators across non-overlapping uses while sustaining
the required rate. Prefer registered outputs when the interface budget allows that stage.
Pass dependencies into functions and tasks as arguments. Identify any unavoidable external
reads in the function or task header.

For storage, implement the P3 memory class, dimensions, concurrent accesses, clock domains,
read latency and read-during-write behavior. If an unspecified choice changes the interface or
the design's ability to meet its target, resolve that choice against the project spec and
available memory resources before changing the RTL.

For a specified SRAM, read the project filelist and wrapper declaration before writing
the instance. Reuse the matching module under its declared name and connect its actual
parameters, clock, enable, address and data ports. Use the project instance naming convention (`u_mem_{purpose}` is the RAT default).
A fresh `rat-init-project` installs these behavioral models in `rtl/common/`.

| Access pattern | Starter module | Ports |
| --- | --- | --- |
| One shared R/W port | [spreg](templates/spreg.sv) | `clk`, `i_ce`, `i_we`, `i_addr`, `i_wdata`, `o_rdata` |
| Separate read and write ports, one clock | [tpreg](templates/tpreg.sv) | `clk`, `i_wen`, `i_waddr`, `i_wdata`, `i_ren`, `i_raddr`, `o_rdata` |
| Separate read and write clocks | [dpreg](templates/dpreg.sv) | `wclk`, `rclk`, `i_wen`, `i_waddr`, `i_wdata`, `i_ren`, `i_raddr`, `o_rdata` |

All three take `DEPTH` and `WIDTH` and return data on the active read edge (one-cycle
read). Existing projects may use `sram_sp`, `sram_tp`, `sram_dp` or a custom module
for these roles. Preserve its declared interface. Add the appropriate scaffold and
its filelist entry only when the design needs a wrapper the project does not supply.

In the DC/Genus flow, the scaffolds' behavioral arrays are simulation-only. For macro area
and timing, populate the macro branch, enable its guards with `run_syn.sh --mem-process`
(TP/DP also guard on `ASIC_SYNTHESIS`), and link its characterized library with `--mem-lib`.
The runner recognizes the three starter names and `sram_sp`, `sram_tp`, `sram_dp`
by default. For a custom name, pass `--mem-module <name>`. Verify the
linked cell in the report and identify any blackboxed memory.

## Simulator compatibility

Compile with the simulator and language mode required by the project. For an Icarus
target use `-g2012`. If the installed version rejects an interface port, modport or
unpacked aggregate, use a supported representation that preserves the interface contract.
Limit portability work to the affected target and files.

For a VCS testbench reporting ICPD, check whether an `initial` block or task also writes a
variable assigned in `always_ff`. Give the variable a single writer, or use ordinary
procedural blocks when the testbench needs multiple writers.
