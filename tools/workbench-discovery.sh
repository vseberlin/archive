#!/bin/bash
# Guarded local replay. Only the explicit models and follow steps use the approved SSH target.
set -euo pipefail
umask 077
cd /home/vladimir/archive-local/source
stage=${1:-verify}
run=${DISCOVERY_RUN:-20261221b}
[[ $run =~ ^[A-Za-z0-9_-]{1,48}$ ]] || exit 2
extra=()
case "$stage" in
    verify|check|identity|test|blind|packets|screen|preview|publish) ;;
    audit) extra+=("AUDIT_FILE=$(realpath -e -- "${2:?pass a local review export}")") ;;
    counts|collect|find|priors|models|follow|reuse|fetches)
        [[ $run != 20261221 ]] || { echo "Use a fresh DISCOVERY_RUN for new collection." >&2; exit 2; }
        if [[ $stage == models || $stage == follow ]]; then
            extra+=("BENCH_HOST=${BENCH_HOST:?use the approved CPX32 SSH login}")
        fi ;;
    *) exit 2 ;;
esac
message=$(sudo -n /usr/local/libexec/iss-archive-job-guard launch --cwd "$PWD" --timeout-seconds 2400 -- /usr/bin/env \
    PYTHONPATH="$PWD/src" PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 DISCOVERY_RUN="$run" \
    PILOT_TASK="recursive_v2$stage" "${extra[@]}" /bin/bash -c '
    set -euo pipefail
    umask 077
    pilot=/home/vladimir/archive-local/research-pilot
    exec "$pilot/.venv/bin/archive-research" web --project "$pilot/project.toml" --machine "$pilot/machine.toml" manage shell -c "import runpy;runpy.run_path(\"/home/vladimir/archive-local/source/tools/workbench-search-expansion.py\",run_name=\"__main__\")"
' 2>&1) || { echo "$message" >&2; exit 1; }
echo "$message"
unit=${message#Running as unit: }
unit=${unit%%;*}
[[ $unit =~ ^run-[a-zA-Z0-9]+-[a-zA-Z0-9]+.service$ ]] || exit 1
while systemctl is-active --quiet "$unit"; do sleep 1; done
log=$(sudo -n journalctl -u "$unit" -b --no-pager -o cat | sed -E '/^(Starting|Started) run-/d')
printf '%s\n' "$log" | tail -40
grep -Fq "$unit: Deactivated successfully." <<<"$log"
