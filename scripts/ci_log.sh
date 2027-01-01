# shellcheck shell=bash
# Schreibt die Ausgabe eines CI-Schritts zusätzlich in eine Datei, die ci_report_failure.py bei einem Fehler liest.
# Am Anfang eines run-Blocks (bash) einbinden: . scripts/ci_log.sh
# Jeder Schritt beginnt die Datei neu; nach einem Fehler steht dort also der gescheiterte Schritt.
# Exit-Code und Anzeige bleiben gleich. Am Ende wird kurz gewartet, bis alles geschrieben ist; ein zurückgelassener
# Hintergrundprozess, der die Ausgabe offen hält, kann den Schritt nicht blockieren.
exec > >(tee "${CI_JOB_LOG:-/tmp/ci-job.log}") 2>&1
_ci_log_tee=$!
_ci_log_end() {
  local rc=$? _
  exec >&- 2>&-
  for _ in $(seq 50); do
    kill -0 "$_ci_log_tee" 2>/dev/null || break
    sleep 0.1
  done
  exit "$rc"
}
trap _ci_log_end EXIT
