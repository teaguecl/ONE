#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 1999-2026 Chris Teague
# Part of ONE, a NES emulator: GPL, version 2 or later (see LICENSE).
"""Run src/mappers/mapper_rambo1.c (through harness.c) and the Verilog model of the RAMBO-1 die on the same bus
stimulus, and compare the pins cycle by cycle: /IRQ, PRG bank, CHR bank and CIRAM A10.

  compare.py [--seeds N] [--n COUNT] [--keep] [HANDOFF_DIR]

HANDOFF_DIR is the research repository (default: $RAMBO_HANDOFF or ~/develop/rambo/software/handoff); it holds the netlist
(hdl/) and the stimulus generators of tools/netlist/simcompare.py, which are used as they are. Needs iverilog and a C
compiler. Exit status 77 (ctest: skipped) when they are not there. The mapper is run twice per stimulus: with every A12 edge
delivered in its cycle, and as PPU catch-up does it (edges held back; harness.c). The netlist is the die schematic read by
the collaborators ([S] in the research): where it and a measurement disagree, the measurement wins; a difference here means
look at both."""
import argparse, os, random, shutil, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
DEFINES = ("LATCH_ACTIVE_LOW", "CNT_LD_ACTIVE_HIGH", "CNT_NEGEDGE")  # the cell choices simcompare.py selected


def skip(why):
    print("rambo1_netlist: skipped:", why)
    sys.exit(77)


def build_harness(wd):
    cc = shutil.which("cc") or shutil.which("gcc") or shutil.which("clang")
    if not cc:
        skip("no C compiler")
    exe = os.path.join(wd, "rambo1_harness")
    cmd = [cc, "-O2", "-g", "-Wall", "-Wextra", "-I", os.path.join(ROOT, "src"), "-I", os.path.join(ROOT, "src", "mappers"),
           "-I", os.path.join(ROOT, "third_party"), "-o", exe, os.path.join(HERE, "harness.c"),
           os.path.join(ROOT, "src", "mappers", "mapper_rambo1.c")]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode:
        print(res.stderr)
        sys.exit("rambo1_netlist: the harness does not build")
    return exe


def run_harness(exe, text, lazy_seed=None):
    cmd = [exe] + (["-l", str(lazy_seed)] if lazy_seed is not None else [])
    out = subprocess.run(cmd, input=text, capture_output=True, text=True, check=True).stdout.split("\n")
    res = []
    for ln in out:
        f = ln.split()
        if len(f) == 4:
            res.append((int(f[0]), int(f[1], 16), int(f[2], 16), int(f[3])))
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=6)
    ap.add_argument("--n", type=int, default=60)
    ap.add_argument("--keep", action="store_true", help="keep the failing stimulus files in the current directory")
    ap.add_argument("handoff", nargs="?", default=os.environ.get("RAMBO_HANDOFF", os.path.expanduser("~/develop/rambo/software/handoff")))
    a = ap.parse_args()
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        skip("iverilog is not installed")
    tools = os.path.join(a.handoff, "tools", "netlist")
    if not os.path.exists(os.path.join(tools, "simcompare.py")) or not os.path.exists(os.path.join(a.handoff, "hdl", "rambo1_die.v")):
        skip("the research repository is not at " + a.handoff)
    sys.path.insert(0, tools)
    sys.path.insert(0, os.path.join(a.handoff, "reference"))
    import simcompare as sc  # the research repo's generators and netlist runner (its ROOT is its own)

    def phase_latch_cpu(s, rnd, n):
        """CPU mode: $C000 written around the first and later expiries (F-091 to F-094). /IRQ is sticky, so every step
        releases it ($E000) and enables again ($E001): the next expiry then shows."""
        for _ in range(n):
            L = rnd.choice([0, 1, 2, 3, 5, 9])
            s.W(0xE000, 0); s.W(0xC000, L); s.W(0xC001, 1); s.W(0xE001, 0)
            s.idle(max(0, 4 * (L + 1) + 2 + rnd.randrange(-3, 9) - 4))
            for _ in range(rnd.randrange(2, 6)):
                s.idle(rnd.randrange(0, 5))
                s.W(0xC000, rnd.choice([0, 0, 1, 2, 3, 5, 9, 255]))
                s.idle(rnd.randrange(0, 12))
                s.W(0xE000, 0); s.W(0xE001, 0)
                s.idle(rnd.choice([0, 3, 8, 20, 40]))

    def phase_latch_a12(s, rnd, n):
        """A12 mode: $C000 and $C001 written around the counted pulses (F-092); /IRQ released and enabled again as above."""
        s.idle(40)
        for _ in range(n):
            s.W(0xE000, 0); s.W(0xC000, rnd.choice([0, 1, 2, 4])); s.W(0xC001, 0); s.W(0xE001, 0)
            for _ in range(rnd.randrange(2, 8)):
                s.idle(rnd.randrange(1, 3), a12=1)
                s.idle(rnd.choice([3, 17, 18, 20]), a12=0)
                if rnd.random() < 0.5:
                    s.W(0xC000, rnd.choice([0, 1, 2, 3, 6]), a12=rnd.randrange(2))
                    s.idle(rnd.randrange(0, 3), a12=rnd.randrange(2))
                if rnd.random() < 0.4:
                    s.W(0xE000, 0); s.W(0xE001, 0)
            s.idle(rnd.choice([5, 20]))

    phases = [("bank", sc.phase_bank), ("cpu", sc.phase_cpu), ("a12", sc.phase_a12), ("fuzz", sc.phase_fuzz),
              ("latch_cpu", phase_latch_cpu), ("latch_a12", phase_latch_a12), ("fuzz_long", lambda s, r, n: sc.phase_fuzz(s, r, n * 10))]
    bad_total = 0
    with tempfile.TemporaryDirectory() as wd:
        exe = build_harness(wd)
        for seed in range(1, a.seeds + 1):
            for name, fn in phases:
                rnd = random.Random(seed * 1000 + len(name))
                s = sc.Stim(); sc.init_all(s, rnd); skip_n = len(s.lines)
                fn(s, rnd, a.n)
                sim = sc.run_sim(s.lines, s.text(), list(DEFINES), wd)
                for mode, lazy in (("eager", None), ("catch-up", seed)):
                    mod = run_harness(exe, s.text(), lazy)
                    n = min(len(sim), len(mod))
                    diffs = [i for i in range(skip_n, n) if sim[i][:4] != mod[i][:4]]
                    if n != len(s.lines):
                        print(f"  seed {seed} {name} {mode}: {len(sim)} netlist and {len(mod)} model lines for {len(s.lines)} cycles")
                        bad_total += 1
                    if diffs:
                        bad_total += 1
                        i = diffs[0]
                        print(f"seed {seed} phase {name} ({mode}): {len(diffs)} of {n - skip_n} cycles differ; first at cycle {i}: "
                              f"stimulus {s.lines[i]}, netlist (irq_n prg chr ciram) {sim[i][:4]}, model {mod[i]}")
                        if a.keep:
                            open(f"rambo1_netlist_{name}_{seed}.txt", "w").write(s.text())
        print("rambo1_netlist:", "FAILED, %d runs differ" % bad_total if bad_total else
              "OK: %d seeds x %d phases x 2 modes, no difference" % (a.seeds, len(phases)))
    sys.exit(1 if bad_total else 0)


main()
