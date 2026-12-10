#!/usr/bin/env python3
"""Part 3 charts: true lag (heartbeat) vs Seconds_Behind_Source, from results/repl/*.json.
Writes PNGs to results/charts/. Usage: python3 repl_charts.py   (needs matplotlib)
"""
import json
import os

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

OUT = 'results/charts'


def load(name, t0, t1, step):
    d = json.load(open(f'results/repl/{name}.json'))
    ts, truth, sbs, last = [], [], [], -9
    for s in d['samples']:
        if s['t'] < t0 or s['t'] > t1 or s['t'] - last < step - 0.01:
            continue
        last = s['t']
        ts.append(round(s['t'], 1))
        truth.append(round(s['truth'], 1))
        sbs.append(s['sbs'])  # None while the receiver is reconnecting
    return ts, truth, sbs


def chart(name, t0, t1, step, ymax, title, subtitle, markers, band=None):
    ts, truth, sbs = load(name, t0, t1, step)
    fig, ax = plt.subplots(figsize=(10, 5))
    ax.plot(ts, truth, lw=2.2, label='True lag (heartbeat)')
    ax.step(ts, [float('nan') if v is None else v for v in sbs], where='post', lw=1.8,
            color='grey', label='Seconds_Behind_Source')
    for t, label in markers:
        ax.axvline(t, ls='--', lw=1, color='grey')
        ax.text(t + 0.5, ymax * 0.95, label, fontsize=9, color='dimgray')
    if band:
        b0, b1, label = band
        ax.axvspan(b0, b1, color='grey', alpha=0.15)
        ax.text((b0 + b1) / 2, ymax * 0.12, label, ha='center', fontsize=9, color='dimgray')
    ax.set_xlim(t0, t1)
    ax.set_ylim(0, ymax)
    ax.set_xlabel('Seconds since the run started')
    ax.set_ylabel('Lag (s)')
    ax.grid(alpha=0.3)
    ax.legend(loc='upper left', bbox_to_anchor=(0, 0.9))
    fig.suptitle(title, x=0.02, ha='left', fontsize=12, fontweight='bold')
    ax.set_title(subtitle, loc='left', fontsize=9, color='dimgray')
    fig.tight_layout()
    path = f'{OUT}/{name}.png'
    fig.savefig(path, dpi=150)
    print(path)


os.makedirs(OUT, exist_ok=True)
chart('throttle_light', 0, 45, 0.5, 18,
      'Slow link, light traffic: the replica fell 15 s behind while Seconds_Behind_Source mostly read 0',
      'Sampled every 0.5 s on the replica, MySQL 8.0.46, link throttled to 1.5 KB/s from 5 s to 35 s',
      [(5, 'Throttle on'), (35, 'Throttle off')])
chart('blackhole', 0, 120, 1.0, 100,
      'Silent network drop: Seconds_Behind_Source read 0 for 60 s while the replica fell 59.8 s behind',
      'Sampled each second on the replica, MySQL 8.0.46, replica_net_timeout = 60 s',
      [(5, 'Network drops silently'), (95, 'Network back')],
      band=(65.3, 100.4, 'SBS is NULL: receiver reconnecting'))
