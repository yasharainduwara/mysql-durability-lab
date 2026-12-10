#!/usr/bin/env python3
"""Builds the part-4 chart module (history list + queue next-job latency, blocked vs control) from results/hll."""
import json
W = 4.0
def windows(f, label):
    d = json.load(open(f'results/hll/{f}.json')); out = []
    t = 0.0
    while t < 220:
        w = [s for s in d['samples'] if t <= s['t'] < t + W]
        if w:
            out.append("{t:%g,run:'%s',hll:%d,qms:%.3f}" % (t + W / 2, label, round(sum(s['hll'] for s in w) / len(w)),
                                                         sum(s['queue_head_ms'] for s in w) / len(w)))
        t += W
    return out
rows = windows('rr', 'Idle REPEATABLE READ snapshot, 20 s to 140 s') + windows('none', 'Control: no open transaction')
code = ("export default () => <claude.Visualize data-claude-component='hll-and-queue-latency' sources={{rows:{kind:'data', data:[" + ",".join(rows) + "]}}}>"
 "{({rows, datum}) => { const runs = [...new Set(rows.map(r => r.run))]; const left = 70, right = 724; "
 "const x = t => left + t / 220 * (right - left); "
 "const p1top = 104, p1base = 280, p2top = 330, p2base = 470; "
 "const y1 = v => p1base - v / 200000 * (p1base - p1top); const y2 = v => p2base - v / 3 * (p2base - p2top); "
 "const color = s => s === runs.at(0) ? 'var(--cds-chart-categorical-1)' : 'var(--cds-chart-muted)'; "
 "const pts = s => rows.filter(r => r.run === s).sort((a, b) => a.t - b.t); "
 "const path = (s, f) => pts(s).map((r, k) => `${k === 0 ? 'M' : 'L'}${x(r.t)} ${f(r)}`).join(' '); "
 "const peak = Math.max(...pts(runs.at(0)).map(r => r.hll)); "
 "return <svg viewBox='0 0 760 530' role='img' aria-label='One idle snapshot grew the history list to 178,000 and made the queue next-job query 14 times slower' fontSize='12'>"
 "<text data-claude-text-id='title' x='0' y='22' fontSize='16' fontWeight='600' fill='var(--cds-text-primary)'>One idle snapshot: the history list climbed for 2 minutes, and the job queue slowed with it</text>"
 "<text data-claude-text-id='subtitle' x='0' y='42' fill='var(--cds-text-secondary)'>MySQL 8.0.46, 4-second averages of 0.5 s samples; purge cleared the backlog within 1.5 s of the COMMIT</text>"
 "<g data-claude-anchor='legend'>{runs.map((s, k) => <g key={s}><line x1={left + k * 330} x2={left + k * 330 + 26} y1='66' y2='66' stroke={color(s)} strokeWidth='2.5'/><text x={left + k * 330 + 34} y='70' fill='var(--cds-text-primary)'>{s}</text></g>)}</g>"
 "<g data-claude-anchor='window'><rect x={x(20)} y={p1top} width={x(140) - x(20)} height={p2base - p1top} fill='var(--cds-chart-muted)' fillOpacity='0.12'/><text data-claude-text-id='window-label' x={x(80)} y={p1top + 14} textAnchor='middle' fill='var(--cds-text-secondary)'>Transaction open (BEGIN; SELECT ...; idle)</text><text data-claude-text-id='commit-label' x={x(140) + 5} y={p1top + 14} fill='var(--cds-text-secondary)'>COMMIT</text></g>"
 "<g data-claude-anchor='panel-hll'><text data-claude-text-id='p1-label' x='0' y={p1top - 10} fill='var(--cds-text-primary)' fontWeight='600'>History list length</text>"
 "{[0, 50000, 100000, 150000, 200000].map(v => <g key={v}><line x1={left} x2={right} y1={y1(v)} y2={y1(v)} stroke='var(--cds-chart-grid)'/><text x={left - 8} y={y1(v) + 4} textAnchor='end' fill='var(--cds-text-secondary)'>{v === 0 ? '0' : `${v / 1000}k`}</text></g>)}"
 "{runs.map(s => <g key={s} data-claude-anchor={`hll-${runs.indexOf(s)}`}><path d={path(s, r => y1(r.hll))} fill='none' stroke={color(s)} strokeWidth='2.5'/>{pts(s).map(r => <circle key={r.t} cx={x(r.t)} cy={y1(r.hll)} r='3' fill='transparent' {...datum(r, 'hll')}><title>{`${r.run}, ${r.t} s: history list ${r.hll.toLocaleString('en-US')}`}</title></circle>)}</g>)}"
 "<text x={x(132) - 6} y={y1(peak) - 8} textAnchor='end' fill='var(--cds-text-primary)'>{`${peak.toLocaleString('en-US')} (4 s average)`}</text></g>"
 "<g data-claude-anchor='panel-queue'><text data-claude-text-id='p2-label' x='0' y={p2top - 10} fill='var(--cds-text-primary)' fontWeight='600'>Queue next-job query (SELECT id FROM queue ORDER BY id LIMIT 1), ms</text>"
 "{[0, 1, 2, 3].map(v => <g key={v}><line x1={left} x2={right} y1={y2(v)} y2={y2(v)} stroke='var(--cds-chart-grid)'/><text x={left - 8} y={y2(v) + 4} textAnchor='end' fill='var(--cds-text-secondary)'>{`${v} ms`}</text></g>)}"
 "{runs.map(s => <g key={s} data-claude-anchor={`queue-${runs.indexOf(s)}`}><path d={path(s, r => y2(r.qms))} fill='none' stroke={color(s)} strokeWidth='2.5'/>{pts(s).map(r => <circle key={r.t} cx={x(r.t)} cy={y2(r.qms)} r='3' fill='transparent' {...datum(r, 'qms')}><title>{`${r.run}, ${r.t} s: ${r.qms} ms`}</title></circle>)}</g>)}</g>"
 "<g data-claude-anchor='x-axis'>{[0, 20, 40, 60, 80, 100, 120, 140, 160, 180, 200, 220].map(t => <text key={t} x={x(t)} y={p2base + 18} textAnchor='middle' fill='var(--cds-text-secondary)'>{`${t} s`}</text>)}"
 "<text data-claude-text-id='x-label' x='397' y={p2base + 38} textAnchor='middle' fill='var(--cds-text-secondary)'>Seconds since the run started</text></g>"
 "</svg>; }}</claude.Visualize>;")
open('/tmp/hll_code.txt', 'w').write(code)
print(len(code))
