# Netlist-to-GDSII Physical Design Optimizer

Take a synthesized gate-level netlist, push it through a complete physical-design
flow to a manufacturable layout, run the same design under many different
physical-design configurations, and then automatically decide which configuration
was best — using real measured timing, congestion, wirelength, runtime and PPA
data.

```
Gate-level netlist
   └─▶ Floorplanning ─▶ Power grid ─▶ Global placement ─▶ Timing optimization
        ─▶ Detailed placement ─▶ Clock Tree Synthesis ─▶ Global routing
        ─▶ Detailed routing ─▶ Parasitic extraction ─▶ Static timing analysis
        ─▶ GDSII
                    │
                    ▼
   Automated experiment sweep ─▶ Metric extraction ─▶ C++ ranking ─▶ Best config
```

---

## Who did what (read this first)

This distinction matters, so it comes before anything else.

| Component | Who built it |
| --- | --- |
| Synthesis, floorplanning, placement, CTS, routing, extraction, STA | **OpenROAD / OpenSTA / Yosys** — third-party open-source tools. I did **not** write any placement, routing, or timing algorithm. |
| Docker environment setup and the AVX-512 crash diagnosis | This project |
| Experiment orchestration, config generation, isolation, resume | This project (`python/pdflow`) |
| Report parsing and metric extraction | This project (`python/pdflow/parsers.py`) |
| C++ ranking engine — validation, normalisation, weighting, selection | This project (`cpp/`) |
| C++ netlist graph, fanout/HPWL/density analysis, Verilog + DEF parsers | This project (`cpp/`) |
| Dashboard and plots | This project (`python/pdflow/dashboard.py`) |
| Tests (121 Python + 4 C++ suites) | This project |

Every number in this README was produced by running this project on this
machine. Nothing is illustrative or estimated. Where a result is unimpressive or
a parameter turned out not to matter, it is reported as such.

---

## What problem does this solve?

Turning a circuit description into a physical chip layout involves dozens of
tunable parameters. Change one — say, how tightly the logic cells are packed —
and everything moves: the chip gets smaller (cheaper) but harder to wire up,
which can make it slower, burn more power, and take longer to build.

There is no formula for the best settings. In practice you **run the flow many
times and compare the results**. Doing that by hand is slow and error-prone: you
have to remember which run had which settings, dig metrics out of dozens of log
files, and somehow weigh a 3% wirelength improvement against a 20% runtime
regression.

This project automates that loop end to end:

1. **Run** the same design under many configurations, each fully isolated.
2. **Measure** by parsing the reports the tools actually generated.
3. **Compare** with an explicit, configurable scoring model that says *why* one
   configuration beat another.

---

## The concepts, in plain language

If you are a software engineer new to chip design, this section is the one to
read. Each idea is explained by analogy first, then precisely.

### What is a gate-level netlist?

Hardware starts as **RTL** — code, usually Verilog, describing behaviour
(`if reset then count <= 0`). A tool called a **synthesizer** compiles that into
a **gate-level netlist**: a parts list plus a wiring list.

- **Cells** are the parts: AND gates, inverters, flip-flops (1-bit memories).
  They come from a **standard cell library** — a catalogue of pre-designed,
  pre-characterised building blocks for a specific manufacturing process.
- **Nets** are the wires connecting them.

It is very close to a compiler's output: RTL is the source, the netlist is the
"object code", and the cell library is the instruction set. It says *what
connects to what* but nothing about *where anything physically sits*.

Real example from this project (`6_final.v`):

```verilog
NAND2_X1 _498_ (.A1(_051_), .A2(_052_), .ZN(_000_));
```
"Instantiate a 2-input NAND gate of drive strength 1, called `_498_`. Its inputs
come from nets `_051_` and `_052_`; its output drives net `_000_`."

The `gcd` design used here has **569 cells and 637 nets**.

### What is floorplanning?

Deciding the chip's **size and shape**, and where things go at the coarsest
level — like deciding a building's footprint and where the lifts and stairwells
go before laying out individual offices.

The key knob is **core utilization**: what fraction of the chip area the cells
are allowed to occupy. 50% utilization means the cells fill half the available
area and half is empty space for wiring. Lower = roomier and easier to wire, but
a bigger, more expensive chip.

Floorplanning also builds the **power delivery network (PDN)** — a grid of thick
metal carrying power and ground to every cell. It runs on upper metal layers,
and it consumes routing space that signals then cannot use.

### What is placement?

Choosing an **exact position for every cell**. With 569 cells there are
astronomically many arrangements, so it happens in two stages:

- **Global placement** spreads cells to roughly good positions, minimising
  estimated wire length. Cells may overlap and sit off-grid — it is an
  approximate, continuous optimisation.
- **Detailed placement** snaps every cell onto a legal row and site, removing all
  overlaps while disturbing the global result as little as possible.

Placement matters enormously because **wire delay dominates modern chips**. Two
cells that talk constantly should be near each other.

Between the two stages, **timing optimization** runs: swapping a gate for a
higher-drive version, or inserting **buffers** (repeaters) on long wires.

### What is CTS (Clock Tree Synthesis)?

The **clock** is a signal that ticks constantly and tells every flip-flop when to
capture its input. In `gcd`, 35 flip-flops all need it.

The problem: those flip-flops are scattered across the chip, and one gate cannot
drive 35 loads. Worse, if the clock arrives at different flip-flops at different
times — **clock skew** — the chip breaks.

CTS builds a **balanced tree of buffers** so the clock reaches every flip-flop at
almost exactly the same moment. From the real CTS log for this design:

```
[INFO CTS-0018]     Created 5 clock buffers.
[INFO CTS-0012]     Minimum number of buffers in the clock path: 2.
[INFO CTS-0013]     Maximum number of buffers in the clock path: 2.
```

Every path passes through exactly 2 buffers — that balance *is* the point.

### What is routing?

Placement decided *where* cells are; routing draws the **actual metal wires**
connecting them, across roughly 10 stacked metal layers. Odd layers run
horizontally, even ones vertically, joined by **vias**.

- **Global routing** plans coarse paths through a grid of tiles and reports where
  demand for wiring exceeds supply.
- **Detailed routing** commits to exact wire geometry on exact layers, obeying
  every manufacturing rule (spacing, width, via rules).

Detailed routing is usually the longest stage — **routing is 45–55% of total
runtime** in these measurements.

Real per-layer output from this project:
```
Total wire length = 3625 um.
Total wire length on LAYER metal2 = 1628 um.
Total wire length on LAYER metal3 = 1674 um.
```

### What is Static Timing Analysis (STA)?

Checking that **every signal arrives in time**, without simulating the circuit.

A digital chip works in lockstep: on each clock tick, data leaves one flip-flop,
travels through logic, and must arrive at the next flip-flop *before* the next
tick. STA computes the delay of every path and checks it against the clock
period.

"Static" means exhaustive-by-analysis rather than by simulation: it checks all
paths without needing test inputs. Two failure modes:

- **Setup violation** — data arrives too late. Fix by running the clock slower.
- **Hold violation** — data arrives too *early* and overwrites the next stage
  before it captured the old value. Slowing the clock does **not** help; a hold
  violation is a hard failure at any frequency.

STA needs **parasitics**: real wires have resistance and capacitance that slow
signals down. After routing, extraction produces a **SPEF** file describing them,
and STA uses it for the final sign-off numbers.

### What are WNS and TNS?

**Slack** = how much time to spare a path has. Positive is good; negative means
too slow.

- **WNS (Worst Negative Slack)** — the slack of the single worst path. It answers
  *"how badly does the worst case fail?"*
- **TNS (Total Negative Slack)** — the sum of all negative slacks. It answers
  *"how widespread is the problem?"*

Both are ≤ 0 when timing fails and 0 when it is met, so **higher is better** for
both. The distinction matters:

| WNS | TNS | Meaning |
| --- | --- | --- |
| −0.5 ns | −0.5 ns | One bad path. Probably a local fix. |
| −0.5 ns | −250 ns | Hundreds of failing paths. Something is fundamentally wrong. |

In this project **every configuration achieved WNS = TNS = 0** — see
[Honest limitations](#honest-limitations).

### What is congestion?

Each region of the chip has a finite number of **routing tracks** — lanes
available for wires. Congestion is demand versus supply, like traffic.

- **Usage %** — how much of the available track capacity got used.
- **Overflow** — the number of tiles demanding *more* tracks than physically
  exist. Overflow > 0 means the router is being asked for the impossible; it must
  detour wires, which lengthens them, adds delay, and can fail outright.

This project measured **18.59% to 25.87%** usage with **zero overflow** across
all configurations — rising steadily with utilization, exactly as theory predicts.

### What is PPA?

**Power, Performance, Area** — the three axes every chip is judged on.

- **Power** — energy consumed. Splits into *dynamic* (switching, charging wire
  capacitance) and *static/leakage* (burned continuously just by being on).
- **Performance** — maximum clock speed, i.e. timing.
- **Area** — silicon consumed. Smaller means more chips per wafer, so cheaper.

They fight each other. Faster usually means bigger and hotter. Smaller usually
means harder to route, hence slower.

### Why do physical-design parameters create tradeoffs?

Concretely, raising core utilization:

| Effect | Direction | Why |
| --- | --- | --- |
| Chip area | **better** (smaller) | Same logic in less space |
| Wire length | **better** (shorter) | Cells are closer together |
| Congestion | **worse** | Less free space for wires |
| Routing runtime | **worse** | The router works harder to find legal paths |
| Timing | **could go either way** | Shorter wires help; congestion detours hurt |

Here is that tradeoff **measured by this project**, not asserted:

| Achieved utilization | Congestion | Routed wirelength | Total runtime |
| --- | --- | --- | --- |
| 56% | 18.59% | 3532 um | 75.9 s |
| 63% | 21.71% | 3625 um | 62.0 s |
| 69% | 22.46% | 3611 um | 74.5 s |
| 78% | 25.87% | 3602 um | 69.9 s |

Congestion rises monotonically with utilization — a clean, real trend. Wirelength
and runtime are noisier, because at this design size other effects are the same
order of magnitude as the trend. That is an honest result, not a tidy one.

---

## Project architecture

```
netlist-to-gdsii-optimizer/
├── configs/
│   ├── flow.yaml            # environment, design, paths, ORFS variables
│   ├── experiments.yaml     # the parameter matrix
│   ├── weights.json         # scoring model for the C++ analyzer
│   └── generated/           # per-experiment config.mk (auto-generated)
├── scripts/                 # CLI entry points
│   ├── run_experiments.py   # run the sweep
│   ├── collect_metrics.py   # parse reports -> CSV/JSON
│   ├── build_cpp.py         # build + test the C++ (in Docker or natively)
│   └── make_dashboard.py    # plots + HTML
├── python/pdflow/           # the orchestration library
│   ├── config.py            # typed config (dataclasses, no hardcoded paths)
│   ├── experiments.py       # matrix expansion, config generation
│   ├── orfs.py              # launching OpenROAD (docker | native)
│   ├── runner.py            # orchestration, status.json, resume
│   ├── parsers.py           # pure text -> metric functions
│   ├── metrics.py           # collection, validation, export
│   ├── paths.py             # ORFS directory layout
│   └── dashboard.py         # matplotlib plots + static HTML
├── cpp/
│   ├── include/pdo/         # headers
│   ├── src/                 # library implementation
│   ├── apps/                # pd_analyzer.cpp, netlist_analyzer.cpp
│   ├── tests/               # 4 CTest suites + a tiny test framework
│   └── CMakeLists.txt
├── tests/                   # 121 pytest tests
├── docs/
│   ├── BUILD_JOURNAL.md     # what was built, why, and every bug found
│   └── FLOW_STAGES.md       # inputs/outputs of every flow stage
└── results/                 # generated (gitignored)
```

**Layering.** Each layer depends only on those below it:

```
scripts/ (CLI)
   └─ pdflow.runner ─ pdflow.metrics ─ pdflow.dashboard
        └─ pdflow.orfs ─ pdflow.experiments ─ pdflow.parsers
             └─ pdflow.config ─ pdflow.paths
```

`parsers.py` is deliberately **pure** — text in, numbers out, no filesystem — so
it is fully testable without running a multi-minute flow.

The C++ side mirrors this: all logic lives in a `pdo_core` static library, and the
two applications and the test suites link against the identical code.

---

## Setup

### Requirements

- **Docker** with Linux containers (Docker Desktop on Windows/macOS is fine)
- **Python 3.10+** with `pyyaml`, `matplotlib`, `pytest`
- ~6 GB disk for the OpenROAD image
- **No local C++ toolchain needed** — the build runs in the container

```bash
pip install pyyaml matplotlib pytest
docker pull openroad/orfs:latest       # ~4.6 GB
```

Verify the image:
```bash
docker run --rm openroad/orfs:latest openroad -version
```

### On a Linux host with OpenROAD already installed

Set `execution.mode: native` and `execution.native.orfs_root` in
`configs/flow.yaml`; everything else is unchanged.

---

## How to run one design

The simplest possible complete flow — netlist to GDSII:

```bash
python scripts/run_experiments.py --only stock_defaults
```

That runs `gcd` on Nangate45 with the design's stock settings and takes about
**one minute**. Outputs land in:

```
results/orfs/results/nangate45/gcd/stock_defaults/
    6_final.gds      the manufacturable layout
    6_final.def      placed + routed design with coordinates
    6_final.v        final gate-level netlist
    6_final.spef     extracted parasitics
    6_final.odb      OpenROAD database (what the GUI opens)
results/orfs/reports/nangate45/gcd/stock_defaults/
    6_finish.rpt     sign-off timing + power
results/orfs/logs/nangate45/gcd/stock_defaults/
    *.log            one log per stage
```

To preview without running anything:
```bash
python scripts/run_experiments.py --dry-run
```

---

## How to run experiments

Define the matrix in `configs/experiments.yaml`:

```yaml
sweep:
  method: product
  constants:
    PLACE_DENSITY_LB_ADDON: ""     # required; see the note below
  axes:
    CORE_UTILIZATION: [50, 60, 70]
    PLACE_DENSITY: [0.70, 0.85]
extra:
  - name: stock_defaults
    variables: {}
```

Run it:
```bash
python scripts/run_experiments.py              # ~8 min for 7 configurations
python scripts/run_experiments.py --rerun-failed   # retry only failures
python scripts/run_experiments.py --force --only util50_dens0p7
```

**Adding a parameter needs no code change** — add an axis. Any ORFS variable
works (`CORE_ASPECT_RATIO`, `CTS_CLUSTER_SIZE`, `TNS_END_PERCENT`, …).

> **Why `PLACE_DENSITY_LB_ADDON: ""` is required.** ORFS checks
> `PLACE_DENSITY_LB_ADDON` first and, when it is set, ignores `PLACE_DENSITY`
> entirely. The stock `gcd` config sets it to `0.20`, so sweeping `PLACE_DENSITY`
> was a **silent no-op** until this was cleared. Full diagnosis in
> [`docs/BUILD_JOURNAL.md`](docs/BUILD_JOURNAL.md) Step 7.

Then collect the metrics:
```bash
python scripts/collect_metrics.py
```

```
experiment               status      WNS(ns)    TNS(ns)    WL(um)   cong%  time(s)
----------------------------------------------------------------------------------
util50_dens0p7           success      0.0000     0.0000      3626   18.89     71.6
util50_dens0p85          success      0.0000     0.0000      3532   18.59     75.9
util60_dens0p7           success      0.0000     0.0000      3611   22.46     74.5
util60_dens0p85          success      0.0000     0.0000      3643   22.32     71.1
util70_dens0p7           success      0.0000     0.0000      3602   25.87     69.9
util70_dens0p85          success      0.0000     0.0000      3602   25.87     83.2
stock_defaults           success      0.0000     0.0000      3625   21.71     62.0

7 experiment(s), 48 distinct metrics
```

---

## How to run the C++ analyzer

Build (and run the unit tests) — no local compiler required:

```bash
python scripts/build_cpp.py
```
```
100% tests passed, 0 tests failed out of 4
built:
  ok  cpp/build/pd_analyzer
  ok  cpp/build/netlist_analyzer
```

The binaries are Linux executables. On Linux run them directly; on
Windows/macOS run them inside the container:

```bash
docker run --rm -v "$PWD:/src" -w /src openroad/orfs:latest \
  ./cpp/build/pd_analyzer --metrics results/analysis/metrics.json --explain
```

### `pd_analyzer` — rank the configurations

```
rank  configuration     score  WNS(ns)  cong%  WL(um)  time(s)  power(W)  area(um2)  util%  DRC
------------------------------------------------------------------------------------------------
   1  util50_dens0p85  0.9140   0.0000  18.59    3532    75.89  0.002450        683  56.00    0
   2  stock_defaults   0.7903   0.0000  21.71    3625    62.03  0.002450        683  63.00    0
   3  util50_dens0p7   0.7742   0.0000  18.89    3626    71.60  0.002450        685  56.00    0
   4  util70_dens0p7   0.7222   0.0000  25.87    3602    69.85  0.002440        683  78.00    0
   5  util60_dens0p7   0.6943   0.0000  22.46    3611    74.47  0.002480        687  69.00    0
   6  util60_dens0p85  0.6570   0.0000  22.32    3643    71.13  0.002480        689  70.00    0
   7  util70_dens0p85  0.6465   0.0000  25.87    3602    83.21  0.002440        683  78.00    0

BEST CONFIGURATION: util50_dens0p85
```

**How the score works.** Raw metrics are in incompatible units — nanoseconds,
microns, watts, seconds, percentages. Summing them directly would let a
wirelength of 3600 swamp a WNS of 0.02 regardless of weights. So each metric is
first **min-max normalised** to 0..1 where **1 is always best**, then combined:

```
score = Σ  weight(metric) × normalized(metric)
```

Default weights (configurable via `--weights`):

| Group | Weight | Why |
| --- | --- | --- |
| Timing | 45% | A chip that misses timing is not shippable |
| Congestion | 20% | Determines whether it is routable at all |
| Wirelength | 18% | Drives delay and switching power |
| Runtime | 12% | Engineering iteration speed only — no effect on the chip |
| PPA (power, area) | 5% | Cost and heat |

**Direction of every metric, and why:**

| Metric | Direction | Reason |
| --- | --- | --- |
| WNS, TNS | **higher is better** | ≤ 0 when violated, so closer to zero is better |
| setup / hold violations | lower is better | Each is a broken path; zero is required |
| congestion usage, overflow | lower is better | Leaves routing headroom |
| wirelength | lower is better | Less delay and less switching power |
| runtime | lower is better | Faster iteration (does not affect the chip) |
| power, area | lower is better | Less heat; more dies per wafer |
| utilization, fmax, DRC | **reported, not scored** | See below |

Utilization is reported rather than scored because it is the *swept input*; its
consequences already appear via congestion, wirelength and area, so scoring it
would double count. DRC violations are a pass/fail manufacturability gate, not
something to trade off against runtime.

`--explain` prints the full model, the observed range of each metric, and the
winner's term-by-term breakdown.

### `netlist_analyzer` — circuit connectivity and geometry

```bash
docker run --rm -v "$PWD:/src" -w /src openroad/orfs:latest \
  ./cpp/build/netlist_analyzer \
    --netlist results/orfs/results/nangate45/gcd/util50_dens0p85/6_final.v \
    --def     results/orfs/results/nangate45/gcd/util50_dens0p85/6_final.def
```

Real output:

```
Matched 569 of 569 netlist instances to DEF coordinates

cells 569 | nets 637 | pins 1722 | cell types 31

Graph audit
-----------
unknown-direction pins : 0
multi-driven nets      : 0
undriven nets          : 0
-> every net has exactly one driver; the pin-direction table is consistent.

Fanout distribution      average 1.76, median 1, max 19
     1   384  60.3%  ##############################
     2   110  17.3%  ########
     3    62   9.7%  ####
    19     1   0.2%

Highest-fanout nets          Longest nets
net75   19 loads  44.36 um   net71   16 loads  45.12 um
_291_   16 loads  35.27 um   net75   19 loads  44.36 um

total HPWL 2996.6 um, average net length 5.31 um

Densest regions (6x6 grid, average 15.8 cells/bin)
col 3 row 2 -> 37 cells (2.34x average)
```

**How it works.** The circuit is modelled as a bipartite graph — cells and nets —
stored in contiguous `std::vector`s referencing each other by **integer index**
rather than pointer. Name lookup happens once at parse time via `unordered_map`;
everything after is O(1). This is cache-friendly and has no dangling-pointer
hazards.

**HPWL** (Half-Perimeter Wire Length) is the perimeter of the smallest box
containing a net's driver and all its sinks, halved. It is the standard cheap
estimate of how much wire a net needs, and it is what placers actually optimise.

**A note on pin direction.** A structural netlist says what connects to what, but
not which pins are inputs and which are outputs — that lives in the cell library.
Rather than add a Liberty parser, this uses the Nangate45 naming convention
(`Z, ZN, Q, QN, S, CO` are outputs) with one documented exception: on a
multiplexer `S` is the select *input*. Critically, the assumption is then
**verified**: `audit()` checks that every net has exactly one driver, and reports
any that do not. On the real netlist it reports zero violations.

The audit also flags **19 "dangling" nets**. I checked rather than assumed: all
19 are `QN` outputs of flip-flops whose inverted output the design does not use.
Entirely normal, and correctly distinguished from an error.

---

## Visualization

```bash
python scripts/make_dashboard.py --open
```

Generates `results/dashboard/index.html` with three plots and a full metric
table:

- **Tradeoff** — achieved utilization vs congestion, wirelength and runtime
  (three panels, never two y-axes on one chart)
- **Ranking** — weighted score per configuration
- **Runtime breakdown** — stacked by flow stage, showing routing dominating

Plots are rendered in both light and dark variants; the page picks one via
`prefers-color-scheme`. Colours come from a palette validated for colour-vision
deficiency, and the full data table is always present so nothing depends on
colour alone.

### Opening the layout in the OpenROAD GUI

The plots summarise numbers; the GUI shows the actual chip — cells, wires, the
clock tree, congestion and IR-drop heatmaps.

```bash
# Linux
xhost +local:docker
docker run --rm -it -e DISPLAY=$DISPLAY -v /tmp/.X11-unix:/tmp/.X11-unix \
  -v "$PWD/results/orfs:/work" openroad/orfs:latest \
  openroad -gui /work/results/nangate45/gcd/util50_dens0p85/6_final.odb
```

On Windows or macOS an X server is required (VcXsrv, X410, or XQuartz); set
`DISPLAY` to point at it.

OpenROAD also writes static images without any GUI, in
`results/orfs/reports/nangate45/gcd/<variant>/`:
`final_routing.webp`, `final_congestion.webp`, `final_clocks.webp`,
`final_ir_drop.webp`, `final_worst_path.webp`.

---

## Testing

```bash
python -m pytest              # 121 tests
python scripts/build_cpp.py   # builds + runs 4 C++ CTest suites
```

```
121 passed in 3.83s
100% tests passed, 0 tests failed out of 4
```

Coverage is deliberately weighted toward the things that break quietly:

| Area | Examples |
| --- | --- |
| Report parsing | power tables, congestion tables, iterative last-match, truncated reports, non-numeric junk |
| Malformed input | invalid YAML, missing sections, bad JSON, unbounded JSON nesting, headerless CSV |
| Missing metrics | partial runs, empty CSV cells treated as missing rather than zero |
| Normalisation | both directions, degenerate ranges, clamping |
| Ranking | weight sensitivity, ties, missing optional metrics, empty input |
| Failed experiments | failure vs timeout, keep-going, exceptions mid-sweep, corrupt `status.json` |
| Orchestration (integration) | full sweeps against a stub invoker — no OpenROAD run needed |

The tests are **not** written to pass trivially. Verified by mutation: changing
the detailed-route parser to take the first iteration instead of the last makes
`test_detailed_route_takes_the_final_iteration` fail with `assert 59 == 0`, and
reverting makes it pass again.

---

## Honest limitations

These are real and worth stating plainly.

1. **Timing does not discriminate in these results.** Every configuration
   achieved WNS = TNS = 0, so the timing group — 45% of the weight — is
   *degenerate*: all candidates score 1.0 and it cannot separate them. The
   ranking is decided by congestion, wirelength, runtime and PPA. `gcd` is tiny
   (569 cells) and loosely constrained. A larger design would exercise timing
   properly. `--explain` labels degenerate metrics explicitly rather than hiding
   this.

2. **Logic equivalence checking is disabled** (`LEC_CHECK=0`). The bundled
   `kepler-formal` binary is compiled with **AVX-512** and dies with `SIGILL` on
   this CPU (Intel Alder Lake i7-1255U, which has no AVX-512 —
   `objdump` shows `%zmm` registers; even `--version` crashes). LEC is a
   verification cross-check, not a physical-design stage: every stage that
   produces the measured numbers still runs. Full diagnosis in the journal, Step 3.

3. **Runtimes are only comparable within this machine.** The flow runs over a
   Windows→Linux Docker bind mount, which is slower than native Linux I/O.
   Cross-machine runtime comparison would be meaningless.

4. **`PLACE_DENSITY` is clamped at high utilization.** OpenROAD raises a density
   request that the design cannot physically meet
   (`GPL-0302 ... Automatically adjusting to uniform density 0.8700`), so
   `util70_dens0p7` and `util70_dens0p85` collapse onto the *same* placement. The
   collector records `place_density_requested`, `place_density_effective` and
   `place_density_clamped` so this is visible rather than silently inflating the
   apparent number of independent data points.

5. **One design, one platform.** Only `gcd` on Nangate45 is exercised. The
   orchestration is design-agnostic, but the Nangate45 pin-direction table in the
   netlist analyzer is not.

6. **Power is an estimate.** OpenSTA computes it from extracted parasitics and
   default switching activity, not from a real workload.

7. **Scores are relative, not absolute.** Normalisation is against the compared
   set, so adding a candidate changes every score. Correct for "pick the best of
   these N"; not a measure of absolute quality.

8. **Experiments run sequentially.** Fine at this scale; a larger design would
   want a process pool.

---

## Further reading

- [`docs/BUILD_JOURNAL.md`](docs/BUILD_JOURNAL.md) — the full development log:
  every step, every architectural decision with its alternatives and tradeoffs,
  and every bug found (including three that produced *confidently wrong* results).
- [`docs/FLOW_STAGES.md`](docs/FLOW_STAGES.md) — inputs and outputs of every
  stage in the flow.

## Acknowledgements

Physical design is performed by
[OpenROAD](https://github.com/The-OpenROAD-Project/OpenROAD) and
[OpenROAD-flow-scripts](https://github.com/The-OpenROAD-Project/OpenROAD-flow-scripts),
timing analysis by [OpenSTA](https://github.com/parallaxsw/OpenSTA), synthesis by
[Yosys](https://github.com/YosysHQ/yosys), and GDSII streamout by
[KLayout](https://www.klayout.de/). The Nangate45 / FreePDK45 open cell library
provides the standard cells.
