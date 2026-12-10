import json, sys
d = json.load(open(sys.argv[1])); step = float(sys.argv[2]) if len(sys.argv) > 2 else 5
print("==", d['blocker'], d['settings'])
for t, e in d['events']: print(f"   t={t:6.2f}  {e}")
for r in d['blocker_reads']: print("   blocker read:", r)
print("   final undo files:", d['final_undo_files']); print("   ", d['innodb_status_purge'])
print("      t       hll  queue_head_ms  pk_ms  range_ms  live  undo_MB  upd/s  cons/s  prod/s")
last = -99
for s in d['samples']:
    if s['t'] - last < step - 0.01: continue
    last = s['t']
    print(f"  {s['t']:6.1f} {s['hll']:9d} {s['queue_head_ms']:13.3f} {s['pk_ms']:6.3f} {s['range_ms']:8.3f} {s['queue_live_rows']:5d} {s['undo_bytes']/2**20:8.1f} {s['updates_per_s']:6d} {s['consumed_per_s']:7d} {s['produced_per_s']:7d}")
