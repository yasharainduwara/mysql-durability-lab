import json, sys
d = json.load(open(sys.argv[1]))
print(f"== {d['scenario']}: {d['ddl']}  readers={d['readers']} hold={d['hold']}s")
for t, e in d['events']: print(f"  t={t:6.2f}  {e}")
print("  ddl_result:", d['ddl_result'], " max reader latency:", d['max_latency_s'], "s  conn errors:", d['total_errors'], d['error_kinds'])
print("    t   done  worst_s  wait_mdl  threads_conn  conn_err")
for b in d['buckets']:
    print(f"  {b['t']:4.1f} {b['completed']:6d} {b['worst_latency_s']:8.3f} {str(b['waiting_mdl']):>8} {str(b['threads_connected']):>12} {b['conn_errors']:8d}")
if d['snapshot']:
    print("  --- snapshot mid-freeze ---")
    for k, v in d['snapshot'].items(): print(f"  {k}: {v}")
