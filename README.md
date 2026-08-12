# Netlist-to-GDSII Physical Design Optimizer

Take a synthesized gate-level netlist, push it through a complete physical-design
flow to a manufacturable layout, run the same design under many different
configurations, and automatically decide which one was best — using real measured
timing, congestion, wirelength, runtime and PPA data.

```
Gate-level netlist
   └─▶ Floorplanning ─▶ Power grid ─▶ Placement ─▶ Timing optimization
        ─▶ Clock Tree Synthesis ─▶ Routing ─▶ Parasitic extraction
        ─▶ Static timing analysis ─▶ GDSII
                    │
                    ▼
   Experiment sweep ─▶ Metric extraction ─▶ C++ ranking ─▶ Best configuration
```

```bash
pip install -r requirements.txt
docker pull openroad/orfs:latest      # ~4.6 GB
streamlit run ui/app.py
```

Set a core utilization, placement density and target clock period, press
**Run Flow**, and watch the design move through each stage (~60–150 s).

---

## Who did what

| Component | Who built it |
| --- | --- |
| Synthesis, floorplanning, placement, CTS, routing, extraction, STA | **OpenROAD / OpenSTA / Yosys** — I did **not** write any placement, routing or timing algorithm |
| Experiment orchestration, config + SDC generation, isolation, resume | This project (`python/pdflow`) |
| Report parsing and metric extraction | This project (`python/pdflow/parsers.py`) |
| C++ ranking engine — validate, normalise, weight, select | This project (`cpp/`) |
| C++ netlist graph, fanout / HPWL / density analysis | This project (`cpp/`) |
| Streamlit UI, live stage progress, dashboard | This project (`ui/`, `python/pdflow`) |
| Tests (161 Python + 4 C++ suites) | This project |

Every number in this repo was produced by running it on one machine. Nothing is
illustrative. Where a result is unimpressive or a parameter turned out not to
matter, it is reported as such.

## What problem does this solve?

Turning a circuit into a chip layout involves dozens of tunable parameters.
Change one — how tightly cells are packed, how fast the clock must run — and
everything moves: the chip gets smaller but harder to wire, which can make it
slower and burn more power.

There is no formula for the best settings. In practice you **run the flow many
times and compare**. Doing that by hand is slow and error-prone. This automates
the loop: run isolated configurations, measure by parsing the reports the tools
actually generated, and compare with an explicit scoring model that says *why*
one configuration won.

New to EDA? **[`docs/CONCEPTS.md`](docs/CONCEPTS.md)** explains netlists,
floorplanning, placement, CTS, routing, STA, WNS/TNS, congestion and PPA in plain
language, with real numbers from this project.

## Setup

Needs **Docker** (Linux containers) and **Python 3.10+**. No local C++ toolchain —
the build runs in the container.

```bash
pip install -r requirements.txt
docker pull openroad/orfs:latest
docker run --rm openroad/orfs:latest openroad -version   # verify
```

On a Linux host with OpenROAD already installed, set `execution.mode: native` and
`execution.native.orfs_root` in `configs/flow.yaml`.

## Usage

```bash
# One design, netlist to GDSII (~1 min)
python scripts/run_experiments.py --only stock_defaults

# The whole sweep; skips anything already done
python scripts/run_experiments.py
python scripts/run_experiments.py --rerun-failed
python scripts/run_experiments.py --dry-run     # show the plan + generated config

# Parse every completed run into metrics.json / metrics.csv
python scripts/collect_metrics.py

# Build + test the C++ engines (in Docker)
python scripts/build_cpp.py

# Static dashboard instead of the UI
python scripts/make_dashboard.py --open
```

The C++ binaries are Linux ELF, so on Windows/macOS run them in the container:

```bash
docker run --rm -v "${PWD}:/src" -w /src openroad/orfs:latest \
  ./cpp/build/pd_analyzer --metrics results/analysis/metrics.json --explain
```

Outputs land in `results/orfs/{results,reports,logs}/nangate45/gcd/<experiment>/`
— including `6_final.gds` (the layout), `6_final.def`, `6_final.spef`, and
OpenROAD's own rendered images (`final_routing.webp`, `final_congestion.webp`).

## Defining experiments

`configs/experiments.yaml` — adding a parameter needs **no code change**:

```yaml
sweep:
  axes:
    CORE_UTILIZATION: [50, 60, 70]
    PLACE_DENSITY: [0.70, 0.85]
extra:
  - name: clk0p35
    variables: {CLOCK_PERIOD_NS: 0.35}
```

Each experiment runs in its own `FLOW_VARIANT` directory, so runs never overwrite
each other, and a `status.json` per run makes `--rerun-failed` work across
invocations.

## Results

10+ configurations, all reaching GDSII. Ranked by the C++ engine:

```
rank  configuration     score  WNS(ns)  TNS(ns)  setupV  cong%  WL(um)  time(s)
   1  util50_dens0p85  0.9868   0.0000   0.0000       0  18.59    3532    75.9
   2  util50_dens0p7   0.9749   0.0000   0.0000       0  18.89    3626    71.6
   3  stock_defaults   0.9411   0.0000   0.0000       0  21.71    3625    62.0
   …
   8  clk0p40          0.5623  -0.0300  -0.8400      45  24.99    4218   147.2
   9  clk0p35          0.4170  -0.0700  -2.8300      47  24.15    4400   143.1
  10  clk0p30          0.0800  -0.1300  -5.0700      49  26.43    5048   189.0
```

**The headline tradeoff.** Tightening the clock from 0.46 ns to 0.30 ns pushed
TNS from 0 to −5.07 ns, and cost **113% more power** and **35% more area** as the
tools inserted bigger cells chasing timing. Congestion rises monotonically with
utilization (18.59% → 26.43%). Full tables in
[`docs/CONCEPTS.md`](docs/CONCEPTS.md).

### How the score works

Raw metrics are in incompatible units (ns, µm, W, s, %). Summing them directly
would let a wirelength of 3600 swamp a WNS of 0.02. Each is **min-max normalised**
to 0..1 where **1 is always best**, then combined:

```
score = Σ  weight(metric) × normalized(metric)
```

| Group | Weight | Why |
| --- | --- | --- |
| Timing | 45% | A chip that misses timing is not shippable |
| Congestion | 20% | Determines whether it is routable at all |
| Wirelength | 18% | Drives delay and switching power |
| Runtime | 12% | Engineering iteration speed only — no effect on the chip |
| PPA (power, area) | 5% | Cost and heat |

Configurable via `configs/weights.json`. WNS and TNS are **higher is better**
(≤ 0 when violated); everything else is lower-is-better. Utilization, fmax, DRC
and hold violations are **reported but not scored** — utilization is the swept
input and fmax restates WNS (both would double count), while DRC and hold
violations are pass/fail gates, not tradeoffs. `--explain` prints the full model,
each metric's rationale, and the winner's term-by-term breakdown.

> A metric that is identical across all candidates cannot change the ranking: it
> adds the same constant to every score, `(S+c)/(W+c)`, which is monotonic in S.
> It only inflates absolute scores. `--explain` marks these explicitly.

## The UI

Three areas. Deliberately thin — it calls the same `pdflow` orchestration and
shells out to the **same `pd_analyzer` binary** the CLI uses, so the score on
screen is provably the C++ engine's.

- **Input** — design selector, optional netlist upload, three parameter sliders.
- **Execution Progress** — the current stage, updated every 2 s. Probed from the
  filesystem (ORFS drops a canonical artifact per stage), so it is stateless and
  survives a browser reload.
- **Results** — this run's metrics, a recommendation naming only the metrics that
  actually *differentiated* the candidates, and a ranked comparison table.

Netlist upload uses ORFS's `SYNTH_NETLIST_FILES`; it must already be synthesized
to Nangate45 cells with a matching top module, and skips synthesis.

To open a layout interactively in the OpenROAD GUI (needs an X server on
Windows/macOS):

```bash
docker run --rm -it -e DISPLAY=$DISPLAY -v /tmp/.X11-unix:/tmp/.X11-unix \
  -v "$PWD/results/orfs:/work" openroad/orfs:latest \
  openroad -gui /work/results/nangate45/gcd/util50_dens0p85/6_final.odb
```

## Testing

```bash
python -m pytest              # 161 tests
python scripts/build_cpp.py   # 4 C++ CTest suites
```

Weighted toward things that break quietly: report parsing, malformed input,
missing metrics (an empty CSV cell means *not measured*, never zero),
normalisation, ranking, failed-run handling, and full orchestration integration
tests that never invoke OpenROAD. The tests are not written to pass trivially —
verified by mutation.

## Limitations

1. **Timing only discriminates when you sweep the clock.** Utilization and density
   alone leave every run at WNS = 0 on a design this small.
2. **Logic equivalence checking is disabled** (`LEC_CHECK=0`). The bundled
   `kepler-formal` binary is compiled with AVX-512 and `SIGILL`s on this CPU. LEC
   is a verification cross-check, not a PD stage — every stage producing the
   measured numbers still runs.
3. **Runtimes are comparable only within one machine** (Windows→Linux bind mount).
4. **`PLACE_DENSITY` gets clamped** at high utilization by OpenROAD; the collector
   records requested vs. effective so this is visible.
5. **`congestion_overflow_total` is inert on gcd** — the design cannot exhaust
   routing tracks. Forcing it via `MAX_ROUTING_LAYER` crashed OpenROAD's detailed
   router, so that axis was removed. Needs a bigger design.
6. **One design, one platform.** The Nangate45 pin-direction table in the netlist
   analyzer is library-specific.
7. **Power is an estimate** from parasitics and default switching activity.
8. **Scores are relative** to the compared set; runs are sequential.

## Documentation

- [`docs/CONCEPTS.md`](docs/CONCEPTS.md) — EDA concepts in plain language
- [`docs/FLOW_STAGES.md`](docs/FLOW_STAGES.md) — every stage's inputs, outputs and metrics
- [`docs/BUILD_JOURNAL.md`](docs/BUILD_JOURNAL.md) — the development log: every
  decision with its alternatives, and every bug found — including four that
  produced *confidently wrong* results
- [`docs/examples/`](docs/examples/) — real analyzer output and collected metrics

## Project layout

```
configs/     flow.yaml, experiments.yaml, weights.json, generated/
scripts/     CLI entry points
python/pdflow/   config, experiments, sdc, orfs, runner, progress,
                 parsers, metrics, analyzer, paths, dashboard
cpp/         include/ src/ apps/ tests/  (pdo_core + pd_analyzer + netlist_analyzer)
ui/app.py    Streamlit UI
tests/       pytest suite
results/     generated (gitignored)
```

`parsers.py` is deliberately **pure** — text in, numbers out, no filesystem — so
it is fully testable without running a multi-minute flow. The C++ mirrors this:
all logic lives in a `pdo_core` library that both apps and all tests link against.

## Acknowledgements

Physical design by [OpenROAD](https://github.com/The-OpenROAD-Project/OpenROAD)
and [OpenROAD-flow-scripts](https://github.com/The-OpenROAD-Project/OpenROAD-flow-scripts),
timing by [OpenSTA](https://github.com/parallaxsw/OpenSTA), synthesis by
[Yosys](https://github.com/YosysHQ/yosys), streamout by
[KLayout](https://www.klayout.de/), cells from Nangate45 / FreePDK45.
