#!/bin/zsh
# Same pipeline as run_one.sh, on the Opus copy of the root (model claude-opus-5-5).
L=$1
cd /path/to/AVM
set -a; . ./.env; set +a
R=synthetic20/root_opus
O=synthetic20/runs_opus/$L
mkdir -p $O
.venv/bin/avm --data-root $R prepare-loan syn_$L $L --as-of 2026-09-30 > $O/prepare.out 2>&1; echo "prepare exit $?" >> $O/prepare.out
.venv/bin/avm --data-root $R value-loan syn_$L $L --as-of 2026-09-30 --out $O/value > $O/value.out 2>&1; echo "value exit $?" >> $O/value.out
echo "$L done"
