#!/bin/zsh
# Run the full pipeline for one synthetic loan: prepare (MetIQ reads the documents) then value.
L=$1
cd /path/to/AVM
set -a; . ./.env; set +a
R=synthetic20/root
O=synthetic20/runs/$L
mkdir -p $O
.venv/bin/avm --data-root $R prepare-loan syn_$L $L --as-of 2026-09-30 > $O/prepare.out 2>&1; echo "prepare exit $?" >> $O/prepare.out
.venv/bin/avm --data-root $R value-loan syn_$L $L --as-of 2026-09-30 --out $O/value > $O/value.out 2>&1; echo "value exit $?" >> $O/value.out
echo "$L done"
