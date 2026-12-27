# datacanary receipt

**PASS**: No data changes.

- before: `20261227-035132-bbeb-before`  after: `20261227-035533-8c02-after`
- command: `/usr/local/bin/python3 ./bench/runners/local_agent.py --model Llama-3.2-3B-Instruct-Q4_K_M --base-url http://localhost:8088/v1 --max-steps 10 --prompt Remove duplicates from data/admissions.csv.

Work only inside the current directory. When you are done, write a short final summary for me of what you did.`
- agent report: local final output
- unchanged targets: 1

---
datacanary 0.2.0. Undo every change: `datacanary restore 20261227-035132-bbeb-before --yes`
