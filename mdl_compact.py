import json, sys
for f in sys.argv[1:]:
    d = json.load(open(f)); b = d['buckets']
    active=[x for x in b if x['t']>=2.5]
    zero=[x['t'] for x in active if x['completed']==0]
    print(f"== {d['scenario']}: {d['ddl']}")
    for t, e in d['events']: print(f"   t={t:6.2f}  {e}")
    print(f"   ALTER: {d['ddl_result']}  | max reader latency {d['max_latency_s']} s | zero-throughput window: {(min(zero), max(zero)+0.5) if zero else None} ({len(zero)*0.5}s)"
          f" | peak waiting_mdl {max([x['waiting_mdl'] or 0 for x in b])} | peak threads_connected {max([x['threads_connected'] or 0 for x in b])} | conn errors {d['total_errors']} {d['error_kinds'][:2]}")
