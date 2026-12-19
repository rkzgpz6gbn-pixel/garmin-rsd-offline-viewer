#!/bin/zsh
set -eu
cd -- "${0:A:h}"
if (( $# == 0 )); then
  if ! rsd=$(/usr/bin/osascript -e 'POSIX path of (choose file with prompt "Garmin-RSD-Datei auswählen")'); then
    exit 0
  fi
else
  rsd=$1
  shift
fi
if ! .venv/bin/python -u konvertieren.py "$rsd" "$@"; then
  if [[ -t 0 ]]; then
    printf '\nDrücke Return, um dieses Fenster zu schließen.\n'
    read -r reply || true
  fi
  exit 1
fi
