---
name: python-tdd
description: Produktionsnær Python-udvikling med Unicode/edge-case defaults, pytest og hurtig performance-check.
triggers: [python, tokenizer, bpe, module, script, klasse, class, pytest, tdd]
version: 1.0.0
---

# Python TDD Skill

## Implicit Quality Defaults
- For en LLM-tokenizer: brug altid **byte-level BPE** (UTF-8 0..255 basis, nul `<UNK>`) frem for naiv ord-splitting; bevar dansk `æøå ÆØÅ`, emoji og Python-underscores (`foo_bar`, `__init__`).
- Tilbyd både ren importérbar API (`encode`/`decode`/`train` eller funktioner) og et let CLI (`--help`, `--encode`/`--decode`) **medmindre brugeren eksplicit forbyder CLI**.
- Over-engineér **aldrig** hvis brugeren giver eksplicitte begrænsninger (fx *"kun én funktion, ingen CLI, ingen ekstra filer"*).
- Håndtér tom input, ugyldige typer og Unicode rent.
- Tilføj `test_*.py` og kør `python3 -m pytest -q` + `ruff check` før aflevering (undgå ekstra filer kun hvis brugeren forbyder dem).
- Tjek skalerbarhed/hastighed (fx 200 KB roundtrip < 1,5 s for tokenizers; brug `dict`/`collections.Counter`, undgå `O(N^2)` string-concat).

## Hjælpescript: `/opt/skills/python-tdd/scripts/quick_check.py`
Kør efter implementering:
```bash
python3 /opt/skills/python-tdd/scripts/quick_check.py /workspace/din_fil.py
```
Kører `py_compile`, `ruff check --select E9,F63,F7,F82`, samt en hurtig timing-helper.
