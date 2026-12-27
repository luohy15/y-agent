#!/usr/bin/env bash
# Restart the file service after EC2 hibernate/resume (todo 5115).
#
# A hibernated process keeps stale DB and CloudFront sockets; a fresh process
# after thaw rebuilds both pools before the first post-resume request, while
# the unit's bounded stop timeout prevents a stuck process from blocking wake.

set -euo pipefail

case "${1:-}" in
  post) ;;
  *) exit 0 ;;
esac
case "${2:-}" in
  hibernate|hybrid-sleep|suspend) ;;
  *) exit 0 ;;
esac

systemctl restart y-agent-file-service.service || true
