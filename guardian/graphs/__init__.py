"""The graphs. `monitor` reads and proposes, `proposal` runs P1-P13 to the gate and beyond.

`cleanup` (C1-C10) and `finish` (A4) are still at their flat 2b paths and move here at I9
and I10 (D-I1-02, D-I1-06). No re-exports: these modules were RENAMED by the restructure
(monitor_graph -> graphs.monitor), so call sites were updated rather than shimmed.
"""
