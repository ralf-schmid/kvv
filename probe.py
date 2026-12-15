#!/usr/bin/env python3
"""Einmaliger Livetest: ein Abruf, zeigt die geparsten Schienenfahrten und unbekannte Status-Werte."""
import json
import time

import collector as col
import common as c

status, body, ms = col.fetch(col.build_url())
j = json.loads(body.decode("utf-8", "replace"))
obs, notices, statuses = c.parse_departures(j, int(time.time()))
print(f"HTTP {status}, {ms} ms, {len(obs)} Schienenfahrten, {len(notices)} Hinweise")
for o in obs[:12]:
    soll = time.strftime("%H:%M", time.localtime(o["soll"]))
    print(f"{soll}  {o['line']:<6} {c.richtung_label(o['dirc']):<28} Zug {o['train_num']}  Delay {o['delay_min']}  Status {o['status']}  Ausfall={o['cancelled']}")
print("Status-Werte:", sorted({str(s[0]) for s in statuses}))
