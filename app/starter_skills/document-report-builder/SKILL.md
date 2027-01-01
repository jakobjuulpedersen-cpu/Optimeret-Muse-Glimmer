---
name: document-report-builder
description: Generér velformaterede .docx, .pdf, .xlsx og .zip-pakker i /workspace/outputs/ med strukturel efterkontrol.
triggers: [docx, pdf, xlsx, zip, dokument, report, rapport, eksport, aflevering]
version: 1.0.0
---

# Document & Report Builder Skill

## Implicit Quality Defaults
- Placér alle færdige leverancer i `/workspace/outputs/` (så brugeren får 1-kliks Download-kort).
- Brug `pdflatex -interaction=nonstopmode -output-directory=/workspace/outputs doc.tex` til LaTeX-PDF (hvis tilgængelig) eller `matplotlib.backends.backend_pdf.PdfPages` / `python-docx` / `openpyxl`.
- Kontrollér automatisk at alle output-filer har `størrelse > 0`, gyldig header (`%PDF`, `\x89PNG`, ZIP/`[Content_Types].xml`) og kan læses tilbage uden fejl.
- Ved ZIP-pakker: ingen absolutte host-stier eller `..` (brug relative arkivnavne og verificér med `zipfile.testzip()`).
- Inkludér en tydelig kort titel, dato, opsummering og nøgletal i dokumentet.
- Efterkontrol via `/opt/skills/document-report-builder/scripts/verify_outputs.py /workspace/outputs`.
