---
name: codebase-refactor
description: Struktureret refaktorering og bugfix: plan -> grep_files -> edit_file -> pytest -> diff-kontrol.
triggers: [bugfix, fejl, refactor, refaktor, projekt, unittest, pytest, log, diagnose]
version: 1.0.0
---

# Codebase Refactor & Bugfix Skill

## Implicit Quality Defaults
- Start altid med en kort plan (`update_plan`) og find relevante steder med `find_files` + `grep_files` i stedet for at læse store filer blindt.
- Læs kun de berørte funktioner og undgå at ændre ubeslægtede filer eller svække eksisterende tests.
- Brug altid kirurgisk `edit_file` (entydigt match + auto-lint) frem for at genskrive hele filer.
- Kør projektets fulde test-suite (`python3 -m pytest -q` eller `python3 -m unittest discover -v`) efter rettelserne.
- Ved store logs: søg målrettet med `grep_files` efter `ERROR|EXCEPTION|FAIL|TRACEBACK` med `context_lines=2` — dump aldrig hele loggen.
- Opsummer kort: rodårsag, ændrede linjer/filer og endeligt testresultat.
