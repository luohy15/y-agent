#!/usr/bin/env bash
# Emit one memory-pressure line per run to journald (todo 5232).
# Includes /proc/pressure/memory PSI values and the top-5 RSS processes.
set -euo pipefail

mem_available_mb="$(awk '/^MemAvailable:/ { printf "%d", $2 / 1024 }' /proc/meminfo 2>/dev/null || echo "?")"
swap_used_mb="$(awk '/^SwapTotal:/ { t = $2 } /^SwapFree:/ { f = $2 } END { if (t > 0) printf "%d", (t - f) / 1024; else printf "0" }' /proc/meminfo 2>/dev/null || echo "?")"
psi="some_avg10=0.00 some_avg60=0.00 some_total=0"
if [ -r /proc/pressure/memory ]; then
  psi="$(awk '/^some / { printf "some_avg10=%s some_avg60=%s some_total=%s", $2, $3, $5 }' /proc/pressure/memory)"
fi
top_rss="$(ps -eo rss=,comm= --sort=-rss | head -n 5 | awk '{ printf "%s%s:%dMB", (NR > 1 ? "," : ""), $2, $1 / 1024 }')"
printf 'host_metrics mem_available_mb=%s swap_used_mb=%s %s top_rss=%s\n' \
  "$mem_available_mb" "$swap_used_mb" "$psi" "$top_rss"
