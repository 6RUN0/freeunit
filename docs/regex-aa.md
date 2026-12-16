# FreeUnit route matching A/A baseline, 2026-12-16

This measures run-to-run variation, not the cost of a stricter UTF-8 policy.
Each pair uses two processes running the **same binary**. JIT off and on
are separate runs, not an interleaved comparison of JIT performance.

## Reproduce the baseline

Run from the repository root as an unprivileged user on Linux with at least
three available CPUs, readable per-thread procfs schedstat, Unix sockets,
PCRE2 with Unicode and JIT, a C toolchain, make, Python 3, Go, taskset and curl
with --retry-all-errors. Use an empty temporary directory for the two builds.

```sh
set -e
work=$(mktemp -d)
for mode in off on; do
    mkdir "$work/$mode"
    git archive 40def9ab | tar -x -C "$work/$mode"
    (
        cd "$work/$mode"
        set --
        if [ "$mode" = on ]; then set -- --regex-jit; fi
        ./configure --cc-opt=-O2 "$@"
        make -j6 unitd
    )
done
for mode in off on; do
    python3 tools/perf/regex-bench.py "$work/aa-$mode.csv" \
        --binary "$work/$mode/build/sbin/unitd" \
        --default-policy-a bytes --default-policy-b bytes
done
```

Keep the CSVs and binaries for comparison. An existing output path is
refused. Each arm requires exactly one policy argument. `--policy-a bytes`
sends the field; `--default-policy-a bytes` omits it and records the expected
effective default. Arm B uses the matching `-b` arguments. Omit `--binary`
to summarize a CSV. For A/B, add `--compare path/to/other/unitd` with matching
build options. Only compare identical expected responses. A policy that
rejects malformed input needs a separate rejection workload, not a throughput
comparison with HTTP 200.

## Compare the route policies

Build the candidate with the same options as the baseline. For each JIT
mode, set `old` and `new` to the corresponding binary paths and run in a
fresh output directory. Set `bench` to the absolute path of
`tools/perf/regex-bench.py`.

```sh
python3 "$bench" aa.csv --binary "$old" --reverse \
    --default-policy-a bytes --default-policy-b bytes
python3 "$bench" default.csv --binary "$old" --compare "$new" --reverse \
    --default-policy-a bytes --default-policy-b bytes
python3 "$bench" bytes.csv --binary "$old" --compare "$new" --reverse \
    --default-policy-a bytes --policy-b bytes
python3 "$bench" policy.csv --binary "$new" --reverse \
    --policy-a bytes --policy-b reject --cases return,ascii1,ascii32,utf1,utf32
python3 "$bench" reject.csv --binary "$new" --reverse \
    --policy-a reject --policy-b reject --cases invalid1
```

In both AB and BA, the change is relative to A. BA swaps the processes,
not the policies assigned to the logical arms. For `reject.csv`, read the
absolute values, not the A/A change. The client consumes the 400 response
body and reconnects if the server closes the connection. The CSV records
mean body bytes per response and the number of closed connections per cell.
Before starting the servers, the benchmark writes `<output>.series.json` with
the required cases, directions, rates, blocks and row order. The summary
rejects a new-format CSV if any warm-up or measured row is missing, repeated,
reordered or unexpected. This includes a missing case, rate, block or reverse
direction. A run aborted for missing the requested rate by more than 2% is
therefore unusable. Rerun with a fresh output name.

Historical CSVs without a series manifest remain readable and print an
`UNVERIFIED historical CSV` warning. They cannot establish a release gate.
Use `--require-complete` when reading a CSV for release evidence; it refuses
historical files without the manifest.

## Measurement conditions

The baseline measurement environment uses GCC 16.2.1, PCRE2 10.49 and Go
1.27.5 on Linux x86_64. The CSV records the compiler and PCRE2 versions from
the measurement host. They are not build provenance for either binary; the
binary SHA256 values identify the measured inputs.
The two servers share logical CPU 2, one active at a time. The client uses
CPUs 0 and 1. CPU affinity does not reserve cores or exclude SMT contention.
There is one listener thread and no application. The client checks every
response for HTTP 200 and an empty body. Regex misses end in HTTP 404.

Each case uses 16 persistent connections on a private Unix socket. The
control has no regex. The ASCII and UTF-8 cases match the same anchored
pattern on a path with an ASCII or Cyrillic directory. The 32-rule cases
have 31 misses first. The malformed case uses one regex and an invalid
byte in the path. See [the workloads](../tools/perf/regex-bench.py).

Each case and rate runs one discarded warm-up block and five measured
blocks in order A B B A B A A B. A cell contains either 32,000 requests
without a cap or 16,000 requests scheduled over one second. A paced cell
more than 2% off target or a client timeout after 30 seconds stops the run.
There are 576 cells per direction including warm-up. A run with `--reverse`
has 1,152 cells. The manifest-backed summary rejects an incomplete run.

RPS and latency come from uncapped cells. Latency is client-observed
request time, not server CPU or open-loop latency. Percentiles are means
of per-cell percentiles, not percentiles of pooled requests. Paced cells
measure total router thread CPU time per request and end-of-cell RSS,
not peak memory. Processes persist between cases, so RSS includes retained
allocations and process-specific differences.

## Reading the results

The summary prints case, metric, mean for A, mean percentage change
from A to B and the nominal 95% half-width in percentage points.
Each block contributes one change, 100 times (mean B / mean A - 1).
The half-width is 2.776 times the sample standard deviation of the five
changes divided by the square root of five. Blocks can be correlated;
these intervals do not account for systematic process or host noise.

## Baseline at 40def9ab

The table gives A means. The last two columns give B vs A percentage
changes with their 95% half-widths. Latency and CPU are in microseconds;
RSS is in KiB. The two JIT settings use different binaries.

| JIT | Case | RPS | p50 | p95 | p99 | CPU/req | RSS | RPS delta % | CPU delta % |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| off | return | 132551 | 80 | 216 | 482 | 11.14 | 2188 | -1.18 +/- 3.96 | +1.66 +/- 14.19 |
| off | ascii1 | 146494 | 76 | 194 | 278 | 12.55 | 2620 | -0.72 +/- 3.16 | -5.55 +/- 9.49 |
| off | ascii32 | 123518 | 126 | 194 | 245 | 20.41 | 2668 | -0.95 +/- 3.73 | -3.68 +/- 7.09 |
| off | utf1 | 149811 | 81 | 191 | 258 | 12.72 | 2672 | -1.02 +/- 1.72 | -2.06 +/- 6.28 |
| off | utf32 | 117706 | 132 | 199 | 251 | 20.33 | 2700 | -2.34 +/- 2.66 | +3.16 +/- 15.83 |
| off | invalid1 | 147184 | 78 | 194 | 267 | 13.45 | 2700 | +0.94 +/- 4.26 | +4.65 +/- 12.56 |
| on | return | 146760 | 72 | 193 | 308 | 11.82 | 2256 | -1.30 +/- 3.19 | +5.50 +/- 9.32 |
| on | ascii1 | 136128 | 69 | 191 | 441 | 11.45 | 2948 | +0.09 +/- 4.32 | -3.80 +/- 9.58 |
| on | ascii32 | 131742 | 113 | 192 | 253 | 16.23 | 3580 | +0.83 +/- 3.31 | +1.74 +/- 2.90 |
| on | utf1 | 139031 | 78 | 200 | 465 | 12.47 | 3584 | +1.70 +/- 6.51 | -3.64 +/- 14.17 |
| on | utf32 | 114516 | 135 | 208 | 288 | 21.76 | 3612 | -0.54 +/- 6.75 | -0.33 +/- 10.53 |
| on | invalid1 | 133410 | 82 | 215 | 367 | 11.13 | 3616 | +1.83 +/- 2.28 | +0.07 +/- 7.97 |

No RPS or CPU interval is narrow enough to establish a 1% regression
limit. Even the no-regex controls differ by more than 1% in mean RPS.
The p99 half-width reaches 75.57 percentage points for ascii1 with JIT.
Repeat A/A on isolated physical cores before evaluating small changes.
For A/B, repeat with the binaries swapped to check for process bias.
