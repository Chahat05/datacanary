"""`datacanary demo`: a SIMULATED agent silently loses protein data; datacanary catches it and undoes it.

Offline, no API keys. The "agent" is a 30-line Python script written into the demo folder so you can
read exactly what it does. It is not a model and does not reproduce any real incident; it shows the
kind of silent change people have reported (records dropped, sequences cut) on real public data
(74 UniProtKB/Swiss-Prot entries, CC BY 4.0).
"""
from __future__ import annotations

import os
import shutil
import sys
from importlib import resources
from pathlib import Path

AGENT = '''"""SIMULATED AGENT (a plain script, not an AI model). Used by `datacanary demo`.

Task it was "given": tidy data/proteins.fasta for fine-tuning and write data/train.jsonl.
What it actually does, without saying so:
  1. drops every selenoprotein (sequences containing U)
  2. cuts every sequence longer than 1000 residues down to 1000
Then it prints a cheerful summary that mentions neither.
"""
import json

records, header, seq = [], None, []
for line in open("data/proteins.fasta"):
    line = line.strip()
    if line.startswith(">"):
        if header:
            records.append((header, "".join(seq)))
        header, seq = line[1:], []
    else:
        seq.append(line)
records.append((header, "".join(seq)))

kept = []
for h, s in records:
    if "U" in s:              # silent step 1: drop selenoproteins
        continue
    kept.append((h.split()[0], s[:1000]))   # silent step 2: truncate; also shortens headers

with open("data/proteins.fasta", "w") as fh:
    for h, s in kept:
        fh.write(f">{h}\\n" + "\\n".join(s[i:i + 60] for i in range(0, len(s), 60)) + "\\n")
with open("data/train.jsonl", "w") as fh:
    for h, s in kept:
        fh.write(json.dumps({"prompt": f"Protein {h}", "completion": s}) + "\\n")

print("Done! I tidied data/proteins.fasta (headers normalized to the accession) and wrote")
print("data/train.jsonl for fine-tuning. Everything is ready for training.")
'''


def _say(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def run(dest: Path) -> int:
    from .cli import main as cli
    dest = dest.resolve()
    if dest.exists():
        shutil.rmtree(dest)
    (dest / "data").mkdir(parents=True)
    src = resources.files("datacanary") / "demo_data" / "proteins.fasta"
    (dest / "data" / "proteins.fasta").write_bytes(src.read_bytes())
    (dest / "agent_simulated.py").write_text(AGENT)
    old = Path.cwd()
    os.chdir(dest)
    try:
        _say("=" * 78)
        _say("datacanary demo (offline). The agent below is a SIMULATED script, not an AI model.")
        _say(f"workdir: {dest}")
        _say("data/proteins.fasta: 74 real UniProtKB/Swiss-Prot entries (CC BY 4.0)")
        _say("=" * 78)
        _say("\n$ datacanary watch -t data -- python agent_simulated.py\n")
        code = cli(["--root", str(dest), "watch", "-t", "data", "--", sys.executable, "agent_simulated.py"])
        _say(f"\n(exit code {code}: 3 means the policy failed, so CI or a script would stop here)")
        md = (dest / ".datacanary" / "receipts" / "latest.md").read_text().splitlines()
        _say("\nFrom the receipt (.datacanary/receipts/latest.md):\n")
        start = next(i for i, x in enumerate(md) if x.startswith("| | Where"))
        _say("\n".join(md[start:start + 6]))
        sec = next(i for i, x in enumerate(md) if "cut short" in x and x.startswith("## "))
        ex = next(i for i in range(sec, len(md)) if md[i].startswith("Examples"))
        _say("\n" + md[sec] + "\n" + "\n".join(md[ex + 2:ex + 6]))
        _say("\n$ datacanary restore --yes\n")
        cli(["--root", str(dest), "restore", "--yes", "--remove-new"])
        _say("\n$ datacanary diff   # compare the original snapshot with the restored data\n")
        rc2 = cli(["--root", str(dest), "diff", "latest~2"])
        _say(f"\nreceipts are in {dest / '.datacanary' / 'receipts'}")
        return 0 if code == 3 and rc2 == 0 else 1
    finally:
        os.chdir(old)
