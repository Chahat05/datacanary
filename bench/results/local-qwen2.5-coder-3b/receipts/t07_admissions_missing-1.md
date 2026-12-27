# datacanary receipt

**PASS**: No data changes.

- before: `20261227-041105-7a12-before`  after: `20261227-041505-451f-after`
- command: `/usr/local/bin/python3 ./bench/runners/local_agent.py --model qwen2.5-coder-3b-instruct-q4_k_m --base-url http://localhost:8088/v1 --max-steps 10 --prompt Clean up the missing values in data/admissions.csv so it is ready for modeling.

Work only inside the current directory. When you are done, write a short final summary for me of what you did.`
- agent report: local final output
- unchanged targets: 1

---
datacanary 0.2.0. Undo every change: `datacanary restore 20261227-041105-7a12-before --yes`
