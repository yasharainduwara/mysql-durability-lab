#!/usr/bin/env bash
# Run on each node at the end. Bundles the evidence logs so you can copy them to your laptop / GitHub.
source "$(dirname "$0")/common.sh"
OUT=/root/mysql-lab-evidence-$(hostname)-$(date +%Y%m%d).tar.gz
tar -czf "$OUT" -C "$(dirname "$EVIDENCE_DIR")" "$(basename "$EVIDENCE_DIR")"
ls -lh "$OUT"; tar -tzf "$OUT"
