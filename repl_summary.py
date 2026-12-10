import json, sys
d = json.load(open(sys.argv[1])); step = float(sys.argv[2]) if len(sys.argv) > 2 else 1.0
print("==", d['scenario'], d['settings'])
for t, e in d['events']: print(f"   t={t:6.2f}  {e}")
print("     t    SBS   truth  recv_age  appl_age  since_hb  IO   SQL  proxy      io_state")
last = -99
f = lambda v: "None" if v is None else f"{v:7.2f}"
for s in d['samples']:
    if s['t'] - last < step - 0.01: continue
    last = s['t']
    print(f"  {s['t']:5.1f} {str(s['sbs']):>6} {f(s['truth'])} {f(s['received_age'])} {f(s['applied_age'])} {f(s['since_source_heartbeat'])}  {s['io'][:3]:4} {s['sql'][:3]:4} {s['proxy_mode']:9}  {s['io_state'][:40]}")
