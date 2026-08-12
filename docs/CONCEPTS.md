# Physical design concepts, in plain language

Written for a software engineer new to chip design. Each idea is explained by
analogy first, then precisely. Every number quoted is a real measurement from
this project, not an illustration.

---

## What is a gate-level netlist?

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

## What is floorplanning?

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

## What is placement?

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

## What is CTS (Clock Tree Synthesis)?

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

## What is routing?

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

## What is Static Timing Analysis (STA)?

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

## What are WNS and TNS?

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

This project measured exactly that effect — see the clock-period table below.

## What is congestion?

Each region of the chip has a finite number of **routing tracks** — lanes
available for wires. Congestion is demand versus supply, like traffic.

- **Usage %** — how much of the available track capacity got used.
- **Overflow** — the number of tiles demanding *more* tracks than physically
  exist. Overflow > 0 means the router is being asked for the impossible; it must
  detour wires, which lengthens them, adds delay, and can fail outright.

This project measured **18.59% to 26.43%** usage with **zero overflow** across
all configurations — rising steadily with utilization, exactly as theory predicts.

## What is PPA?

**Power, Performance, Area** — the three axes every chip is judged on.

- **Power** — energy consumed. Splits into *dynamic* (switching, charging wire
  capacitance) and *static/leakage* (burned continuously just by being on).
- **Performance** — maximum clock speed, i.e. timing.
- **Area** — silicon consumed. Smaller means more chips per wafer, so cheaper.

They fight each other. Faster usually means bigger and hotter. Smaller usually
means harder to route, hence slower.

---

## Why do physical-design parameters create tradeoffs?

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

## The clock period is the parameter that really bites

Utilization and density barely move timing on a design this small. Asking for a
**faster clock** does. Every number below is from `6_finish.rpt`:

| Target clock | WNS | TNS | Setup violations | Power | Area | Runtime |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 0.46 ns (stock) | 0.00 | 0.00 | 0 | 0.00245 W | 683 um² | 62 s |
| 0.40 ns | −0.03 | −0.84 | 45 | 0.00344 W | 820 um² | 147 s |
| 0.35 ns | −0.07 | −2.83 | 47 | 0.00422 W | 870 um² | 143 s |
| 0.30 ns | −0.13 | −5.07 | 49 | 0.00523 W | 920 um² | 189 s |

Two things worth noticing, both measured rather than assumed:

- **TNS degrades far faster than WNS.** The worst path only got 0.10 ns worse,
  but the *total* violation grew six-fold — the failure spread across many more
  paths. This is exactly why both metrics are reported.
- **Chasing timing costs power and area.** Power rose 113% and area 35% as the
  tools inserted bigger cells and more buffers to try to make the clock. That is
  the PPA tradeoff, visible in real numbers.

---

## Where these appear in the flow

[`FLOW_STAGES.md`](FLOW_STAGES.md) walks every stage of the OpenROAD flow with
its real inputs, outputs, and the metrics this project extracts from each.
