# Benchmark data: sources and licenses

All files are unmodified copies of public, openly licensed data (downloaded 2026-12-26).

| File | Source | License | Attribution |
|---|---|---|---|
| `uniprot_human_74.fasta` | UniProtKB/Swiss-Prot via the UniProt REST API: 60 reviewed human entries of length 50-3000 (sorted by accession), 6 of length 1001-2500, 8 selenoproteins (contain `U`) | CC BY 4.0 (https://www.uniprot.org/help/license) | The UniProt Consortium, https://www.uniprot.org |
| `mimic_iv_demo_patients.csv`, `mimic_iv_demo_admissions.csv` | MIMIC-IV Clinical Database Demo v2.2, `hosp/patients.csv.gz` and `hosp/admissions.csv.gz` (decompressed), https://physionet.org/content/mimic-iv-demo/2.2/ | Open Data Commons Open Database License v1.0 (ODbL) | Johnson, A., Bulgarelli, L., Pollard, T., Horng, S., Celi, L. A., & Mark, R. (2023). MIMIC-IV Clinical Database Demo (version 2.2). PhysioNet. https://doi.org/10.13026/dp1f-ex47 |
| `penguins.csv` | palmerpenguins R package, `inst/extdata/penguins.csv`, https://github.com/allisonhorst/palmerpenguins | CC0 1.0 | Horst AM, Hill AP, Gorman KB (2020). palmerpenguins. Data originally published by Gorman KB, Williams TD, Fraser WR (2014). |

The MIMIC-IV demo files are redistributed under the ODbL; any database you derive from them must
also be offered under the ODbL. The MIMIC-IV demo contains 100 de-identified patients and is openly
available without credentialing.
