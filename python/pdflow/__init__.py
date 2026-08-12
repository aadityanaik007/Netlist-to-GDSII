"""pdflow -- Python orchestration for the Netlist-to-GDSII Physical Design Optimizer.

Layers, from bottom to top:

``config``       typed settings loaded from ``configs/*.yaml``
``experiments``  parameter-matrix expansion and ORFS config generation
``orfs``         launching OpenROAD Flow Scripts (docker or native)
``runner``       orchestration, per-run bookkeeping, resume support
``parsers``      pure text -> metric extraction from OpenROAD/OpenSTA reports
``metrics``      collecting parsed metrics into structured CSV/JSON
``dashboard``    plots and a static HTML summary

OpenROAD performs all physical design. This package automates running it,
measuring it, and comparing the results.
"""

from __future__ import annotations

__version__ = "0.1.0"

__all__ = [
    "config",
    "dashboard",
    "experiments",
    "metrics",
    "orfs",
    "parsers",
    "runner",
]
