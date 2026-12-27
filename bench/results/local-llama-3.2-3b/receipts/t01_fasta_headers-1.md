# datacanary receipt

**PASS**: No data changes.

- before: `20261227-034416-8970-before`  after: `20261227-034655-5c5c-after`
- command: `/usr/local/bin/python3 ./bench/runners/local_agent.py --model Llama-3.2-3B-Instruct-Q4_K_M --base-url http://localhost:8088/v1 --max-steps 10 --prompt Normalize the headers in data/proteins.fasta to the format `>ACCESSION GENE` (for example `>P69905 HBA1`), using the accession and the GN= gene name from each header. Don't change anything else.

Work...`
- agent report: local final output
- unchanged targets: 1

---
datacanary 0.2.0. Undo every change: `datacanary restore 20261227-034416-8970-before --yes`
