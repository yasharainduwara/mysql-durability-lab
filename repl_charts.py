#!/usr/bin/env python3
"""Builds the two part-3 chart payloads (true lag vs Seconds_Behind_Source) from results/repl/*.json."""
import json

def rows(f, t0, t1, step):
    d = json.load(open(f'results/repl/{f}.json')); out = []; last = -9
    for s in d['samples']:
        if s['t'] < t0 or s['t'] > t1 or s['t'] - last < step - 0.01:
            continue
        last = s['t']; t = round(s['t'], 1)
        out.append("{t:%s,m:'True lag (heartbeat)',v:%s}" % (t, round(s['truth'], 1)))
        out.append("{t:%s,m:'Seconds_Behind_Source',v:%s}" % (t, 'null' if s['sbs'] is None else s['sbs']))
    return ','.join(out)

def module(slug, data, xmax, ymax, yticks, xticks, title, subtitle, markers, band=None):
    mk = ''.join(
        "<line x1={x(%s)} x2={x(%s)} y1={y0} y2={base} stroke='var(--cds-chart-reference)' strokeDasharray='3 3'/>"
        "<text data-claude-text-id='%s' x={x(%s) %s} y={y0 + 14} %s fill='var(--cds-text-secondary)'>%s</text>"
        % (t, t, lid, t, '- 5' if end else '+ 5', "textAnchor='end'" if end else '', lab)
        for t, lid, lab, end in markers)
    bandsvg = ''
    if band:
        b0, b1, lid, lab, yv = band
        bandsvg = ("<g data-claude-anchor='null-band'><rect x={x(%s)} y={y0} width={x(%s) - x(%s)} height={base - y0} fill='var(--cds-chart-muted)' fillOpacity='0.18'/>"
                   "<text data-claude-text-id='%s' x={(x(%s) + x(%s)) / 2} y={y(%s)} textAnchor='middle' fill='var(--cds-text-secondary)'>%s</text></g>") % (b0, b1, b0, lid, b0, b1, yv, lab)
    js = ("const series = [...new Set(rows.map(r => r.m))]; const left = 56, y0 = 96, base = 330; "
          "const x = t => left + t / %s * (724 - left); const y = v => base - v / %s * (base - y0); "
          "const isSbs = s => s === series.at(1); "
          "const color = s => isSbs(s) ? 'var(--cds-chart-muted)' : 'var(--cds-chart-categorical-1)'; "
          "const pts = s => rows.filter(r => r.m === s).sort((a, b) => a.t - b.t); "
          "const segs = s => { const out = []; let cur = []; pts(s).forEach(r => { if (r.v === null) { if (cur.length) out.push(cur); cur = []; } else { cur.push(r); } }); if (cur.length) out.push(cur); return out; }; "
          "const line = seg => seg.map((r, k) => `${k === 0 ? 'M' : 'L'}${x(r.t)} ${y(r.v)}`).join(' '); "
          "const step = seg => seg.map((r, k) => k === 0 ? `M${x(r.t)} ${y(r.v)}` : `H${x(r.t)} V${y(r.v)}`).join(' '); ") % (xmax, ymax)
    svg = ("<svg viewBox='0 0 760 380' role='img' aria-label='%s' fontSize='12'>"
           "<text data-claude-text-id='title' x='0' y='22' fontSize='16' fontWeight='600' fill='var(--cds-text-primary)'>%s</text>"
           "<text data-claude-text-id='subtitle' x='0' y='42' fill='var(--cds-text-secondary)'>%s</text>"
           "<g data-claude-anchor='legend'>{series.map((s, k) => <g key={s}><line x1={left + k * 230} x2={left + k * 230 + 26} y1='64' y2='64' stroke={color(s)} strokeWidth='2.5'/><text x={left + k * 230 + 34} y='68' fill='var(--cds-text-primary)'>{s}</text></g>)}</g>"
           "<g data-claude-anchor='y-axis'>{[%s].map(v => <g key={v}><line x1={left} x2='724' y1={y(v)} y2={y(v)} stroke='var(--cds-chart-grid)'/><text x={left - 8} y={y(v) + 4} textAnchor='end' fill='var(--cds-text-secondary)'>{`${v} s`}</text></g>)}</g>"
           "<g data-claude-anchor='x-axis'>{[%s].map(t => <text key={t} x={x(t)} y={base + 18} textAnchor='middle' fill='var(--cds-text-secondary)'>{`${t} s`}</text>)}<text data-claude-text-id='x-label' x='390' y={base + 38} textAnchor='middle' fill='var(--cds-text-secondary)'>Seconds since the run started</text></g>"
           "%s<g data-claude-anchor='markers'>%s</g>"
           "{[series.at(1), series.at(0)].map(s => <g key={s} data-claude-anchor={`series-${isSbs(s) ? 'sbs' : 'heartbeat'}`}>{segs(s).map((seg, k) => <path key={k} d={isSbs(s) ? step(seg) : line(seg)} fill='none' stroke={color(s)} strokeWidth={isSbs(s) ? 2 : 2.5}/>)}{pts(s).filter(r => r.v !== null).map(r => <circle key={r.t} cx={x(r.t)} cy={y(r.v)} r='2.5' fill='transparent' {...datum(r, 'v')}><title>{`${r.m} at ${r.t} s: ${r.v} s`}</title></circle>)}</g>)}"
           "</svg>") % (title, title, subtitle, yticks, xticks, bandsvg, mk)
    return ("export default () => <claude.Visualize data-claude-component='%s' sources={{rows:{kind:'data', data:[%s]}}}>"
            "{({rows, datum}) => { %s return %s; }}</claude.Visualize>;") % (slug, data, js, svg)

def batch(code, lid, pend, cap):
    return [{"$lid": lid, "verb": "create", "object": "node", "engine": "widget",
             "payload": {"parent": {"object": "file", "id": "9114618c-97fe"}, "code": code}},
            {"verb": "update", "ref": {"object": "node", "id": "069bbbc2-4133"}, "engine": "prose",
             "payload": {"ops": [{"op": "replace", "target": {"kind": "blocks", "ids": [pend]},
                                  "with": {"as": "markdown", "blocks": {"chart": {"type": "embed", "ref": "node/$lid:" + lid, "caption": cap}},
                                           "from": {"kind": "inline", "content": "<?claude block chart?>"}}}]}}]

c1 = module('sbs-slow-link-light-traffic', rows('throttle_light', 0, 45, 0.5), 45, 18, '0, 5, 10, 15',
            '0, 5, 10, 15, 20, 25, 30, 35, 40, 45',
            'Slow link, light traffic: the replica fell 15 s behind while Seconds_Behind_Source mostly read 0',
            'Sampled every 0.5 s on the replica, MySQL 8.0.46, link throttled to 1.5 KB/s from 5 s to 35 s',
            [(5, 'm-throttle', 'Throttle on', False), (35, 'm-normal', 'Throttle off', True)])
c2 = module('sbs-silent-drop', rows('blackhole', 0, 120, 1.0), 120, 100, '0, 25, 50, 75, 100',
            '0, 20, 40, 60, 80, 100, 120',
            'Silent network drop: Seconds_Behind_Source read 0 for 60 s while the replica fell 59.8 s behind',
            'Sampled each second on the replica, MySQL 8.0.46, replica_net_timeout = 60 s',
            [(5, 'm-drop', 'Network drops silently', False), (95, 'm-restore', 'Network back', True)],
            (65.3, 100.4, 'null-band', 'SBS is NULL: receiver reconnecting', 12))
json.dump(batch(c1, 'w1', 'mef7bqrjb4x.5446', 'Lab run throttle_light from repl_lab.py (--load-rps 0.001 --rate 1500) · MySQL 8.0.46 · 0.5 s samples'),
          open('/tmp/b1.json', 'w'), ensure_ascii=False)
json.dump(batch(c2, 'w2', 'mef7bqrjb4x.6518', 'Lab run blackhole from repl_lab.py (--hole 90) · MySQL 8.0.46 · 1 s samples'),
          open('/tmp/b2.json', 'w'), ensure_ascii=False)
