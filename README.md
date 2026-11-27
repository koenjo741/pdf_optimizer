# PDF Optimizer (`v1.0.0`)

Bereinigt PDF-Dateien von unerwünschten Druckrändern, Kopf-/Fußzeilen, Rahmenlinien sowie Web-Archiv-/Navigations-Bannern, skaliert übergroße Fotos, verhindert Umbrüche von Bildunterschriften auf die Folgeseite und fügt bei Bedarf eine saubere Paginierung hinzu.

## Enthalten

- `index.html` – Dark-Mode Web-App (Drag & Drop, `mm`-Einstellungen, Seitenvorschau zum Ausblenden einzelner Seiten, Detailvergleich und direkter Download)
- `optimize_pdf.py` – Python-CLI zur Batch-Optimierung (`input/al.pdf` → `output/al.pdf`)

## Verwendung

### Im Browser
`index.html` direkt im Browser öffnen oder über einen lokalen Webserver bereitstellen:

```bash
python -m http.server 8000
```

### Per Python-CLI
```bash
uv run --with pymupdf python optimize_pdf.py
```
