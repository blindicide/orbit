# ORBIT future ideas

These are unassigned ideas, not release commitments.

## Shadow data-cache profiler

Replay a bounded trace of committed ORBIT data loads and stores against several
hypothetical L1 configurations. Vary capacity, line size, associativity, and hit
and miss costs. Report hits, misses, and estimated stall cycles with a simple
blocking model (no overlap between accesses). Keep it opt-in and separate from
the software translation cache, host timings, and ISA guarantees.

Start with a working-set sweep that crosses L1 capacity and a matrix loop-order
comparison. Match trace and counter results across both execution engines.
Consider L2 and instruction-cache models only when a workload motivates them.
