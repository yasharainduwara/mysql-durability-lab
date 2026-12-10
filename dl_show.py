import json, sys
d = json.load(open(sys.argv[1]))
print("==", d['scenario'], {k: d[k] for k in ('iso', 'same_key', 'where', 'pattern') if k in d}, d.get('server'))
if d['scenario'] == 'check_insert':
    for who, r in d['steps']:
        if r: print(f"  {who}: {r['sql']:<55} -> {'OK' if r['ok'] else 'ERROR %s %s' % (r['errno'], r['err'][:70])}  ({r['secs']} s)")
    for key in ('locks_after_select', 'locks_while_a_waits', 'locks_after_b_insert'):
        print(f"  -- {key}:")
        for l in d[key]: print(f"     {l['session']} {str(l['index']):<8} {l['type']:<6} {l['mode']:<28} {l['status']:<8} {l['data'] or ''}")
    print("  final rows with id 25/27:", d['final_rows'])
elif d['scenario'] == 'range_map':
    print("  update:", d['update']); print("  lock rows held by A:", d['lock_count'])
    for l in d['locks_held']: print(f"     {str(l['index']):<8} {l['type']:<6} {l['mode']:<28} {l['status']:<8} {l['data'] or ''}")
    print("  insert probes (id, k): blocked?")
    for p in d['probes']: print(f"     ({p['id']:>4}, k={p['k']:>3})  {'BLOCKED' if p['blocked'] else 'ok' if p['result']['ok'] else p['result']}")
elif d['scenario'] == 'dup3':
    print("  S1 insert:", d['s1_insert']['ok'])
    for l in d['locks_while_waiting']: print(f"     {l['session']} {str(l['index']):<8} {l['type']:<6} {l['mode']:<28} {l['status']:<8} {l['data'] or ''}")
    print("  S1 rollback; S2 insert:", d['s2_insert']); print("  S3 insert:", d['s3_insert']); print("  final:", d['final'])
else:
    print("  ", {k: d[k] for k in ('stats', 'attempts', 'rows_at_end', 'lock_deadlocks_metric_delta', 'deadlocks_per_10k', 'commits_per_s')})
if d.get('latest_deadlock'): print("  --- LATEST DETECTED DEADLOCK ---\n" + d['latest_deadlock'])
