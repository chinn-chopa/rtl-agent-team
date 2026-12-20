# CDC Verification Policy

## CDC Coding Conventions

Use actual declared DUT signal names, directions, widths, clock domains and specified reset behavior. Follow approved project style (including applicable project instructions and `project.rtl_style` in root `rat_config.json`; see `systemverilog`). RAT naming examples are fallback examples only, not a basis for renaming DUT signals or rejecting approved style. Preserve all verification checks.
Identify clock/reset domains by actual RTL connections and constraints, not by identifier spelling. Existing memory wrappers keep their declared clock pins, including `dpreg.wclk` and `dpreg.rclk`. Report actual style violations separately from CDC defects; an approved alternate name is not a violation.

## Escalation & Stop Conditions

- VIOLATION found → surface immediately, do NOT auto-insert synchronizers
- CONVENTION violation found → report alongside CDC violations, recommend fix before sign-off
- Clock domains cannot be determined from RTL alone → ask user for clocking architecture doc
- A missing configured CDC tool or site script leaves its check INCOMPLETE. Record any structural findings separately.

## Final Checklist

- [ ] All actual clock domains identified in RTL
- [ ] All cross-domain paths analyzed
- [ ] Actual deviations from applicable project style reported separately from CDC violations
- [ ] Coordinator saved the checker inventory and measured results in the report for this scope
- [ ] Constraint writer saved the matching scoped SDC and cited the requirement for each bound
- [ ] Timing report shows each required bound is effective, or that check is explicitly open
- [ ] Report links the actual engine output and any replay generated for this run
- [ ] RTL not modified
- [ ] Violation count reported to user

## Synchronizer Type Selection Guide

| Crossing Type | Recommended Synchronizer |
|---------------|-------------------------|
| Single-bit control | 2-FF synchronizer (3-FF for high-freq) |
| Multi-bit counter | Gray code FIFO |
| Multi-bit data bus | Handshake (REQ/ACK) or MUX synchronizer |
| Single-cycle pulse | Pulse synchronizer (toggle-based) |
| Bulk data (cross-domain R+W) | Dual-clock SRAM with an ownership protocol (e.g. async FIFO pointers) |
| Reset signal | Async assert, sync deassert reset synchronizer |

### Dual-Port SRAM as CDC Boundary

Trace each dual-clock memory's connected write and read clocks. The starter `dpreg`
uses `wclk` and `rclk`. For an existing `sram_dp` or custom wrapper, use the clock
and signal names in its declaration. Independent clock domains form a CDC boundary.

- Check write data, address and enable in the write domain, and read address and enable in the read domain.
- Verify the ownership protocol prevents conflicting accesses under the memory's specified collision behavior.
- Derive timing treatment from the macro timing model and all crossings between the domains. Gray pointer paths with physical bounds need endpoint-specific constraints and remain timed.
- If used as async FIFO backend: verify gray-coded pointers cross correctly (separate 2-FF sync on pointers)

For signoff, report the checks actually completed by the configured commercial CDC engine and the target STA tool.

See `{plugin_root}/skills/rtl-p5s-cdc-verify/references/cdc-patterns.md` for SDC constraint templates, violation checklist,
and detailed synchronizer implementation guidance.
