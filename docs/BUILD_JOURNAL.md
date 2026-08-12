# Build Journal — Netlist-to-GDSII Physical Design Optimizer

A running log of what was built, why, and what it means. Written for someone who
is a strong software engineer but new to EDA / chip design.

Each entry records a step that was **actually executed and verified**. Nothing
here is aspirational.

---

## Phase 1 — Establish a Real Physical-Design Flow

### Step 1: Survey the host environment and choose an execution strategy

**What I did:**
Inventoried the machine before writing any code. Found:

| Tool | Status |
| --- | --- |
| Docker | 27.5.1, Linux containers via WSL2 backend |
| WSL distros | only `docker-desktop` (no general-purpose Ubuntu distro) |
| Python | 3.13.9 (Anaconda) with pandas, matplotlib, pytest, pyyaml |
| git | present |
| cmake / g++ / gcc | **absent on the Windows host** |

Decision: **all Linux-native work (OpenROAD, and C++ compilation) runs inside
Docker**; the Python orchestration layer runs on the host and drives Docker.

**Why I did it:**
The project targets a Linux EDA toolchain, but the host is Windows with no C++
compiler. Rather than fight that, the container becomes the single source of
truth for the Linux toolchain. This also makes the project reproducible for
anyone else — they need Docker and Python, nothing more.

**What this means:**
EDA tools are effectively Linux-only and have deep dependency trees (Tcl, Boost,
LEF/DEF parsers, SAT solvers). Docker gives a known-good, pre-built Linux
userspace so we never have to compile OpenROAD ourselves. The Python layer
treats `docker run` as its "remote execution" primitive.

**Decision recorded — how to obtain OpenROAD:**
- *Option A:* build OpenROAD from source. Rejected — hours of build time, and
  the task explicitly says not to build a PD engine.
- *Option B:* install into a WSL Ubuntu distro. Rejected — no such distro exists
  here, and it would make the setup non-portable.
- *Option C (selected):* use the official `openroad/orfs` Docker image.
- *Tradeoff:* a 4.64 GB image download, and file I/O crosses a Windows→Linux
  bind mount (slower than native). Acceptable for a small design like `gcd`.

**Proof it worked:**
```
$ docker images | grep openroad
openroad/orfs:latest  4.64GB

$ docker run --rm openroad/orfs:latest openroad -version
26Q3-1080-gab6fd26351
$ docker run --rm openroad/orfs:latest sta -version
3.1.0
$ docker run --rm openroad/orfs:latest yosys -V
Yosys 0.68+post
```

---

### Step 2: Find the ORFS knobs needed for isolated, redirectable experiment runs

**What I did:**
Before writing the orchestration layer, I read the ORFS `Makefile` and
`scripts/variables.mk` to find out how to (a) send output somewhere other than
the image's internal directory, and (b) keep parallel experiments from
overwriting each other.

Found four variables that make the whole project possible:

| Variable | Purpose |
| --- | --- |
| `WORK_HOME` | Root for all generated output. Defaults to `.` inside the image. |
| `FLOW_VARIANT` | Per-run subdirectory name. Defaults to `base`. |
| `DESIGN_CONFIG` | Path to the design's `config.mk`. |
| `LEC_CHECK` | Enables/disables logic equivalence checking. |

From `flow/scripts/variables.mk:46-49`, every output directory is derived as:
```
LOG_DIR     = $(WORK_HOME)/logs/$(PLATFORM)/$(DESIGN_NICKNAME)/$(FLOW_VARIANT)
OBJECTS_DIR = $(WORK_HOME)/objects/$(PLATFORM)/$(DESIGN_NICKNAME)/$(FLOW_VARIANT)
REPORTS_DIR = $(WORK_HOME)/reports/$(PLATFORM)/$(DESIGN_NICKNAME)/$(FLOW_VARIANT)
RESULTS_DIR = $(WORK_HOME)/results/$(PLATFORM)/$(DESIGN_NICKNAME)/$(FLOW_VARIANT)
```

I also confirmed that `CORE_UTILIZATION` and `PLACE_DENSITY` are genuine,
first-class ORFS tunables (`scripts/variables.yaml:616`), not something I would
have to invent — which means the experiment sweep drives the real tool, not a
wrapper of my own making.

**Why I did it:**
Phase 2 requires each experiment to run in its own isolated results directory and
never overwrite a previous experiment. `WORK_HOME` + `FLOW_VARIANT` gives exactly
that for free, using the tool's own supported mechanism. Discovering this *before*
coding avoided inventing a fragile copy-the-outputs-afterwards scheme.

**What this means:**
A physical-design flow produces a lot of intermediate state: a database per
stage, logs per stage, and reports per stage. `WORK_HOME=/work` points all of it
at a bind-mounted directory on my machine, and `FLOW_VARIANT=util60_dens0.65`
gives that specific parameter combination its own folder. Two experiments can
therefore coexist without interfering.

**Proof it worked:**
`grep` of the ORFS Makefile confirmed the definitions above, and the first flow
run wrote into `results/orfs/{logs,objects,reports,results}/nangate45/gcd/base/`
on the Windows host exactly as predicted.

---

### Step 3: Debug a real `SIGILL` crash — AVX-512 binary on a CPU without AVX-512

**What I did:**
The very first `gcd` run failed part-way through clock tree synthesis:

```
[INFO RSZ-0033] No hold violations found.
Error: cts.tcl, 81 child killed: illegal instruction
make[1]: *** [Makefile:544: do-4_1_cts] Error 1
```

I traced it instead of guessing:

1. Note *what already succeeded*: synthesis, floorplan, placement, CTS proper
   (`CTS-0500 Runtime: 0.66s`), detailed placement and `repair_timing` all
   completed. So the crash was **after** the real PD work.
2. `"child killed"` is Tcl's wording for a **forked child process** dying — so
   the crash is in an external binary, not inside OpenROAD.
3. Searched the ORFS Tcl for `exec`. Found `scripts/lec_check.tcl:64`:
   ```tcl
   eval exec $::env(KEPLER_FORMAL_EXE) --config $::env(OBJECTS_DIR)/${step}_lec_test.yml
   ```
4. Confirmed this path was actually taken: the run had already written
   `results/.../4_before_rsz_lec.v` and `4_after_rsz_lec.v`.
5. Reproduced the crash **in isolation**, with no design involved at all:
   ```
   $ docker run --rm openroad/orfs:latest \
       bash -c "/OpenROAD-flow-scripts/tools/install/kepler-formal/bin/kepler-formal --version"
   Illegal instruction
   ```
6. Found the root cause. The host CPU is a 12th-gen Intel Core i7-1255U
   (Alder Lake), which has **no AVX-512** — its `/proc/cpuinfo` lists `avx2`
   and *zero* `avx512*` flags. But the shipped binary uses AVX-512:
   ```
   $ objdump -d .../kepler-formal | grep -oE '%zmm[0-9]+' | sort -u
   %zmm0 %zmm1 %zmm10 %zmm11 %zmm12 %zmm13 %zmm14 %zmm15 ...
   ```
   `%zmm*` are the 512-bit registers. The binary was compiled for a CPU that
   supports them; this one does not, so it dies on its very first vector
   instruction — which is why even `--version` crashes.

**The workaround (not a hack, a supported switch):**
Set `LEC_CHECK=0`. `lec_check_enabled` in `scripts/lec_check.tcl` gates the whole
feature on it:
```tcl
proc lec_check_enabled { } {
  return [expr { [env_var_equals LEC_CHECK 1] && ... }]
}
```

**Why this is safe to disable:**
LEC (Logic Equivalence Checking) is a **verification** step, not a physical-design
step. It formally proves that the resizer's buffer insertion / gate sizing did not
change the circuit's logic function. Turning it off does not alter floorplanning,
placement, CTS, routing, parasitic extraction, or timing analysis — it only removes
an independent correctness cross-check. Every number this project measures is
produced by stages that still run. This limitation is recorded in the README.

**What this means:**
Modern CPUs support different instruction sets. If a program is compiled assuming
AVX-512 and you run it on a chip without it, the CPU hits an opcode it cannot
decode and the OS kills the process with `SIGILL` ("illegal instruction"). Docker
does **not** protect you from this: containers share the host kernel *and the host
CPU*, so they isolate software dependencies but not hardware capabilities. This is
a genuinely common portability failure in shipped EDA/HPC binaries.

**Decision recorded — how to handle the crash:**
- *Option A:* patch/rebuild `kepler-formal` without AVX-512. Rejected — it is a
  third-party tool, unrelated to this project's goals, and would mean maintaining
  a custom image.
- *Option B:* silently skip CTS. Rejected — that would remove a required PD stage
  and invalidate all timing results.
- *Option C (selected):* set `LEC_CHECK=0`, keeping every physical-design stage
  intact and disabling only the optional formal check.
- *Tradeoff:* we lose an independent guarantee that timing optimization preserved
  logic. Mitigated by the fact that OpenROAD's own `check_placement`, DRC, and
  antenna checks still run, and this is documented rather than hidden.

**Proof it worked:**
The standalone `kepler-formal --version` reproduction above isolates the fault to
the third-party binary with no design loaded, and the `objdump` output identifies
the exact instruction-set mismatch. See Step 4 for the full flow completing once
`LEC_CHECK=0` is set.

---

### Step 4: Complete `gcd` / Nangate45 run — netlist all the way to GDSII

**What I did:**
Ran the full flow with the fix from Step 3:

```
docker run --rm -v "<repo>/results/orfs:/work" openroad/orfs:latest \
  bash -c "cd /OpenROAD-flow-scripts/flow && \
           make WORK_HOME=/work LEC_CHECK=0 DESIGN_CONFIG=./designs/nangate45/gcd/config.mk"
```

It completed end-to-end in **1 min 26 s** wall clock.

**Why I did it:**
The whole project depends on a trustworthy baseline. Before automating anything,
one complete, verified run must exist — otherwise the experiment sweep would just
be automating a broken flow.

**What this means (the stages, in order):**

| Stage | What it does | Key output |
| --- | --- | --- |
| `1_1/1_2_yosys`, `1_synth` | Logic synthesis: turns RTL into a **gate-level netlist** — real library cells wired together | `1_2_yosys.v`, `1_synth.odb` |
| `2_1_floorplan` | Decides the chip's size/shape and where the I/O sits | `2_1_floorplan.odb` |
| `2_3_floorplan_tapcell` | Inserts tap/well-tie cells required by the process | `2_3_...odb` |
| `2_4_floorplan_pdn` | Builds the **power delivery network** (the VDD/GND metal grid) | `2_4_...odb` |
| `3_1/3_3_place_gp` | **Global placement**: spreads cells to roughly good positions | `3_3_place_gp.odb` |
| `3_2_place_iop` | Places I/O pins around the boundary | `3_2_place_iop.odb` |
| `3_4_place_resized` | **Timing optimization**: resizes gates / inserts buffers | `3_4_place_resized.odb` |
| `3_5_place_dp` | **Detailed placement**: snaps cells onto legal rows/sites | `3_5_place_dp.odb` |
| `4_1_cts` | **Clock Tree Synthesis**: builds a balanced buffer tree so the clock reaches every flip-flop at nearly the same time | `4_1_cts.odb` |
| `5_1_grt` | **Global routing**: plans coarse wire paths, reports congestion | `5_1_grt.odb` |
| `5_2_route` | **Detailed routing**: commits to exact metal wires and vias | `5_2_route.odb` |
| `5_3_fillcell`, `6_1_fill` | Fills empty space with filler cells for manufacturability | `6_1_fill.odb` |
| `6_1_merge` | Streams the layout out to **GDSII** via KLayout | `6_final.gds` |
| `6_report` | Final parasitic extraction + **static timing analysis** | `6_finish.rpt`, `6_final.spef` |

**Baseline results actually measured (not fabricated):**

| Metric | Value | Source |
| --- | --- | --- |
| WNS (worst negative slack) | `0.00` | `reports/.../6_finish.rpt` |
| TNS (total negative slack) | `0.00` | `reports/.../6_finish.rpt` |
| Setup violations | `0` | `6_finish.rpt` |
| Hold violations | `0` | `6_finish.rpt` |
| Total power | `2.45e-03 W` | `6_finish.rpt` `report_power` |
| Design area | `683 um^2`, 63% utilization | `logs/.../6_report.log` |
| Detailed-route wirelength | `3679 um` | `logs/.../5_2_route.log` |
| Global-route wirelength | `6421 um` | `logs/.../5_1_grt.log` |
| Peak congestion | `21.71%` total usage, `0` overflow | `logs/.../5_1_grt.log` |
| Final DRC violations | `0` | `5_route_drc.rpt` (empty) + DRT-0199 |
| Routed nets | `617` | `logs/.../5_1_grt.log` |

Detailed routing converged: violations went `59 → 29 → 20 → 0` across iterations.

**Proof it worked:**
GDSII and all sign-off artifacts exist on disk:
```
results/orfs/results/nangate45/gcd/base/
  6_final.gds     516.3 KB   <- the manufacturable layout
  6_final.def     394.0 KB   <- placed+routed design w/ coordinates
  6_final.v        46.4 KB   <- final gate-level netlist
  6_final.spef    430.3 KB   <- extracted parasitics (R/C) for timing
```
`6_final.gds` being non-empty is the definition of "netlist reached GDSII".

---

### Step 5: Validate the per-experiment config-override mechanism

**What I did:**
Before writing the orchestration layer, I proved that a *generated* config file
can override ORFS tunables and that runs stay isolated. Wrote a probe config that
`include`s the stock gcd config and then overrides it, and ran it with
`FLOW_VARIANT=probe`.

Hit and fixed a real bug along the way: my first attempt used `$(FLOW_HOME)` in
the generated file and failed with
```
variables.mk:23: *** PLATFORM variable not set..  Stop.
```
Cause: the ORFS Makefile does `include $(DESIGN_CONFIG)` at line 89 but only
defines `FLOW_HOME` around line 145 — so `$(FLOW_HOME)` expands to empty inside a
design config, and the `include` silently pointed nowhere. Fix: use paths relative
to the ORFS `flow/` directory, which is make's working directory.

The working pattern (now emitted by `pdflow.experiments`):
```make
export DESIGN_DIR = ./designs/nangate45/gcd   # ORFS infers this from DESIGN_CONFIG's dir
include ./designs/nangate45/gcd/config.mk     # inherit everything from the stock design
export CORE_UTILIZATION = 60                  # ...then override, AFTER the include
export PLACE_DENSITY    = 0.60
export LEC_CHECK        = 0
```

**Why I did it:**
This is the hinge the entire experiment runner turns on. Validating it with one
cheap `floorplan`-only run (a few seconds) instead of discovering a problem
halfway through a multi-run sweep saved a lot of time.

**What this means:**
`include`-then-override lets each experiment inherit the design's known-good
settings and change only the one or two knobs under study. Overrides must come
*after* the include because the stock config assigns some variables with `=`
(unconditional), which would otherwise clobber ours. `DESIGN_DIR` has to be pinned
explicitly because ORFS normally infers it from the config file's own directory —
and our generated configs deliberately live outside the ORFS tree.

**Decision recorded — how to vary parameters:**
- *Option A:* pass `CORE_UTILIZATION=60` as a `make` command-line variable.
  Works, but leaves no artifact describing what an experiment actually was.
- *Option B (selected):* generate a real `config.mk` per experiment.
- *Why:* the generated file is a self-documenting, diffable record of exactly what
  was run, and it is the same mechanism a real design team uses. It also scales to
  parameters that need more than a scalar.
- *Tradeoff:* an extra bind-mount and a generated-files directory to manage.

**Proof it worked:**
```
$ ... make WORK_HOME=/work FLOW_VARIANT=probe DESIGN_CONFIG=/configs/_probe_util60_dens0p60.mk floorplan
[INFO IFP-0107] Defining die area using utilization: 60.00% and aspect ratio: 1.
[INFO IFP-0104] Effective utilization:                0.634
```
55% (stock) became 60% (override), and the output landed in
`results/orfs/logs/nangate45/gcd/probe/` while the `base/` variant stayed intact —
confirming both override *and* isolation.

---

## Phase 1 Summary

**What works now:**
A complete, reproducible OpenROAD flow for `gcd` on Nangate45 running in Docker,
carrying a gate-level netlist through floorplanning, PDN, global + detailed
placement, timing optimization, CTS, global + detailed routing, parasitic
extraction, STA, and GDSII streamout — in ~86 seconds. Real reports and layout
files land in a deterministic directory on the host. Per-experiment config
override and result isolation are proven.

**What I learned:**
- The shape of a physical-design flow and what each stage consumes/produces.
- That ORFS is driven entirely by Make variables, which makes it very scriptable.
- How to read OpenROAD's logs and reports well enough to find real metrics.
- A concrete lesson in binary portability: containers isolate *software*
  dependencies but not *CPU instruction set* requirements.

**What remains:**
Phase 2 — a Python orchestration layer that expands a parameter matrix into
isolated runs, captures stdout/stderr and runtimes, and supports resuming only
failed or missing experiments.

**Known limitations:**
- `LEC_CHECK=0` is mandatory on this machine (no AVX-512). Logic equivalence
  checking is therefore not performed. Every physical-design stage still runs.
- The flow runs on a Windows→Linux Docker bind mount, so file I/O is slower than
  a native Linux run. Runtime numbers are therefore comparable *between
  experiments on this machine*, but should not be compared against other hosts.
- Only one design (`gcd`) and one platform (`nangate45`) are exercised so far.

---

## Phase 2 — Automated Experiment Runner

### Step 6: Python orchestration layer

**What I did:**
Built the `pdflow` package that turns a parameter matrix into isolated ORFS runs:

| Module | Responsibility |
| --- | --- |
| `config.py` | Typed dataclasses loaded from `configs/flow.yaml`. No path is hardcoded anywhere else. |
| `experiments.py` | Expands the sweep, builds stable experiment ids, generates each `config.mk`. |
| `orfs.py` | Builds and supervises the ORFS command (docker or native), captures stdout/stderr. |
| `runner.py` | Orchestration, `status.json` bookkeeping, resume support. |
| `paths.py` | Resolves ORFS's `logs/reports/results/objects` layout for a variant. |

Ran the matrix: `CORE_UTILIZATION x PLACE_DENSITY` = 6 points, plus a
`stock_defaults` reference run. **7/7 completed to GDSII.**

**Why I did it:**
Comparing physical-design configurations by hand does not scale and is not
reproducible. The runner makes an experiment a declarative statement in YAML
rather than a sequence of remembered commands.

**What this means:**
Each experiment gets its own `FLOW_VARIANT`, which is ORFS's own mechanism for
keeping runs apart, so results never collide. Every run leaves a `status.json`
recording what was run, whether it worked, how long it took, and per-stage
runtimes -- which is what makes "rerun only the failures" possible across
separate invocations.

**Decision recorded — how to isolate experiments:**
- *Option A:* run the flow, then copy results into a per-experiment folder.
  Rejected: racy, and it duplicates gigabytes.
- *Option B (selected):* use ORFS's `FLOW_VARIANT` so the tool writes to the
  right place from the start.
- *Tradeoff:* ties the layout to an ORFS convention; `paths.py` isolates that
  assumption to one file.

**Proof it worked:**
```
util50_dens0p7    success   62.4s   CORE_UTILIZATION=50, PLACE_DENSITY=0.7
util50_dens0p85   success   59.5s   CORE_UTILIZATION=50, PLACE_DENSITY=0.85
util60_dens0p7    success   69.6s   ...
util70_dens0p7    success   80.8s   ...
stock_defaults    success   62.0s   (defaults)
7/7 succeeded
```

---

### Step 7: Bug — `PLACE_DENSITY` was a silent no-op

**What I did:**
The first sweep produced a suspicious result: the `0.7` and `0.85` density
variants had **byte-identical** wirelength and congestion. A parameter that
changes nothing is worse than no parameter at all, so I traced it.

`flow/scripts/util.tcl:184`:
```tcl
proc place_density_with_lb_addon { } {
  if { [env_var_exists_and_non_empty PLACE_DENSITY_LB_ADDON] } {
    ...compute density from the placer's uniform-density lower bound...
  } else {
    set place_density $::env(PLACE_DENSITY)      ;# <- never reached
  }
}
```
The stock gcd config sets `PLACE_DENSITY_LB_ADDON = 0.20`, which my generated
config inherited via `include`. So `PLACE_DENSITY` was never read.

Confirmed from the logs: target density was `0.7060` for *both* util50 variants
and `0.9060` for *both* util70 variants -- tracking utilization, not my setting.

**The fix:** clear `PLACE_DENSITY_LB_ADDON` to an empty string, since the guard
is `env_var_exists_and_non_empty`. Added a `sweep.constants` mechanism so this
applies to every sweep point but *not* to the `stock_defaults` reference run,
which must stay genuinely stock.

**What this means:**
Two ORFS variables control the same thing, and one silently wins. Sweeping a
parameter is not enough -- you have to verify the tool actually consumed it.
This is exactly the class of bug that produces a beautiful chart of meaningless
data.

**Proof it worked:**
```
util50_dens0p7   Placement target density:  0.7000
util50_dens0p85  Placement target density:  0.8500   <- now genuinely different
```

---

### Step 8: Bug — a "forced" rerun was silently reusing stale results

**What I did:**
After fixing Step 7 I reran with `--force`. Each run finished in **~3 seconds**
and reported success, while a real run takes ~70 s. The density in the logs had
not changed either.

Cause: ORFS drives the flow with **Make**, which is incremental. The stage
outputs (`.odb` files) already existed, so make considered the targets up to
date and did essentially nothing. The runner dutifully reported "success" and
recorded a 3-second runtime.

**The fix:** `ExperimentRunner._clean_variant()` now deletes the variant's
`results/`, `logs/`, `reports/` and `objects/` directories before any run it has
decided to perform.

**Why this matters more than it looks:**
Runtime is one of the ranked metrics. Had this gone unnoticed, the "fastest"
configuration would simply have been whichever one make skipped -- a completely
fabricated result produced by real tooling. It also would have reported success
while measuring nothing.

**What this means:**
Incremental builds are a feature for developers and a hazard for experiments.
An experiment must be an *atomic, from-scratch* run or its numbers are not
comparable to any other run.

**Proof it worked:**
Run times went from ~3 s back to 70-83 s, and the density finally moved:
```
util50_dens0p7   0.7000
util50_dens0p85  0.8500
util60_dens0p7   0.7700
util70_dens0p85  0.8700
```

---

### Step 9: Physical finding — OpenROAD clamps an infeasible density

**What I did:**
With density genuinely varying, `util70_dens0p7` and `util70_dens0p85` still
produced identical results. This time the tool said why:

```
[WARNING GPL-0302] Target density 0.7000 is too low for the available free area.
Automatically adjusting to uniform density 0.8700.
```

Both requests were clamped to `0.87`, so they are literally the same placement.

I added a parser for this and now record three metrics per run:
`place_density_requested`, `place_density_effective`, and `place_density_clamped`.

**Why I did it:**
Without the effective value, two identical placements look like two independent
data points, which would quietly overstate how much evidence the comparison rests
on.

**What this means:**
Placement density cannot be set below what the design physically needs -- if the
cells occupy 78% of the core, you cannot ask the placer to spread them to 70%.
The knob is a *request*, and the tool is entitled to overrule it.

**Proof it worked:**
```
util50_dens0p7    req=0.7    eff=0.7    clamped=0
util60_dens0p7    req=0.7    eff=0.77   clamped=1
util70_dens0p85   req=0.85   eff=0.87   clamped=1
```

---

## Phase 2 Summary

**What works now:**
`python scripts/run_experiments.py` expands a YAML matrix into isolated ORFS
runs, generates a per-experiment `config.mk`, captures stdout/stderr, records
success/failure plus total and per-stage runtimes, skips already-completed
experiments by default, and supports `--rerun-failed`, `--force`, `--only` and
`--dry-run`. 7/7 experiments reach GDSII.

**What I learned:**
- ORFS is fully variable-driven, which makes it very scriptable.
- Two tool variables can control one behaviour, with one silently winning.
- Incremental build systems and reproducible experiments are in direct conflict.
- A swept parameter must be verified downstream, not assumed.

**What remains:** metric parsing (Phase 3).

**Known limitations:**
- Experiments run sequentially. gcd is small enough that this is fine; a larger
  design would want a process pool.
- `place_density` is clamped by the tool at high utilization, so some points in
  the matrix collapse onto the same physical result.

---

## Phase 3 — Metrics Collection

### Step 10: Report parsers over real OpenROAD output

**What I did:**
Wrote `pdflow/parsers.py` as a set of **pure functions** (text in, numbers out)
so they can be tested without running a multi-minute flow. They extract **48
distinct metrics** from files OpenROAD actually wrote:

| Source | Metrics |
| --- | --- |
| `reports/6_finish.rpt` | WNS, TNS, worst slack, setup/hold/slew/fanout/cap violations, power (internal, switching, leakage, total), fmax, critical-path delay |
| `logs/5_1_grt.log` | global-route wirelength, routed nets, per-layer congestion table, overflow |
| `logs/5_2_route.log` | detailed-route wirelength, per-layer breakdown, DRC violations, antenna violations |
| `logs/3_3_place_gp.log` | requested vs. effective placement density, clamping flag |
| `logs/6_report.log` | design area, achieved utilization |
| every `logs/*.log` | per-stage elapsed time, CPU time, peak memory |

Two parsing decisions worth calling out:

1. **Take the last match, not the first.** The detailed router reports wirelength
   every iteration (`3679 -> 3631 -> 3619 -> 3625`) and DRC violations every
   iteration (`59 -> 29 -> 20 -> 0`). The intermediate values are progress, not
   results.
2. **Anchor on the trailing number, not the prose.** OpenSTA writes metrics as
   `tns max 0.00` / `setup violation count 0`. Matching the final numeric token
   keeps the parser working if the wording changes between releases.

**Why I did it:**
The requirement is to parse real reports, never to hardcode values. Pure
functions also make Phase 7's tests trivial.

**What this means:**
Missing data is represented as *missing*, never as zero. A WNS of 0.0 means
"timing is met"; an absent WNS means "we do not know". Collapsing those two
would let a run that died in placement outrank one that completed cleanly.

**Proof it worked:**
Parsed from the baseline run's own reports:
```
wns_ns 0.0        tns_ns 0.0            setup_violations 0     hold_violations 0
power_total_w 0.00245                   design_area_um2 683    achieved_utilization_pct 63
detailed_route_wirelength_um 3625       global_route_wirelength_um 6421
congestion_total_usage_pct 21.71        congestion_overflow_total 0
drc_violations 0                        routed_nets 617
runtime_placement_s 9.08                runtime_routing_s 38.04   peak_memory_mb 953.6
```
Cross-checked by hand against the raw report text; `3625` is the last of five
wirelength reports in the log, as intended.

---

## Phase 3 Summary

**What works now:**
`python scripts/collect_metrics.py` parses all completed experiments into
`results/analysis/metrics.json` and `metrics.csv` (7 rows, 48 metrics), flags
incomplete records, and never invents a value.

**What I learned:** how to read OpenROAD/OpenSTA reports; why iterative tools
require last-match parsing; why missing must not equal zero.

**What remains:** the C++ ranking engine (Phase 4).

**Known limitations:**
- Parsers are written against this ORFS version's log format. A future release
  could reword a line; the trailing-number anchoring limits but does not
  eliminate that risk.
- Power is OpenSTA's estimate from parasitics and default switching activity,
  not a real measurement from a workload.

---

## Phase 4 & 5 — C++ Analysis Engines

### Step 11: `pd_analyzer` — normalise, weight, rank

**What I did:**
Built a C++17 static library (`pdo_core`) plus two applications, with no
third-party dependencies:

- `Json.hpp/cpp` — a recursive-descent JSON parser (~300 lines) with a depth cap.
- `Csv.hpp/cpp` — RFC-4180-style reader returning `std::optional<double>`.
- `MetricSpec` — metric groups, weights, direction, and a written rationale per metric.
- `Normalizer` — min-max onto 0..1 where 1 is always "best".
- `Ranker` — weighted sum, competition ranking, per-metric score breakdown.
- `Candidate` / `validateCandidates` — completeness checking.

**Why normalisation is necessary:**
Metrics arrive in incompatible units -- nanoseconds, microns, watts, seconds,
percentages. Summing them raw would let a wirelength of 3600 um swamp a WNS of
0.02 ns regardless of the weights. Normalising first is what makes the weights
mean what they say.

**Default weights** (timing dominates because a chip that misses timing is not
shippable): timing 45%, congestion 20%, wirelength 18%, runtime 12%, PPA 5%.
Configurable via `--weights`.

**Decision recorded — hand-rolled JSON vs. a library:**
- *Options:* vendor nlohmann/json, fetch it at build time, or write one.
- *Selected:* write one.
- *Why:* the project reads two small self-produced files; vendoring would mean a
  checked-in third-party tree (explicitly out of scope) or a network fetch during
  the build. It is also a more honest demonstration of parsing skill.
- *Tradeoff:* ~300 lines to maintain, and no support for exotic JSON. Mitigated
  by 10 unit tests including malformed input and a nesting-depth attack.

**A bug I caught in my own code:** `CsvRow` originally held a raw pointer into
`CsvTable::header_`. C++17 guarantees copy elision only for prvalues, not for
named returns, so a moved table would leave every row pointing at freed memory.
Replaced with a `shared_ptr<const vector<string>>` header; there is now a
regression test that outlives the table on purpose.

**Proof it worked** (real measured data, 7 configurations):
```
rank  configuration     score  WNS(ns)  cong%  WL(um)  time(s)  power(W)  area(um2)
   1  util50_dens0p85  0.9140   0.0000  18.59    3532    75.89  0.002450        683
   2  stock_defaults   0.7903   0.0000  21.71    3625    62.03  0.002450        683
   3  util50_dens0p7   0.7742   0.0000  18.89    3626    71.60  0.002450        685
   ...
   7  util70_dens0p85  0.6465   0.0000  25.87    3602    83.21  0.002440        683

BEST CONFIGURATION: util50_dens0p85
```

**Honest reading of this result:** every configuration met timing with
`WNS = TNS = 0`, so the timing group -- 45% of the weight -- is *degenerate*: all
candidates score 1.0 on it and it cannot discriminate. The ranking is therefore
decided by congestion, wirelength, runtime and PPA. That is a property of `gcd`,
which is tiny and loosely constrained, not a flaw in the engine. `--explain`
prints exactly this, marking degenerate ranges as "identical across candidates
-> no influence".

---

### Step 12: `netlist_analyzer` — the circuit as a graph

**What I did:**
Parsed the gate-level Verilog into a driver->sinks graph and joined it with the
DEF's placement coordinates.

**Data-structure decision:**
Cells and nets live in contiguous `std::vector`s and reference each other by
integer index, not by pointer or name. Name lookup happens once at parse time via
`unordered_map`; everything afterwards is O(1) index access. This is
cache-friendly, trivially copyable, and free of dangling-reference hazards.

**The hard part — pin direction.** A structural netlist lists connections but not
which pins are inputs and which are outputs; that lives in the cell library.
Rather than add a Liberty parser, I used the Nangate45 naming convention
(`Z, ZN, Q, QN, S, CO` are outputs) with one documented exception: on a
multiplexer, `S` is the *select input*, not an adder sum output -- without that,
every MUX select net would look double-driven.

**And then verified it rather than trusting it.** `Netlist::audit()` checks the
invariant that every net has exactly one driver. On the real 569-cell netlist:
`multi-driven 0, undriven 0, unknown-direction pins 0`. If the table were wrong,
this would immediately show up as multi-driven nets.

**Name matching between Verilog and DEF** needed care: Verilog writes an escaped
identifier as `\dpath.a$b[0] ` while DEF writes `dpath.a$b\[0\]`. Stripping every
backslash maps both onto the same key -- **569 of 569 instances matched.**

**Proof it worked** (on the winning configuration's real netlist + DEF):
```
cells 569 | nets 637 | pins 1722 | cell types 31
audit: multi-driven 0, undriven 0, unknown-direction pins 0
fanout: average 1.76, median 1, max 19
  1 -> 384 nets (60.3%)   2 -> 110   3 -> 62   ...  19 -> 1
highest fanout: net75 (19 loads, HPWL 44.36 um)
total HPWL 2996.6 um, average net length 5.31 um
longest net: net71, 16 loads, 45.12 um
densest bin: col 3 row 2, 37 cells = 2.34x the 15.8 average
```

The audit reports 19 "dangling" nets (driven but unread). I checked rather than
assumed: **all 19 are `QN` outputs of `DFF_X1` flip-flops** whose inverted output
the design does not use. That is entirely normal, and the tool correctly
distinguishes it from a genuine error.

---

## Phase 4 & 5 Summary

**What works now:**
`pd_analyzer` loads metrics from JSON or CSV, validates completeness, normalises,
ranks with configurable weights, and explains its reasoning.
`netlist_analyzer` builds the circuit graph, audits it, and reports fanout,
per-net HPWL, long-net candidates and dense regions. Both build warning-free
under `-Wall -Wextra -Wpedantic -Wshadow`, and 4 CTest suites pass.

**What I learned:**
- Why normalisation must precede weighting.
- HPWL as the standard cheap wirelength estimate placers optimise.
- That pin direction is a library property, and how to verify an assumption about
  it instead of trusting it.
- Lifetime hazards around returning containers whose elements point back into them.

**What remains:** visualisation (Phase 6) and the Python test suite (Phase 7).

**Known limitations:**
- The pin-direction table is Nangate45-specific. Another library needs its own
  table (or a Liberty parser). The audit will loudly report if it is wrong.
- Ranking is *relative* to the candidate set; adding a candidate can change every
  score. That is correct for "pick the best of these N", but scores are not
  absolute quality measures.
- With `gcd`, timing is degenerate and does not discriminate between candidates.

---

## Phase 6 — Visualisation

### Step 13: Static dashboard, and fixing a chart that lied

**What I did:**
Built `pdflow/dashboard.py`: three matplotlib plots plus one self-contained HTML
page with the full metric table. No web framework, no JavaScript.

**Decision recorded — how to handle light/dark:**
- *Options:* render one light-mode PNG; render both and switch with
  `prefers-color-scheme`; or build an SVG/JS chart that restyles itself.
- *Selected:* render both PNG sets and switch with `<picture>`.
- *Why:* a PNG cannot restyle itself, and a JS charting layer is exactly the
  "large frontend" this project is supposed to avoid. Rendering twice costs a
  loop.
- *Tradeoff:* six PNGs instead of three.

**Colour choice was computed, not eyeballed.** I used a palette pre-validated for
colour-vision deficiency and ran the validator over the exact six slots the
stacked bar uses, in both modes:
```
[PASS] CVD separation      worst adjacent #eda100 <-> #1baf7a  dE 9.1 (protan)
[PASS] Normal-vision floor worst adjacent #e87ba4 <-> #eda100  dE 19.6
[WARN] Contrast vs surface below 3:1 on light: aqua, yellow, magenta
  -> ALL CHECKS PASS
```
The light-mode contrast warning obliges visible labels or a table view, so the
page always carries the full data table and the charts carry direct labels.

**A chart that was actively misleading, and the fix.**
My first tradeoff chart drew a **line** through utilization vs wirelength. Looking
at the rendered PNG showed the problem immediately: several configurations share
the same achieved utilization (utilization is not the only swept parameter), so
the line doubled back vertically. A line asserts `y = f(x)`; here `x` is not
unique, so the line was claiming a relationship that does not exist. Labels on
every point also overlapped into illegibility.

Fixed by switching to a **scatter** (no connecting line) and labelling only the
extreme values in each panel.

**What this means:**
Chart type is a factual claim about the data, not a style preference. And
rendering a chart is not the same as checking it -- the mistake was only obvious
once I actually looked at the image.

**Proof it worked:**
`results/dashboard/index.html` plus six PNGs. The congestion panel shows a clean
monotonic rise (18.59% -> 21.71% -> 22.46% -> 25.87%) with no misleading
connectors, and the runtime breakdown makes routing's ~55% share obvious at a
glance.

---

## Phase 6 Summary

**What works now:** `python scripts/make_dashboard.py` produces a static HTML
dashboard with a tradeoff chart, a ranking chart, a stage-runtime breakdown, and
the complete metric table, in light and dark. The page also prints the exact
command to open the winning layout in the OpenROAD GUI.

**What I learned:** choosing a chart form is a correctness decision; palette
safety is computable and should be computed; always look at the rendered output.

**What remains:** the Python test suite (Phase 7).

**Known limitations:** plots are static PNGs (no hover/tooltips); the GUI command
needs an X server on Windows/macOS.

---

## Phase 7 — Reliability and Testing

### Step 14: 121 Python tests and 4 C++ suites

**What I did:**
Wrote `tests/` covering the areas that break quietly:

| File | Focus |
| --- | --- |
| `test_parsers.py` | every report format, truncated reports, non-numeric junk, last-match iteration semantics |
| `test_experiments.py` | matrix expansion, id stability, generated-config ordering, malformed YAML |
| `test_config.py` | config validation, ORFS directory layout, variant isolation |
| `test_metrics.py` | completeness validation, partial runs, CSV/JSON export |
| `test_runner.py` | **integration** tests of the full orchestration layer |

The C++ side has 4 CTest suites (`test_json`, `test_csv`, `test_scoring`,
`test_netlist`).

**Decision recorded — integration tests without running OpenROAD:**
- *Options:* run the real flow in CI (~8 minutes per sweep), mock at the
  `subprocess` boundary, or inject a stub invoker.
- *Selected:* inject a `StubInvoker` that fabricates a format-faithful ORFS output
  tree.
- *Why:* it exercises the **real** `ExperimentRunner` -- planning, config
  generation, cleaning, `status.json` persistence, resume, failure handling -- in
  milliseconds. Only the tool launch is replaced.
- *Tradeoff:* it cannot catch a change in OpenROAD's actual log format. Mitigated
  by building the fixtures from real captured output.

**Regression tests for the three bugs that produced wrong-but-confident results:**
- `test_detailed_route_takes_the_final_iteration` — the last-match rule (Step 10)
- `test_a_rerun_cleans_stale_output_first` — the stale-results bug (Step 8)
- `test_constants_apply_to_sweep_but_not_to_extra` — the density no-op (Step 7)
- `test_rows_outlive_the_table_they_came_from` (C++) — the dangling-header bug

**I verified the tests are not passing trivially.** Mutation check: changing the
detailed-route parser to take the *first* iteration instead of the last makes the
suite fail with `assert 59 == 0`, and reverting makes it pass again. A test that
cannot fail is not a test.

**Proof it worked:**
```
$ python -m pytest
121 passed in 3.83s

$ python scripts/build_cpp.py
100% tests passed, 0 tests failed out of 4
```
The C++ also builds warning-free under `-Wall -Wextra -Wpedantic -Wshadow`.

---

## Phase 7 Summary

**What works now:** 121 Python tests and 4 C++ suites, covering report parsing,
malformed input, missing metrics, normalisation, ranking, failed-experiment
handling, and end-to-end orchestration -- all without running OpenROAD.

**What I learned:** how to make integration tests fast by injecting at the tool
boundary; that test suites need their own verification (mutation testing).

**What remains:** nothing structural; the project is complete.

**Known limitations:** tests cannot detect a change in OpenROAD's log format;
there is no coverage measurement.

---

## Phase 8 — Target Clock Period

### Step 15: Make timing actually discriminate

**What I did:**
Added `CLOCK_PERIOD_NS` as a third swept parameter, and with it the ability to
generate a per-experiment SDC.

**Why I did it:**
This was the biggest real weakness in the project. Every configuration was
hitting `WNS = TNS = 0`, so the timing group -- **45% of the ranking weight** --
was degenerate: every candidate scored 1.0 and timing could not separate anyone.
The ranking was really being decided by congestion, wirelength and runtime.
Utilization and density do not stress timing on a design this small; the clock
constraint does.

**What this means:**
Utilization and density are plain ORFS Make variables. The clock period is not --
it lives inside the design's **SDC** (Synopsys Design Constraints), which is Tcl:

```tcl
set clk_period 0.46
```

Everything else in that file (input/output delays, clock latency) is computed
from that variable, so substituting one number rescales the whole constraint set
consistently. An SDC is how you tell the tools "this chip must run at this
speed".

**Decision recorded — how to change the clock period:**
- *Option A:* set `ABC_CLOCK_PERIOD_IN_PS`. Rejected -- it only affects
  synthesis, leaving place-and-route and STA on the old constraint.
- *Option B (selected):* generate a modified copy of the design's SDC and point
  `SDC_FILE` at it.
- *Why:* ORFS derives `clock_period.txt` from `SDC_FILE` and feeds it to ABC
  (`Makefile:257`, `scripts/synth_preamble.tcl:219`), so overriding the SDC
  re-targets **synthesis as well as** place-and-route. One change, consistent
  everywhere.
- *Tradeoff:* the generator has to understand the design's SDC. It requires the
  ORFS `set clk_period` convention and **raises** if that line is absent, rather
  than silently returning the file unchanged -- the Step 7 lesson applied
  deliberately.

`CLOCK_PERIOD_NS` is modelled as a **derived parameter**: it identifies an
experiment and appears in its id, but it is never emitted into `config.mk`
(ORFS would ignore it). The runner translates it into a generated `.sdc` plus
`SDC_FILE`.

**A bug I fixed on the way:** `--dry-run` printed a config *without* `SDC_FILE`,
because derived-parameter resolution happened inside `run_one`. A preview that
differs from what actually runs is worse than no preview, so resolution now takes
a `write_files=False` mode the dry run uses to show the real config with no side
effects.

**Proof it worked** — real sign-off timing, all from `6_finish.rpt`:

| Configuration | clock (ns) | WNS (ns) | TNS (ns) | setup violations |
| --- | ---: | ---: | ---: | ---: |
| stock_defaults | 0.46 | 0.00 | 0.00 | 0 |
| clk0p40 | 0.40 | **-0.03** | **-0.84** | **45** |
| clk0p35 | 0.35 | **-0.07** | **-2.83** | **47** |
| clk0p30 | 0.30 | **-0.13** | **-5.07** | **49** |

Monotonic in the right direction. The ranking spread widened from 0.65–0.91 to
0.40–0.99, and the timing-violating runs now sort to the bottom
(`clk0p40` 0.5919, `clk0p35` 0.4633) instead of being indistinguishable.

The PPA tradeoff also became visible: chasing the tighter clock pushed **power
from 0.00245 W to 0.00422 W** and **area from 683 to 870 um^2**, because the
tools inserted larger cells and more buffers. Nobody asked for that — it fell out
of the measurement.

---

## Phase 9 — Live Execution Progress

### Step 16: Probe progress from the filesystem, not from stdout

**What I did:**
Added `pdflow/progress.py`, which reports which physical-design stage a run is
currently on:

```
✓ Synthesis: Complete  (2.3s)
✓ Floorplanning: Complete  (3.7s)
✓ Placement: Complete  (9.3s)
✓ Clock Tree Synthesis: Complete  (10.9s)
▶ Routing: Running
· Timing Analysis: Pending
```

**Decision recorded — where progress comes from:**
- *Option A:* parse the child process's stdout. Rejected -- it is buffered, it is
  gone if the UI reloads, and it couples the progress model to log wording.
- *Option B (selected):* probe the output directory. ORFS copies a canonical
  artifact at the end of each major stage (`1_synth.odb`, `2_floorplan.odb`,
  `3_place.odb`, `4_cts.odb`, `5_route.odb`, `6_final.gds`) and writes each
  stage's log as it starts. A stage with a log but no artifact is *running*.
- *Why:* it is **stateless**. Any process can read progress at any time,
  including after a browser refresh, with no shared memory or IPC.
- *Tradeoff:* it depends on ORFS's artifact naming, which is isolated to one
  table in `progress.py`.

**What this means:**
An empty artifact does not count as complete -- a file can exist while it is
still being written. And a running stage gets half credit in the progress
fraction, because routing alone is over half the wall-clock time and the bar
would otherwise appear frozen for a minute.

**Proof it worked:**
Polled a real in-flight run and got exactly the output above, with CTS reporting
`10.9s` at the tightened clock versus `2.6s` at the stock clock -- visible
evidence of the constraint biting, from the progress tracker itself.

---

## Phase 10 — Streamlit UI

### Step 17: A small UI over the existing pipeline

**What I did:**
Built `ui/app.py`: three areas (Input, Execution Progress, Results), a
recommendation line, and a comparison table across all previous runs.

**Why I did it:**
Everything the pipeline can do was reachable only from the command line. The UI
makes the tradeoff explorable.

**The most important design constraint: the UI computes nothing.** It calls the
same `pdflow` orchestration and shells out to the **same `pd_analyzer` binary**
the command line uses, then displays the JSON it produced. Re-implementing
scoring in Python would have been easier and would have meant the number on
screen was not provably the number the C++ engine computed.

**Two real problems, and their fixes:**

1. *Threads and session state.* The flow takes 1–3 minutes, so it has to run on a
   background thread or the UI freezes. My first version had the worker write to
   `st.session_state` -- which is bound to Streamlit's script-run context and is
   not safe to touch from a thread that has none. Fixed with a plain `RunHandle`
   object: session state holds the handle, and the worker mutates only that
   object's fields.

2. *Re-ranking on every poll.* The results panel re-collects metrics and launches
   the analyzer container. With a 2-second poll loop that meant a container
   launch every 2 seconds. Fixed with `@st.cache_data` keyed on
   `(experiment_id, finished_at)` for each successful run -- the expensive work
   only redoes itself when a run actually completes, not on every widget
   interaction.

**Netlist upload** uses ORFS's `SYNTH_NETLIST_FILES`, which skips synthesis and
uses the supplied netlist directly. The UI states the real constraints: it must
already be synthesized to Nangate45 cells with a matching top module, and because
synthesis is skipped the clock period then affects place-and-route and STA only.

**Proof it worked:**
The app serves (`/_stcore/health` → `200 ok`) and the full script body executes
cleanly in bare mode (exit 0, no traceback) including the Docker analyzer call.
The analyzer bridge produces, from real data:

> **util50_dens0p85** provides the best overall tradeoff (score 0.9868, +0.0119
> vs util50_dens0p7). It is the best of the 10 configurations on congestion,
> wirelength and area.

Note it names only metrics that actually *differentiated* the candidates -- a
metric everything tied on is scored 1.0 for everyone and would be a false reason.

Also fixed a live deprecation: `use_container_width` was scheduled for removal
after 2025-12-31 and today is past that, so it is now `width="stretch"`.

---

## Phases 8–10 Summary

**What works now:**
Three swept parameters (core utilization, placement density, target clock
period), live per-stage progress, and a Streamlit UI that runs the flow, streams
progress, and shows a ranked comparison across all previous runs. **10
configurations** have completed to GDSII. 159 Python tests and 4 C++ suites pass.

**What I learned:**
- Timing constraints live in the SDC, not the Makefile, and changing one number
  there rescales the whole constraint set.
- Chasing a tighter clock costs power and area -- the PPA tradeoff, measured
  rather than described.
- Filesystem-probed progress is stateless and survives a UI reload.
- Streamlit's session state is not thread-safe; background work needs its own
  object.

**What remains:** nothing structural.

**Known limitations:**
- Netlist upload requires a Nangate45-synthesized netlist with a matching top
  module, and skips synthesis.
- Runs are sequential; the UI runs one flow at a time.
- The clock-period generator requires the ORFS `set clk_period` SDC convention
  (it raises rather than silently no-op if absent).

---

## Phase 11 — Resolving Two Inert Metrics

Two scored metrics were flat at zero across every run, so ~12% of the ranking
weight was doing nothing. They turned out to be two completely different
problems.

### Step 18: Bug — the platform config silently clobbers design overrides

**What I did:**
To create real routing pressure I added `MAX_ROUTING_LAYER=metal4`, taking six
metal layers away from the router. The result was **byte-identical** congestion
to the unrestricted run: `21.71%` usage, `0` overflow, `59.04%` peak layer. The
per-layer table still showed metal5–metal10 with full routing resource.

Identical to the last digit is the signature of a parameter doing nothing --
the same tell as Step 7. So I checked rather than assumed.

**Root cause:**
```
Makefile:89              include $(DESIGN_CONFIG)          <- our generated config
scripts/variables.mk:40  include $(PLATFORM_DIR)/config.mk <- parsed LATER
platforms/nangate45/config.mk:76
                         export MAX_ROUTING_LAYER = metal10   <- unconditional `=`
```
The platform config is included *after* the design config and assigns
unconditionally, so it overwrites the design's value. This is the mirror image of
Step 5: there, overrides had to come *after* the design config's `include`; here,
**no position inside `config.mk` can win at all**, because the clobbering happens
in a file parsed afterwards.

**The fix:** pass every override on the **make command line** as well. GNU Make
gives command-line variable assignments the highest precedence of all -- they
beat unconditional `=` in any makefile. `config.mk` remains the human-readable
record of the experiment; the command line guarantees precedence.

**What this means:**
Make has a precedence ladder, and "later assignment wins" is only true *within*
the same precedence level. Command-line variables sit above everything. When a
build system composes several config files you do not control, writing your
override into one of them is a bet on include order.

**Proof it worked:**
After the fix the same experiment stopped being a no-op and started failing
loudly instead -- `[ERROR ODB-0137] In argument -clock_layers, min routing layer
is greater than max routing layer` -- because nangate45 pins the clock to metal4
and the new ceiling was metal4. A parameter that changes behaviour is a parameter
that is being read. Regression test:
`test_overrides_are_also_passed_on_the_make_command_line`.

---

### Step 19: Hold violations are a gate, not a tradeoff; overflow is design-limited

**`hold_violations` — a modelling error of mine.**
It was scored at 6.75% of total weight. But I had already argued, for
`drc_violations`, that a pass/fail gate does not belong in a tradeoff model:

> "any non-zero value makes a design unmanufacturable -- that is a pass/fail
> gate, not something to trade off against runtime."

A hold violation is *at least* as absolute: data arrives too early and races the
clock, and unlike a setup violation **you cannot fix it by slowing the clock
down**. It breaks the chip at any frequency. Scoring it against wirelength was
inconsistent with my own model.

Moved to `informational`, and the timing group's shares rebalanced onto metrics
that do vary: WNS 0.45, TNS 0.35, setup violations 0.20.

**`congestion_overflow_total` — not a modelling error, a design limit.**
Overflow means routing tiles demanding more tracks than physically exist. gcd has
637 nets in a 35x35 um die with ten metal layers and peaks at ~26% track usage.
It cannot exhaust routing resources. I tried to force it (Step 18) and OpenROAD's
detailed router aborted in `drt::FlexDRWorker::initMazeCost_connFig()` on all
three attempts.

So this one is **left scored and left inert**, documented rather than
engineered around. Reclassifying it would be over-fitting the model to one small
design; on a design that genuinely congests it is a metric you very much want.

**The important correction:** I had said the inert weight meant "12% of the
weight is currently inert" as though it distorted the ranking. It does not. For a
degenerate metric every candidate normalises to 1.0, so it adds the same constant
to every score:

```
score = (S + c) / (W + c)
```
which is monotonic in `S`. **The ordering is unaffected** -- a degenerate metric
can only inflate absolute scores, never reorder candidates.

**Proof it worked:**
Re-ranking after moving `hold_violations` out left the order **identical**
(positions 1–10 unchanged), which is exactly what the algebra predicts. What did
change is the spread: `clk0p30` went from being compressed upward to **0.0800**,
and the range widened from 0.46–0.99 to **0.08–0.99**. Same decision, more
honest presentation.

The consistency test added here also immediately earned its keep: it caught
`configs/weights.json` and the C++ built-in defaults having *already* drifted --
`place_density_effective` existed only in the JSON. Test:
`configs/weights.json matches the built-in defaults`.

---

## Phase 11 Summary

**What works now:** the timing group's weight sits entirely on metrics that vary;
`hold_violations` and `drc_violations` are consistently classified as pass/fail
gates; every override reliably reaches ORFS regardless of include order; and the
two duplicated copies of the scoring model are pinned together by a test.
161 Python tests and 4 C++ suites pass.

**What I learned:**
- Make's precedence ladder, and that "later wins" only holds within a level.
- A degenerate metric cannot change ranking order -- only inflate scores.
- Duplicated configuration drifts silently unless a test forbids it.

**What remains:** exercising `congestion_overflow_total` needs a larger design
(`ibex`, `aes`), not a different parameter.

**Known limitations:**
- Restricting `MAX_ROUTING_LAYER` crashes OpenROAD's detailed router on gcd, so
  that axis is documented and removed rather than shipped.
- `congestion_overflow_total` remains inert on this design.

---

## Closing summary

**End-to-end, verified:**

1. A synthesized gate-level netlist is carried through floorplanning, PDN
   generation, global and detailed placement, timing optimization, CTS, global
   and detailed routing, parasitic extraction, STA, and GDSII streamout by
   OpenROAD -- **7 of 7 configurations reached GDSII.**
2. Python automation runs the matrix in isolated directories, captures
   stdout/stderr, records success/failure and per-stage runtimes, and resumes.
3. **48 distinct metrics** are parsed out of the reports the tools generated.
4. A C++17 engine validates, normalises, weights and ranks the configurations,
   and explains its reasoning.
5. A second C++ engine builds the circuit graph (569 cells, 637 nets), audits it,
   and reports fanout, HPWL and dense regions.
6. A static dashboard visualises the comparison, and a Streamlit UI runs the
   flow interactively with live per-stage progress.
7. 159 Python tests and 4 C++ suites pass.

**10 configurations** have completed to GDSII across three swept parameters
(core utilization, placement density, target clock period).

**The four most valuable things in this journal** are not features -- they are
the defects in Steps 7, 8, 13 and 15, because each produced output that *looked
completely correct*:

- a swept parameter that silently did nothing (Step 7),
- a "successful" rerun that measured nothing and reported a 3-second runtime
  (Step 8),
- a chart that asserted a relationship the data did not contain (Step 13),
- a 45%-weighted metric that could not discriminate at all, so the ranking was
  quietly decided by the other 55% (Step 15).

None would have been caught by the code failing -- every one of them ran cleanly
and produced plausible numbers. All four were caught by checking whether the
*result* made sense.

---
