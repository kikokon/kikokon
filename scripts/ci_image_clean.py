"""Prueft ein gebautes Backend-Image vor dem Veroeffentlichen auf Laufzeitdaten.

Aufruf (Archiv kommt ueber die Standardeingabe):
  docker save IMAGE | docker run --rm -i --network none --entrypoint python IMAGE -c "$(cat scripts/ci_image_clean.py)"

Gelesen werden alle Schichten, nicht nur der Endstand: Eine spaeter geloeschte Datei steckt weiter im Image.
Ausgegeben werden nur Pfade, nie Inhalte. Exit-Code 1 bei Fund oder wenn das Archiv nicht pruefbar ist.
"""
import sys
import tarfile

DATA = "app/data/"
STATIC = "app/staticfiles/"
KEY_FILE = ".django_secret_key"


def check(stream) -> tuple[list[str], int, bool]:
    """Liefert verbotene Pfade, Zahl der gelesenen Schichten und ob statische Dateien vorhanden sind."""
    found, layers, static = [], 0, False
    with tarfile.open(fileobj=stream, mode="r|") as image:
        for blob in image:
            if not blob.isfile():
                continue
            content = image.extractfile(blob)
            start = content.peek(1)[:1]
            try:
                layer = tarfile.open(fileobj=content, mode="r|*")
            except tarfile.ReadError:
                if start in (b"{", b"[") or blob.name.endswith("/VERSION"):
                    continue  # Manifest oder Konfiguration
                # Zum Beispiel zstd: Eine nicht lesbare Schicht darf nie als geprueft gelten.
                raise tarfile.ReadError(f"Schicht {blob.name} nicht lesbar") from None
            with layer:
                layers += 1
                for entry in layer:
                    if entry.isdir():
                        continue
                    path = entry.name.removeprefix("./").lstrip("/")
                    name = path.rsplit("/", 1)[-1]
                    if name == KEY_FILE or path.startswith(DATA) or path == DATA.rstrip("/"):
                        found.append(path)
                    static = static or (path.startswith(STATIC) and not name.startswith(".wh."))
    return sorted(set(found)), layers, static


def main() -> int:
    try:
        found, layers, static = check(sys.stdin.buffer)
    except tarfile.TarError as exc:
        print(f"Image-Pruefung: Archiv nicht lesbar ({exc}).", file=sys.stderr)
        return 1
    for path in found:
        print(f"Image-Pruefung: Laufzeitdatei im Image: /{path}", file=sys.stderr)
    if not static:
        print("Image-Pruefung: Keine statischen Dateien unter /app/staticfiles gefunden.", file=sys.stderr)
    if found or not static:
        return 1
    print(f"Image-Pruefung bestanden: {layers} Schichten, /app/data ohne Dateien, statische Dateien vorhanden.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
