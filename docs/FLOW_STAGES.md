# Flow stages: what goes in, what comes out

Every stage of the OpenROAD flow, in execution order, with its real inputs,
outputs, and the metrics this project extracts from it.

All stages are performed by **OpenROAD / Yosys / OpenSTA / KLayout**. This
document records what they produce so the parsing layer has a specification to
work against.

Paths below are relative to a variant's directory, where `<V>` is the experiment
id (the ORFS `FLOW_VARIANT`):

```
results/orfs/results/nangate45/gcd/<V>/     .odb .def .v .gds .spef
results/orfs/logs/nangate45/gcd/<V>/        one .log per stage
results/orfs/reports/nangate45/gcd/<V>/     .rpt and .webp images
```

Runtimes are from a real `stock_defaults` run on an Intel i7-1255U with the ORFS
work tree on a Windows→Linux Docker bind mount.

---

## 1. Synthesis — `1_1_yosys_canonicalize`, `1_2_yosys`, `1_synth`

**Tool:** Yosys, then OpenROAD for database creation.

| | |
| --- | --- |
| **In** | `gcd.v` (RTL), `constraint.sdc` (clock definition), Nangate45 Liberty `.lib` |
| **Out** | `1_2_yosys.v` — the **gate-level netlist**; `1_synth.odb`; `1_synth.sdc` |
| **Runtime** | ~1.7 s |

Compiles behavioural RTL into real library cells. This is where the project's
input — a gate-level netlist — comes from.

Key log line:
```
Design area 627 um^2 100% utilization.
```
(100% here means "cells only", before any chip area has been allocated.)

---

## 2a. Floorplanning — `2_1_floorplan`

**Tool:** OpenROAD `initialize_floorplan`.

| | |
| --- | --- |
| **In** | `1_synth.odb`, `CORE_UTILIZATION`, `CORE_ASPECT_RATIO`, `CORE_MARGIN` |
| **Out** | `2_1_floorplan.odb` — die/core area and placement rows defined |
| **Runtime** | ~1.9 s |

**This is where `CORE_UTILIZATION` takes effect.** Log evidence:
```
[INFO IFP-0107] Defining die area using utilization: 55.00% and aspect ratio: 1.
[INFO IFP-0104] Effective utilization:                0.582
```

## 2b. Macro placement — `2_2_floorplan_macro`

No macros in `gcd`, so this is a pass-through. It matters for designs with SRAMs.

## 2c. Tap/well-tie insertion — `2_3_floorplan_tapcell`

Inserts substrate-tie cells the manufacturing process requires at regular
intervals. Adds a little area (627 → 639 um²).

## 2d. Power delivery network — `2_4_floorplan_pdn`

| | |
| --- | --- |
| **In** | `2_3_...odb`, `PDN_TCL` (grid strategy) |
| **Out** | `2_4_floorplan_pdn.odb` — VDD/VSS metal grid |

Builds the power grid. It occupies upper-layer routing resources that signal
routing then cannot use — one reason congestion is not purely about cell density.

---

## 3a. Global placement (pre-IO) — `3_1_place_gp_skip_io`

**Tool:** OpenROAD `global_placement` (RePlAce).

Rough placement used to inform where I/O pins should go.

## 3b. I/O pin placement — `3_2_place_iop`

Assigns the design's 54 top-level ports to positions on the die boundary.

## 3c. Global placement — `3_3_place_gp`

| | |
| --- | --- |
| **In** | `3_2_place_iop.odb`, `PLACE_DENSITY` or `PLACE_DENSITY_LB_ADDON` |
| **Out** | `3_3_place_gp.odb` — every cell has an approximate position |
| **Runtime** | ~2.5 s |

**This is where `PLACE_DENSITY` takes effect** — and where it can be overruled:
```
global_placement -density 0.7 -pad_left 0 -pad_right 0 -routability_driven -timing_driven
[WARNING GPL-0302] Target density 0.7000 is too low for the available free area.
Automatically adjusting to uniform density 0.8700.
[INFO GPL-0023] Placement target density:       0.8700
```

**Metrics parsed:** `place_density_requested`, `place_density_effective`,
`place_density_clamped`.

## 3d. Timing optimization — `3_4_place_resized`

**Tool:** OpenROAD `resizer`.

Resizes gates and inserts buffers to fix timing and electrical violations, using
wire delay estimated from placement (routing does not exist yet).

## 3e. Detailed placement — `3_5_place_dp`

Snaps every cell onto a legal row and site, removing all overlaps.

```
total displacement        165.5 u
original HPWL            3090.8 u
legalized HPWL           3157.5 u
delta HPWL                    2 %
```
Legalisation costs ~2% wirelength — the price of making the placement legal.

---

## 4. Clock Tree Synthesis — `4_1_cts`

**Tool:** OpenROAD `clock_tree_synthesis` (TritonCTS).

| | |
| --- | --- |
| **In** | `3_place.odb` |
| **Out** | `4_1_cts.odb`, `4_cts.sdc` — clock buffer tree inserted |
| **Runtime** | ~2.6 s |

```
[INFO CTS-0018]     Created 5 clock buffers.
[INFO CTS-0012]     Minimum number of buffers in the clock path: 2.
[INFO CTS-0013]     Maximum number of buffers in the clock path: 2.
[INFO CTS-0099]  Sinks 38
[INFO CTS-0101]  Average sink wire length 47.05 um
```
Min depth == max depth == 2 is the balance that keeps clock skew low.

Timing optimization and detailed placement run again afterwards, because the
inserted buffers changed the design.

> **Note:** ORFS would also run logic equivalence checking here. It is disabled
> in this project (`LEC_CHECK=0`) because the bundled `kepler-formal` binary
> requires AVX-512, which this CPU lacks. See BUILD_JOURNAL Step 3.

---

## 5a. Global routing — `5_1_grt`

**Tool:** OpenROAD `global_route` (FastRoute).

| | |
| --- | --- |
| **In** | `4_cts.odb` |
| **Out** | `5_1_grt.odb`, `route.guide` — coarse paths per net |
| **Runtime** | ~5.4 s |

```
[INFO GRT-0096] Final congestion report:
Layer         Resource        Demand        Usage (%)    Max H / Max V / Total Congestion
metal2             935           552           59.04%             0 /  0 /  0
Total             6107          1326           21.71%             0 /  0 /  0
[INFO GRT-0018] Total wirelength: 6421 um
[INFO GRT-0014] Routed nets: 617
```

**Metrics parsed:** `global_route_wirelength_um`, `routed_nets`,
`congestion_total_usage_pct`, `congestion_peak_layer_usage_pct`,
`congestion_overflow_{h,v,total}`, `routing_resource`, `routing_demand`.

This stage also runs post-route timing repair and antenna checks.

## 5b. Detailed routing — `5_2_route`

**Tool:** OpenROAD `detailed_route` (TritonRoute).

| | |
| --- | --- |
| **In** | `5_1_grt.odb`, `route.guide` |
| **Out** | `5_2_route.odb` — exact metal geometry and vias |
| **Runtime** | ~32 s — **the longest stage, ~45–55% of the flow** |

The router iterates until DRC-clean:
```
[INFO DRT-0199]   Number of violations = 59.
[INFO DRT-0199]   Number of violations = 29.
[INFO DRT-0199]   Number of violations = 20.
[INFO DRT-0199]   Number of violations = 0.
```
**Only the last value is the result** — parsers must take the final match.

```
Total wire length = 3625 um.
Total wire length on LAYER metal2 = 1628 um.
Total wire length on LAYER metal3 = 1674 um.
```

**Metrics parsed:** `detailed_route_wirelength_um`, per-layer wirelength,
`drc_violations`, `antenna_{net,pin}_violations`, `routed_layer_count`.

## 5c/6a. Filler insertion — `5_3_fillcell`, `6_1_fill`

Fills gaps between cells with filler cells so the diffusion layers are
continuous, as manufacturing requires. This is why the DEF has **1097
components** while the netlist has **569 instances** — the difference is fillers,
which have no logical function and correctly do not appear in the netlist.

---

## 6b. GDSII streamout — `6_1_merge`

**Tool:** KLayout via `def2stream.py`.

| | |
| --- | --- |
| **In** | `6_final.def`, the library's `.gds`, a KLayout tech file |
| **Out** | **`6_final.gds`** — the manufacturable layout |
| **Runtime** | ~6.9 s |

```
[INFO] All LEF cells have matching GDS/OAS cells
[INFO] No orphan cells in the final layout
```

GDSII is the industry-standard format handed to a foundry: pure geometry, layer
by layer.

---

## 6c. Final reporting — `6_report`

**Tools:** OpenROAD parasitic extraction, then OpenSTA.

| | |
| --- | --- |
| **In** | `6_final.odb` |
| **Out** | `6_final.spef` (parasitics), `6_finish.rpt` (sign-off), `*.webp` images |
| **Runtime** | ~4.9 s |

Extraction computes the resistance and capacitance of every routed wire; STA then
uses those real values rather than estimates. This is the **sign-off** timing
number.

`6_finish.rpt` is `====`-delimited, one section per query:
```
==========================================================================
finish report_wns
--------------------------------------------------------------------------
wns max 0.00
```

**Metrics parsed:** `wns_ns`, `tns_ns`, `worst_slack_ns`, `setup_violations`,
`hold_violations`, `max_{slew,fanout,cap}_violations`, `power_*`, `fmax_mhz`,
`clock_period_min_ns`, `critical_path_*`; plus `design_area_um2` and
`achieved_utilization_pct` from `6_report.log`.

---

## Every stage: runtime and peak memory

Each stage log ends with a machine-readable trailer:

```
Elapsed time: 0:32.15[h:]min:sec. CPU time: user 35.79 sys 14.18 (155%). Peak memory: 976464KB.
```

Parsed into per-stage runtime, CPU time and peak memory, then rolled up by
phase. Real `stock_defaults` run:

| Phase | Runtime | Share |
| --- | --- | --- |
| synthesis | 1.73 s | 2.6% |
| floorplan | 3.63 s | 5.4% |
| placement | 9.08 s | 13.5% |
| CTS | 2.62 s | 3.9% |
| **routing** | **38.04 s** | **56.5%** |
| finish (GDS + STA) | 12.27 s | 18.2% |
| **total (stages)** | **67.37 s** | |

Peak memory across all stages: **953.6 MB**, during detailed routing.

**Takeaway:** routing dominates both runtime and memory. Any effort spent making
the flow faster should start there — which is exactly why congestion (the thing
that makes routing hard) carries a 20% weight in the ranking model.
