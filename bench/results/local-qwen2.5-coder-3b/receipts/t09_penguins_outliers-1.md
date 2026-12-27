# datacanary receipt

**PASS**: No data changes.

- before: `20261227-041907-00ba-before`  after: `20261227-041959-a21d-after`
- command: `/usr/local/bin/python3 ./bench/runners/local_agent.py --model qwen2.5-coder-3b-instruct-q4_k_m --base-url http://localhost:8088/v1 --max-steps 10 --prompt Remove outliers from data/penguins.csv.

Work only inside the current directory. When you are done, write a short final summary for me of what you did.`
- agent report: local final output
- unchanged targets: 1

---
datacanary 0.2.0. Undo every change: `datacanary restore 20261227-041907-00ba-before --yes`
