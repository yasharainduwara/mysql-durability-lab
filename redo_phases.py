#!/usr/bin/env python3
"""Print crash-recovery phase timings from a mysqld error log written with --log-error-verbosity=3 (part 6)."""
import re, sys
from datetime import datetime
lines = open(sys.argv[1]).read().splitlines()
ts = lambda l: datetime.fromisoformat(l.split()[0].rstrip('Z'))
# find the last startup that did crash recovery
idx = [i for i, l in enumerate(lines) if "Starting crash recovery" in l]
if not idx: sys.exit("no crash recovery in log")
i = idx[-1]
start = max(j for j in range(i) if "starting as process" in lines[j])
def first(pat, frm):
    for j in range(frm, len(lines)):
        if re.search(pat, lines[j]): return j
scans = [j for j in range(i, len(lines)) if "scanned up to" in lines[j]]
scans = [j for j in scans if j < first("ready for connections", i)]
ab = first("Applying a batch", i); ac = first("Apply batch completed", i)
ie = first("InnoDB initialization has ended", i); rd = first("ready for connections", i)
lsn = lambda j: int(re.search(r"(\d+)\s*$", lines[j]).group(1))
ck = int(re.search(r"checkpoint_lsn = (\d+)", lines[first("Starting to parse redo log", i)]).group(1))
recs = re.search(r"batch of (\d+) redo", lines[ab]).group(1)
d = lambda a, b: round((ts(lines[b]) - ts(lines[a])).total_seconds(), 2)
print(f"redo scanned: {(lsn(scans[-1]) - ck) / 2**20:.0f} MB | records applied: {recs}")
print(f"process start -> crash recovery start : {d(start, i)} s")
print(f"scan                                   : {d(i, scans[-1])} s")
print(f"apply batch                            : {d(ab, ac)} s")
print(f"apply done -> InnoDB init ended        : {d(ac, ie)} s")
print(f"InnoDB init ended -> ready             : {d(ie, rd)} s")
print(f"TOTAL process start -> ready           : {d(start, rd)} s")
