---
name: matlab-data-analysis
description: Indlæs MATLAB .mat (v5-v7.3) og .csv, lav sanity-checks, Matplotlib .png-plots og .xlsx-rapport.
triggers: [mat, matlab, csv, sensor, måledata, dataanalyse, analyser, analysér, rapport, plot, xlsx]
version: 1.0.0
---

# MATLAB & Måledata-analyse Skill

## Implicit Quality Defaults
- Detektér automatisk `.mat`-version: `scipy.io.loadmat` til v5–v7, fallback til `h5py` ved v7.3 HDF5.
- Anvend kalibrerings-CSV (`offset`, `gain`, `channel`) hvis den ligger i `/workspace/uploads/`, og dokumentér brugte enheder/faktorer.
- Udfør altid sanity-checks før analyse: antal samples `n`, samplingsfrekvens `fs`, NaN/Inf-tælling, min/max/mean/std/RMS/peak.
- Gem publikationsklare grafer med `MPLBACKEND=Agg`, 150+ DPI, akse-labels, enheder, titel og grid i `/workspace/outputs/*.png`.
- Generér en struktureret `.xlsx`-rapport (ark `Summary` + `Data_Checks`) i `/workspace/outputs/` og opsummér centrale tal i svaret.
- Verificér at alle output-filer > 0 bytes og har gyldig PNG/XLSX-header før aflevering.

## Hjælpescript: `/opt/skills/matlab-data-analysis/scripts/mat_helper.py`
```python
import sys; sys.path.insert(0, "/opt/skills/matlab-data-analysis/scripts")
from mat_helper import load_mat_any, summary_stats, save_xlsx_report
```
- `load_mat_any(path)` returnerer `{name: np.ndarray}` uden `__header__`-støj.
- `summary_stats(arr)` returnerer `n, nan_count, mean, std, rms, min, max, peak`.
- `save_xlsx_report(out_path, summary_rows, title="Analyse")` gemmer en pæn `.xlsx`.

## MATLAB og Bode
Ved kontinuert SISO kan du generere en PDF direkte med `python3 /opt/skills/matlab-data-analysis/scripts/bode_report.py '{"A":[[0,1],[-4,-1]],"B":[0,1],"C":[1,0],"D":0,"label":"Position","title":"Frekvensrespons","notes":"Kort forklaring"}' outputs/bode.pdf`. Erstat eksempeldata med Jacobianerne fra din model. Funktionen krydstjekker 801 frekvenser og udskriver koefficienter og poler. Brug samme A, B, C, D i MATLAB med `G=tf(ss(A,B,C,D)); bode(G); grid on`. Skeln mellem forventet og faktisk kørt MATLAB-output.

Tilføj `--matlab outputs/response.m` for at generere et matchende script med kontrol af responsen. For en ikke-lineær oscillator kan både linearisering, script og PDF genereres i ét kald med `python3 /opt/skills/matlab-data-analysis/scripts/bode_report.py '{"mass":2,"damping":1,"stiffness":8,"cubic":0.2,"equilibrium":0}' outputs/bode.pdf --oscillator --matlab outputs/response.m`. Angiv brugerens egne parametre hvis de er givet. MATLAB-kørslen kræver Control System Toolbox.
