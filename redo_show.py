import json, sys
d = json.load(open(sys.argv[1])); step = float(sys.argv[2]) if len(sys.argv) > 2 else 5
print("==", d['capacity'], d.get('cfg')); print("   summary:", d['summary'])
print("      t  commits/s  max_ms  ckpt_age_MB  age_%  dirty   redo_MB/s  flushed/s  wait_free  redo_phys_MB")
last = -99
for s in d['samples']:
    if s['t'] - last < step - 0.01: continue
    last = s['t']
    print(f"  {s['t']:5.1f} {s['commits_per_s']:9d} {str(s['max_commit_ms']):>7} {s['checkpoint_age_mb']:11.2f} {s['age_pct_of_capacity']:6.1f} {s['dirty_pages']:7d} {s['redo_mb_per_s']:9.2f} {s['pages_flushed_per_s']:10d} {s['wait_free']:9d} {s['redo_physical_mb']:10.1f}")
