"""Compare two local FreeUnit builds on Linux, using the same build for A/A."""

import argparse
import csv
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from statistics import mean, stdev
from urllib.parse import quote

ORDER = "ABBABAAB"
BLOCKS = 5
SERIES_VERSION = 1
SERIES_FIELDS = ("direction", "case", "rate", "count", "block", "slot", "arm")
T95 = {2: 12.706, 3: 4.303, 4: 3.182, 5: 2.776}
CASES = {
    "return": ("/catalog/item42", 0),
    "ascii1": ("/catalog/item42", 1),
    "ascii32": ("/catalog/item42", 32),
    "utf1": (quote("/каталог/item42"), 1),
    "utf32": (quote("/каталог/item42"), 32),
    "invalid1": ("/catalog/item42%FF", 1),
}


def build_config(listener, rules, policy):
    """Build one benchmark configuration with an optional route policy."""
    routes = [
        {"match": {"uri": f"~^/[^/]+/entry{i}$"}, "action": {"return": 404}}
        for i in range(rules - 1)
    ]
    success = {"action": {"return": 200}}
    if rules:
        success["match"] = {"uri": "~^/[^/]+/item[0-9]+.*$"}
    settings = {"listen_threads": 1}
    if policy is not None:
        settings["http"] = {"route_regex_invalid_utf8": policy}
    return {
        "settings": settings,
        "listeners": {"unix:" + listener: {"pass": "routes"}},
        "routes": routes + [success, {"action": {"return": 404}}],
    }


def expected_status(case, policy):
    """Return the status required from a case under one route policy."""
    return 400 if case == "invalid1" and policy == "reject" else 200


def response_options(status):
    """Set strict success checks while accepting implementation-defined 400 bodies."""
    options = ["-status", str(status)]
    if status == 400:
        options += ["-body-bytes", "-1", "-connection", "any"]
    return options


def directions(reverse):
    """Map logical arms to physical processes for each requested direction."""
    result = (("AB", {"A": "A", "B": "B"}),)
    if reverse:
        result += (("BA", {"A": "B", "B": "A"}),)
    return result


def resolve_policies(args):
    """Return configured and effective policies after checking each arm."""
    configured = {}
    effective = {}
    for arm in "AB":
        suffix = arm.lower()
        policy = getattr(args, f"policy_{suffix}")
        default = getattr(args, f"default_policy_{suffix}")
        if (policy is None) == (default is None):
            raise ValueError(f"arm {arm}: select exactly one policy source")
        configured[arm] = policy
        effective[arm] = policy if policy is not None else default
    return configured, effective


def row_metadata(hashes, configured, effective, cpus, pcre2, compiler):
    """Return environment fields repeated in every raw result row."""
    return {
        "binary_a_sha256": hashes["A"],
        "binary_b_sha256": hashes["B"],
        "configured_policy_a": configured["A"] or "absent",
        "configured_policy_b": configured["B"] or "absent",
        "effective_policy_a": effective["A"],
        "effective_policy_b": effective["B"],
        "load_cpus": f"{cpus[0]},{cpus[1]}",
        "server_cpu": cpus[2],
        "measurement_pcre2_version": pcre2,
        "measurement_compiler_version": compiler,
    }


@contextmanager
def server(binary, directory, cpu):
    """Keep control and load sockets private to this benchmark."""
    directory.mkdir()
    command = [
        "taskset",
        "-c",
        str(cpu),
        str(binary),
        "--no-daemon",
        "--control",
        f"unix:{directory}/control",
        "--pid",
        str(directory / "unit.pid"),
        "--log",
        str(directory / "unit.log"),
        "--statedir",
        str(directory),
        "--tmpdir",
        str(directory),
        "--modulesdir",
        str(directory),
    ]
    process = subprocess.Popen(command, cwd=directory)
    try:
        yield process.pid, directory
    finally:
        if process.poll() is None:
            process.terminate()
        if process.wait(timeout=10):
            raise RuntimeError((directory / "unit.log").read_text()[-1000:])


def configure(instance, rules, policy):
    """Require the intended regex to match, not a successful fallback."""
    pid, directory = instance
    listener = str(directory / "http")
    config = build_config(listener, rules, policy)
    response = subprocess.check_output(
        [
            "curl",
            "-fsS",
            "--retry",
            "3",
            "--retry-all-errors",
            "--max-time",
            "5",
            "--unix-socket",
            str(directory / "control"),
            "-X",
            "PUT",
            "--data-binary",
            json.dumps(config),
            "http://localhost/config",
        ]
    )
    if "success" not in json.loads(response):
        raise RuntimeError(response)
    if "not JIT compiled" in (directory / "unit.log").read_text():
        raise RuntimeError("PCRE2 JIT fallback")
    children = Path(f"/proc/{pid}/task/{pid}/children").read_text().split()
    for child in children:
        proc = Path("/proc") / child
        if b"unit: router" in (proc / "cmdline").read_bytes():
            return listener, proc
    raise RuntimeError("router not found")


def cpu_ns(proc):
    """Count execution time across the owned router's threads."""
    return sum(int(p.read_text().split()[0]) for p in proc.glob("task/*/schedstat"))


def measure(load, endpoint, path, count, rate, status):
    """Reject incomplete cells and report end-of-cell RSS in KiB."""
    listener, proc = endpoint
    before = cpu_ns(proc)
    result = json.loads(
        subprocess.check_output(
            [
                *load,
                "-socket",
                listener,
                "-path",
                path,
                "-count",
                str(count),
                "-rate",
                str(rate),
                *response_options(status),
            ],
            timeout=30,
        )
    )
    elapsed = cpu_ns(proc) - before
    if elapsed <= 0 or (rate and abs(result["rps"] / rate - 1) > 0.02):
        raise RuntimeError(f"unusable CPU accounting or missed rate: {result}")
    result["cpu_us"] = elapsed / count / 1000
    result["rss_kib"] = int((proc / "status").read_text().split("VmRSS:")[1].split()[0])
    return result


def environment_version(command):
    """Read the first version line without making metadata optional."""
    return subprocess.check_output(command, text=True).splitlines()[0]


def parse_cases(value):
    """Parse an ordered case list and reject unknown workload names."""
    cases = value.split(",")
    unknown = [case for case in cases if case not in CASES]
    if unknown:
        raise argparse.ArgumentTypeError(f"unknown cases: {','.join(unknown)}")
    return cases


def run_direction(
    args,
    root,
    client,
    cpus,
    binaries,
    configured,
    effective,
    hashes,
    direction,
    mapping,
):
    """Run one physical process ordering and append its cells."""
    load = ["taskset", "-c", f"{cpus[0]},{cpus[1]}", client]
    physical = {name: binaries[logical] for logical, name in mapping.items()}
    metadata = row_metadata(
        hashes,
        configured,
        effective,
        cpus,
        environment_version(["pcre2-config", "--version"]),
        environment_version(["cc", "--version"]),
    )
    writer = None
    mode = "x" if direction == "AB" else "a"
    with (
        args.output.open(mode, newline="") as stream,
        server(physical["A"], root / f"{direction}-A", cpus[2]) as left,
        server(physical["B"], root / f"{direction}-B", cpus[2]) as right,
    ):
        physical_endpoints = {"A": left, "B": right}
        for name in args.cases:
            path, rules = CASES[name]
            endpoints = {
                arm: configure(physical_endpoints[mapping[arm]], rules, configured[arm])
                for arm in "AB"
            }
            for rate in (0, args.rate):
                count = args.count if not rate else args.rate_count
                for block in range(args.blocks + 1):
                    for slot, arm in enumerate(args.order):
                        status = expected_status(name, effective[arm])
                        result = measure(
                            load, endpoints[arm], path, count, rate, status
                        )
                        row = dict(
                            **metadata,
                            direction=direction,
                            case=name,
                            rate=rate,
                            count=count,
                            block=block,
                            slot=slot,
                            arm=arm,
                            expected_status=status,
                            **result,
                        )
                        if writer is None:
                            writer = csv.DictWriter(stream, fieldnames=list(row))
                            if stream.tell() == 0:
                                writer.writeheader()
                        writer.writerow(row)
                    stream.flush()
            print(name, direction, flush=True)


def check_responses(cases, policy_a, policy_b):
    """Keep the cost of an HTTP 400 response out of matching comparisons."""
    for name in cases:
        if expected_status(name, policy_a) != expected_status(name, policy_b):
            raise ValueError(f"{name}: compare only equal HTTP statuses")


def series_path(output):
    """Return the sidecar path that defines one complete benchmark series."""
    return output.with_suffix(output.suffix + ".series.json")


def build_series_manifest(cases, reverse, blocks, rate, count, rate_count):
    """Describe every row a complete new-format run must produce."""
    return {
        "version": SERIES_VERSION,
        "cases": list(cases),
        "directions": [name for name, _ in directions(reverse)],
        "rates": [0, rate],
        "counts": {"0": count, str(rate): rate_count},
        "blocks": blocks,
        "warmup_blocks": 1,
        "order": ORDER,
    }


def write_series_manifest(output, manifest):
    """Write the expected series before starting any measurement."""
    validate_manifest(manifest)
    if output.exists():
        raise FileExistsError(output)
    path = series_path(output)
    with path.open("x") as stream:
        json.dump(manifest, stream, indent=2)
        stream.write("\n")


def expected_series_rows(manifest):
    """Yield the exact identifying fields of a complete result series."""
    rates = manifest["rates"]
    counts = manifest["counts"]
    for direction in manifest["directions"]:
        for case in manifest["cases"]:
            for rate in rates:
                for block in range(manifest["blocks"] + manifest["warmup_blocks"]):
                    for slot, arm in enumerate(manifest["order"]):
                        yield (
                            direction,
                            case,
                            str(rate),
                            str(counts[str(rate)]),
                            str(block),
                            str(slot),
                            arm,
                        )


def validate_manifest(manifest):
    """Reject a sidecar that weakens the benchmark's fixed series contract."""
    if manifest.get("version") != SERIES_VERSION:
        raise ValueError("unsupported series manifest version")
    if manifest.get("order") != ORDER:
        raise ValueError(f"manifest order must be {ORDER}")
    if manifest.get("directions") not in (["AB"], ["AB", "BA"]):
        raise ValueError("manifest directions must be AB or AB and BA")
    cases = manifest.get("cases", [])
    if not cases or len(set(cases)) != len(cases) or set(cases) - CASES.keys():
        raise ValueError("manifest requires distinct, known cases")
    rates = manifest.get("rates", [])
    if len(rates) != 2 or rates[0] != 0 or rates[1] <= 0:
        raise ValueError("manifest requires saturation and a positive paced rate")
    if manifest.get("warmup_blocks") != 1:
        raise ValueError("manifest must contain one warm-up block")
    if manifest.get("blocks") not in T95:
        raise ValueError("manifest has an unsupported measured block count")


def validate_series(rows, manifest):
    """Reject any missing, repeated, reordered or unexpected result row."""
    validate_manifest(manifest)
    actual = [tuple(row.get(field, "") for field in SERIES_FIELDS) for row in rows]
    expected = list(expected_series_rows(manifest))
    if actual != expected:
        raise ValueError(
            f"incomplete series: expected {len(expected)} ordered rows, "
            f"got {len(actual)}"
        )


def run(args):
    """Write paired raw cells; block zero is warm-up only."""
    configured, effective = resolve_policies(args)
    check_responses(args.cases, effective["A"], effective["B"])
    cpus = sorted(os.sched_getaffinity(0))
    if len(cpus) < 3:
        raise RuntimeError("need three available CPUs")
    binaries = {
        "A": args.binary.resolve(strict=True),
        "B": args.compare.resolve(strict=True)
        if args.compare
        else args.binary.resolve(strict=True),
    }
    hashes = {
        arm: hashlib.sha256(binary.read_bytes()).hexdigest()
        for arm, binary in binaries.items()
    }
    manifest = build_series_manifest(
        args.cases,
        args.reverse,
        args.blocks,
        args.rate,
        args.count,
        args.rate_count,
    )
    write_series_manifest(args.output, manifest)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        client = root / "load"
        subprocess.run(
            ["go", "build", "-o", client, Path(__file__).with_name("regex-load.go")],
            check=True,
        )
        print("CPUs (load, load, server):", cpus[:3], flush=True)
        for arm in "AB":
            print(arm, hashes[arm], flush=True)
        for direction, mapping in directions(args.reverse):
            run_direction(
                args,
                root,
                client,
                cpus,
                binaries,
                configured,
                effective,
                hashes,
                direction,
                mapping,
            )


def summarize(output, require_complete=False):
    """Report mean paired changes and 95% half-widths in percentage points."""
    with output.open() as stream:
        reader = csv.DictReader(stream)
        rows = list(reader)
        fieldnames = reader.fieldnames or []
    manifest_path = series_path(output)
    if manifest_path.exists():
        validate_series(rows, json.loads(manifest_path.read_text()))
    elif "configured_policy_a" in fieldnames:
        raise ValueError("new-format CSV requires its series manifest")
    elif require_complete:
        raise ValueError("release evidence requires a series manifest")
    else:
        print(
            "UNVERIFIED historical CSV: completeness was not checked",
            file=sys.stderr,
        )
    names = dict.fromkeys(r["case"] for r in rows)
    directions_found = dict.fromkeys(r.get("direction") or "AB" for r in rows)
    for direction in directions_found:
        for name in names:
            for paced in (False, True):
                cells = [
                    r
                    for r in rows
                    if r["case"] == name
                    and (r.get("direction") or "AB") == direction
                    and bool(int(r["rate"])) == paced
                ]
                if not cells:
                    continue
                metrics = (
                    ("cpu_us", "rss_kib")
                    if paced
                    else ("rps", "p50_us", "p95_us", "p99_us")
                )
                for metric in metrics:
                    deltas, values = [], []
                    blocks = sorted({int(r["block"]) for r in cells if int(r["block"])})
                    for block in blocks:
                        group = [r for r in cells if int(r["block"]) == block]
                        order = "".join(r["arm"] for r in group)
                        if len(order) < 2 or set(order) != {"A", "B"}:
                            raise ValueError(f"incomplete block: {name} {block}")
                        a, b = [
                            mean(float(r[metric]) for r in group if r["arm"] == arm)
                            for arm in "AB"
                        ]
                        values.append(a)
                        deltas.append(100 * (b / a - 1))
                    half = T95[len(blocks)] * stdev(deltas) / len(blocks) ** 0.5
                    print(
                        f"{direction} {name} {metric} {mean(values):.2f} "
                        f"{mean(deltas):+.2f} +/- {half:.2f}"
                    )


def build_parser():
    """Build the command-line parser used by the benchmark and its tests."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--binary", type=Path, help="unitd A; omit to summarize existing CSV"
    )
    parser.add_argument("--compare", type=Path, help="unitd B; defaults to A")
    parser.add_argument("--policy-a", choices=("bytes", "reject"))
    parser.add_argument("--policy-b", choices=("bytes", "reject"))
    parser.add_argument("--default-policy-a", choices=("bytes", "reject"))
    parser.add_argument("--default-policy-b", choices=("bytes", "reject"))
    parser.add_argument(
        "--reverse", action="store_true", help="repeat with processes swapped"
    )
    parser.add_argument("--blocks", type=int, choices=range(2, 6), default=BLOCKS)
    parser.add_argument("--order", choices=(ORDER,), default=ORDER)
    parser.add_argument("--cases", type=parse_cases, default=list(CASES))
    parser.add_argument("--rate", type=int, default=16000)
    parser.add_argument("--rate-count", type=int, default=16000)
    parser.add_argument("--count", type=int, default=32000)
    parser.add_argument(
        "--require-complete",
        action="store_true",
        help="refuse historical CSVs without a complete-series manifest",
    )
    return parser


if __name__ == "__main__":
    options = build_parser().parse_args()
    if options.binary:
        run(options)
    summarize(options.output, options.require_complete or options.binary is not None)
