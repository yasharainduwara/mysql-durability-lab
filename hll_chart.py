#!/usr/bin/env python3
"""Part 4 chart: history list length and queue next-job latency, idle snapshot vs control.
Reads results/hll/{rr,none}.json, writes results/charts/hll.png. Usage: python3 hll_chart.py   (needs matplotlib)
"""
import json
import os

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

W = 4.0  # seconds per averaging window


def windows(name):
    d = json.load(open(f'results/hll/{name}.json'))
    ts, hll, qms, t = [], [], [], 0.0
    while t < 220:
        w = [s for s in d['samples'] if t <= s['t'] < t + W]
        if w:
            ts.append(t + W / 2)
            hll.append(sum(s['hll'] for s in w) / len(w))
            qms.append(sum(s['queue_head_ms'] for s in w) / len(w))
        t += W
    return ts, hll, qms


runs = [('rr', 'Idle REPEATABLE READ snapshot, 20 s to 140 s'), ('none', 'Control: no open transaction')]
fig, (top, bottom) = plt.subplots(2, 1, figsize=(10, 7), sharex=True)
for name, label in runs:
    ts, hll, qms = windows(name)
    top.plot(ts, hll, lw=2.2, label=label)
    bottom.plot(ts, qms, lw=2.2, label=label)
for ax in (top, bottom):
    ax.axvspan(20, 140, color='grey', alpha=0.12)
    ax.axvline(140, ls='--', lw=1, color='grey')
    ax.grid(alpha=0.3)
top.text(80, top.get_ylim()[1] * 0.92, 'Transaction open (BEGIN; SELECT ...; idle)', ha='center', fontsize=9, color='dimgray')
top.text(141, top.get_ylim()[1] * 0.92, 'COMMIT', fontsize=9, color='dimgray')
top.set_ylabel('History list length')
top.legend(loc='upper left', bbox_to_anchor=(0, 0.85))
bottom.set_ylabel('Queue next-job query (ms)')
bottom.set_xlabel('Seconds since the run started')
bottom.set_xlim(0, 220)
fig.suptitle('One idle snapshot: the history list climbed for 2 minutes, and the job queue slowed with it',
             x=0.02, ha='left', fontsize=12, fontweight='bold')
top.set_title('MySQL 8.0.46, 4-second averages of 0.5 s samples; purge cleared the backlog within 1.5 s of the COMMIT',
              loc='left', fontsize=9, color='dimgray')
fig.tight_layout()
os.makedirs('results/charts', exist_ok=True)
fig.savefig('results/charts/hll.png', dpi=150)
print('results/charts/hll.png')
