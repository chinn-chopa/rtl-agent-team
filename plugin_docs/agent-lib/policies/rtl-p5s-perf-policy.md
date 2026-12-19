# Performance Verification Policy

## Performance Monitor Naming Conventions

Use actual declared DUT signal names, directions, widths, clock domains and specified reset behavior. Follow approved project style (including applicable project instructions and `project.rtl_style` in root `rat_config.json`; see `systemverilog`). RAT naming examples are fallback examples only, not a basis for renaming DUT signals or rejecting approved style. Preserve all verification checks.
Performance counter names and legal signal declarations follow approved project style; RAT defaults include `u_perf_counter` and `logic`.

## Escalation & Stop Conditions

- Performance deficit >20% vs BFM → escalate to rtl-architect for pipeline analysis
- BFM baseline file missing → run bfm-develop first, halt rtl-p5s-perf-verify
- Performance monitor uses wrong signal names → perf-verifier must fix before re-run

## Final Checklist

- [ ] Performance monitors use actual DUT signal names and domain clocks
- [ ] Deterministic performance vectors used
- [ ] sim/{module}/*_perf.json written for all modules
- [ ] RTL vs BFM comparison done per metric
- [ ] All deviations >10% flagged with root cause analysis

## Stress Vector Patterns and Cycle-Accurate Measurement

Performance vectors should stress maximum throughput (back-to-back `i_valid` high, no gaps).
Also run a stall-stress vector (frequent `o_ready` deassertion) to expose stall handling bugs.
Use `$time` with the actual domain clock edges for cycle-accurate measurement in SV testbenches.
