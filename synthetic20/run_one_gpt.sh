#!/bin/zsh
# Same pipeline as run_one.sh, on the GPT copy of the root (model gpt-6.1-sol).
L=$1
cd /path/to/AVM
set -a; . ./.env; set +a
R=synthetic20/root_gpt
O=synthetic20/runs_gpt/$L
mkdir -p $O
.venv/bin/avm --data-root $R prepare-loan syn_$L $L --as-of 2026-09-30 > $O/prepare.out 2>&1; echo "prepare exit $?" >> $O/prepare.out
.venv/bin/avm --data-root $R value-loan syn_$L $L --as-of 2026-09-30 --out $O/value > $O/value.out 2>&1; echo "value exit $?" >> $O/value.out
echo "$L done"
