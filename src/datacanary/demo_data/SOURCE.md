# Demo data source

`proteins.fasta`: 74 reviewed human protein entries from UniProtKB/Swiss-Prot, downloaded on
2026-12-26 from the UniProt REST API (60 entries of length 50-3000 sorted by accession, 6 entries of
length 1001-2500, and 8 selenoproteins, which contain the residue `U`).

- Queries: `reviewed:true AND organism_id:9606 AND length:[50 TO 3000]` (size 60, sort accession asc),
  `reviewed:true AND organism_id:9606 AND length:[1001 TO 2500]` (size 6, sort accession asc),
  `reviewed:true AND organism_id:9606 AND ft_non_std:selenocysteine` (size 8).
- License: Creative Commons Attribution 4.0 International (CC BY 4.0), per
  https://www.uniprot.org/help/license
- Attribution: The UniProt Consortium. UniProt: the Universal Protein Knowledgebase. https://www.uniprot.org
- The file is unmodified apart from concatenating the three query results.
