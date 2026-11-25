# x86-64 breadth campaign

This campaign evaluates the unchanged ORBIT 1.0 interpreter. It uses locally
generated, trusted, freestanding Linux x86-64 ELFs. No executable is downloaded.
Run serially on a Linux x86-64 host with GCC, binutils, and Python 3.11+:

```sh
python3 -B tools/x86_breadth.py --output results/campaign-NEW --runs 5
python3 -B tools/x86_probe.py results/campaign-NEW --runs 5
python3 -B tools/verify_x86_breadth.py results/campaign-NEW \
  --baseline results/campaign-20261125T060521421885Z
```

An existing output directory is not overwritten. Matplotlib is used only by the
verification command to render a figure. The native numerical workload requires
AVX2/FMA; coverage probes use per-instruction feature guards. This suite does not
test privileged code or execute untrusted inputs.

## What each measurement means

- **Translated scalar timing:** Five large kernels, same ELF in all modes and on
  native x86. State mixing stresses dependencies and shifts. The three-stream
  kernel touches 576 KiB of arrays through indexed memory. Histogram updates
  stress unpredictable branches and memory-destination arithmetic. Indirect calls
  exercise a dispatch table and stack traffic. Matrix multiplication stresses word
  extension and integer multiply. A Python oracle checks exact output, not just
  whether ORBIT agrees with the host. The three ORBIT modes use raised step limits
  without changing the released package. Process timing includes startup and
  teardown; pipeline phases exclude these. Short native measurements also report
  adaptive batches of fresh processes, not a hardware cycles-per-instruction test.
- **Instruction-form coverage:** Each row has a selected input and observation.
  Cases requiring a vector or floating-point setup may fail on those prerequisites
  first; these are marked separately from direct subject rejections. A separate
  decode-only check identifies whether the named instruction's bytes are accepted.
  For timing,
  randomness, or machine-dependent values, the harness discards or normalizes the
  output where indicated by the source. No random, timing, or cache semantics are
  validated by a sentinel. Linux service failures are separate from ISA failures.
  There is no statistical sampling of the ISA, so the match fraction does not
  estimate the proportion of all x86 instructions or applications supported.
- **Native-only numerical timing:** Build the same FMA-style streaming kernel with
  scalar SSE2 arithmetic and with AVX2/FMA vectorization. Both builds must produce
  the same exact checksum. The first ORBIT error is saved; there is no ORBIT timing
  for either build. The measurements represent one single-threaded computation
  on one host, not the throughput of all modern extensions or the entire CPU.
