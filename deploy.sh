#!/bin/sh
# Stand von main auf die NAS bringen und nachweisen, dass er laeuft. Aufruf auf dem Mac:
#   ./deploy.sh [dienst ...]          pull, build, Container ersetzen, pruefen (ohne Namen: alle)
#   ./deploy.sh --check [dienst ...]  nur pruefen, aendert nichts
set -eu
rc=0; modus=deploy; seit=$(date +%s)
if [ "${1:-}" = --check ]; then modus=check; shift; fi
case " $* " in "  "|*" publish "*) ;; *) seit=$((seit - 900)) ;; esac
[ $modus = deploy ] || seit=$(($(date +%s) - 900))

# </dev/null: sonst liest docker den Rest dieses Skripts von stdin
ssh -T -o BatchMode=yes -o ConnectTimeout=8 atlas-ugreen sh -s -- $modus "$@" <<'EOF' || rc=1
set -eu
modus=$1; shift
cd /mnt/apps/docker/kvv
if [ "$modus" = deploy ]; then
  git pull --ff-only </dev/null
  # --pull: sonst bleiben Basis-Image und apt-Updates auf dem Stand des ersten Builds
  sudo -n docker compose build --pull "$@" </dev/null
  # --force-recreate: am 19.12.2026 lief nach --build der alte Container weiter
  sudo -n docker compose up -d --build --no-deps --force-recreate "$@" </dev/null
fi
echo "NAS-Checkout: $(git log -1 --format='%h %s')"
[ $# -gt 0 ] || set -- $(sudo -n docker compose config --services </dev/null)
rc=0
for s in "$@"; do
  soll=$(sudo -n docker image inspect -f '{{.Id}}' "kvv-$s" </dev/null) || { rc=1; continue; }
  ist=$(sudo -n docker inspect -f '{{.Image}} {{.State.Status}} seit {{.State.StartedAt}}' "bahn-$s" </dev/null) || { rc=1; continue; }
  case $ist in "$soll running "*) echo "ok      $s ${ist#* }" ;; *) echo "FEHLER  $s: altes Image oder gestoppt (${ist#* })"; rc=1 ;; esac
done
exit $rc
EOF

# Upload laeuft direkt beim Start von publish, sonst alle 5 Min
for i in 1 2 3 4 5 6 7 8 9 10 11 12; do
  lm=$(curl -sfI -m 10 https://www.ralf-schmid.de/kvv/data.json | tr -d '\r' | sed -n 's/^[Ll]ast-[Mm]odified: //p')
  if python3 -c 'import sys,email.utils as e; sys.exit(e.parsedate_to_datetime(sys.argv[1]).timestamp() < int(sys.argv[2]))' "$lm" $seit 2>/dev/null; then
    echo "ok      oeffentliche data.json von $lm"; exit $rc
  fi
  [ $modus = deploy ] || break
  sleep 5
done
echo "FEHLER  oeffentliche data.json zu alt oder nicht erreichbar (${lm:-keine Antwort})"; exit 1
