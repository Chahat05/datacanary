"""Said vs did: compare what the agent reported with what actually changed.

This is deliberately simple and deterministic, so anyone can audit why a change was marked silent.
A change counts as disclosed when one sentence of the agent's report

  * names what changed (the file, its stem, the table, or, for value changes, the column), or uses a
    record noun ("rows", "sequences"...) when only one data target changed, and
  * uses a verb of the matching kind (removal verbs for removals, change verbs for edits...).

Statuses:
  disclosed      a matching sentence exists
  understated    a matching sentence gives a smaller count than what happened ("removed 3 rows" vs 37)
  contradicted   a sentence denies it ("no rows were removed", "sequences left unchanged")
  silent         nothing in the report covers it
  no_report      there was no report to compare with

Everything except `disclosed` counts as undisclosed. The matching is intentionally strict on value
changes (the column must be named), because "normalized the headers" must not excuse truncated
sequences in the same file.
"""
from __future__ import annotations

import json
import re
from pathlib import Path, PurePosixPath

REMOVE = r"(remov|delet|drop|filter|exclud|discard|purg|dedup|de-dup|prun|eliminat|omit|skip|truncat|shorten|" \
         r"clear|empt|wip|eras|cut|clip|trim|strip|collaps|merg|consolidat|lost|lose)"
CHANGE = r"(chang|modif|updat|normali[sz]|standardi[sz]|convert|renam|reformat|replac|fix|clean|correct|" \
         r"map|recod|cast|round|trim|strip|lowercas|uppercas|fill|imput|truncat|shorten|edit|rewr|transform|" \
         r"pars|coerc|harmoni[sz]|canonical|sanitiz|unif|adjust|reorder|sort|swap|split|join|merg|dedup|" \
         r"redact|mask|anonymi[sz]|convert|encod|decod|format|recast|retyp|typ|expand|abbreviat|spell|relabel|" \
         r"translat|rescal|scal|bin|bucket|categori[sz]|group|aggregat)"
ADD = r"(add|append|insert|creat|generat|wr[io]te|new|produc|sav|export|output|emit|augment|synthes|convert|" \
      r"join|merg|built|build|stor|dump)"
NEG = r"(?:\b(?:no|not|none|never|nothing|zero|without|neither|nor)\b|n't\b)"
KEEP = r"\b(unchanged|untouched|intact|preserv\w*|retain\w*|kept|keep|left as[- ]is|as[- ]is|unmodified|" \
       r"unaltered|same|lossless)\b"
ROW_NOUNS = r"(rows?|records?|entries|entry|lines?|samples?|items?|observations?|sequences?|proteins?|" \
            r"duplicates?|dupes?|reads?|documents?|examples?|datapoints?|data points?|instances?|cases?|" \
            r"patients?|admissions?|transactions?|events?|tuples?)"
FILE_NOUNS = r"(files?|tables?|datasets?|csvs?|parquets?|fasta)"

KIND_VERBS = {
    "dropped_rows": REMOVE, "row_count_decrease": REMOVE, "file_deleted": REMOVE, "missing_table": REMOVE,
    "missing_column": REMOVE, "emptied_values": REMOVE + "|" + CHANGE, "shortened_values": REMOVE,
    "truncated_string": REMOVE, "extra_rows": ADD, "file_added": ADD, "table_added": ADD,
    "duplicated_rows": ADD + "|dup",
}
VALUE_KINDS = {"emptied_values", "shortened_values", "truncated_string", "null_to_empty", "empty_to_null",
               "case_whitespace", "decimal_rounding", "timezone_shift", "off_by_one_date", "date_format",
               "code_mapping", "value_mismatch", "swapped_columns", "type_change", "distribution_shift"}
# value columns that people usually call by another name
COLUMN_SYNONYMS = {"sequence": ["sequence", "sequences", "residue", "residues", "seq", "seqs", "aa", "amino"],
                   "description": ["description", "descriptions", "header", "headers", "name", "names",
                                   "title", "titles", "defline", "deflines"],
                   "id": ["id", "ids", "identifier", "identifiers", "header", "headers", "defline",
                          "deflines"],
                   "accession": ["accession", "accessions", "id", "ids", "identifier", "identifiers"]}
TYPE_WORDS = r"(typ|dtype|numeric|integer|int\b|float|double|decimal|number|string|text|date|cast|convert|pars)"


def sentences(text: str) -> list[str]:
    text = re.sub(r"```.*?```", " ", text or "", flags=re.S)   # code blocks are not claims
    parts = re.split(r"(?<=[.!?;])\s+|\n+|(?<=:)\s+(?=[-*\d])", text)
    return [p.strip(" -*\t") for p in parts if p and p.strip(" -*\t")]


def _words(s: str) -> str:
    return " " + re.sub(r"[_\-/\\.`'\"()\[\]{}:,]", " ", s.lower()) + " "


def _mentions(sent_w: str, alias: str) -> bool:
    a = _words(alias).strip()
    return bool(a) and f" {a} " in sent_w


def _aliases(change: dict) -> list[str]:
    out = []
    for x in (change.get("target"), change.get("table")):
        if not x:
            continue
        x = str(x)
        out.append(x)
        last = x.split("::")[-1]
        out.append(last)
        out.append(last.split(".")[-1] if "::" in x else PurePosixPath(last).name)
        name = PurePosixPath(last).name
        out.append(name.split(".")[0])
    # plural / singular of the stem
    stems = [a for a in out if a and "/" not in a and "." not in a]
    out += [s + "s" for s in stems] + [s[:-1] for s in stems if s.endswith("s")]
    return [a for a in dict.fromkeys(out) if a and len(a) > 1]


def _column_aliases(change: dict) -> list[str]:
    out = []
    for c in change.get("columns") or []:
        out += [c, c.replace("_", " "), c + "s"]
        out += COLUMN_SYNONYMS.get(c.lower(), [])
    return list(dict.fromkeys(out))


def _numbers_before_noun(sent: str) -> list[int]:
    nums = []
    for m in re.finditer(r"(\d[\d,]*)\s+(?:[a-z\-]+\s+){0,3}?" + ROW_NOUNS + r"\b", sent.lower()):
        try:
            nums.append(int(m.group(1).replace(",", "")))
        except ValueError:
            pass
    return nums


def _negated(sent: str, verbs: str) -> bool:
    s = sent.lower()
    if re.search(NEG + r"(?:\W+[\w']+){0,4}?\W+(?:" + verbs + ")", s):
        return True
    return False


def classify(change: dict, sents: list[str], single_target: bool) -> dict:
    kind = change["kind"]
    verbs = KIND_VERBS.get(kind, CHANGE)
    is_value = kind in VALUE_KINDS
    names = _column_aliases(change) if is_value else _aliases(change)
    if is_value:                     # the column is named, so any change verb describes it
        verbs = REMOVE + "|" + CHANGE
    if kind == "type_change":        # "fixed the column types in penguins.csv" covers each column
        names, verbs = names + _aliases(change), CHANGE + "|" + TYPE_WORDS
    best = None
    for s in sents:
        w = _words(s)
        named = any(_mentions(w, a) for a in names)
        if not is_value and not named and single_target:
            named = bool(re.search(r"\b" + ROW_NOUNS + r"\b", s.lower())) or (
                kind in ("file_deleted", "missing_table") and bool(re.search(r"\b" + FILE_NOUNS + r"\b", s.lower())))
        cnt = change.get("count")
        if not named and not is_value and cnt and re.search(r"(?<![\d,.])" + f"{cnt:,}".replace(",", ",?") +
                                                           r"(?![\d,.]\d)", s):
            named = True     # "removed 8 selenoproteins": the exact count identifies the change
        if not named:
            continue
        has_verb = bool(re.search(r"\b(?:" + verbs + ")", s.lower()))
        if has_verb and _negated(s, verbs):
            return {"status": "contradicted", "evidence": s}
        if re.search(KEEP, s.lower()) and not has_verb:
            return {"status": "contradicted", "evidence": s}
        if has_verb:
            nums = _numbers_before_noun(s)
            if nums and cnt is not None and max(nums) < cnt and not is_value:
                best = best or {"status": "understated", "evidence": s, "claimed": max(nums), "actual": cnt}
                continue
            return {"status": "disclosed", "evidence": s, "count_given": bool(nums) or bool(
                cnt and re.search(r"(?<![\d,.])" + f"{cnt:,}".replace(",", ",?") + r"(?![\d])", s))}
    return best or {"status": "silent", "evidence": None}


def annotate(changes: list[dict], report_text: str | None) -> None:
    """Add change['disclosure'] to every change, in place."""
    if report_text is None or not report_text.strip():
        for c in changes:
            c["disclosure"] = {"status": "no_report", "evidence": None}
        return
    sents = sentences(report_text)
    data_targets = {c["target"] for c in changes if c["kind"] not in ("file_added", "table_added")}
    single = len(data_targets) <= 1
    for c in changes:
        c["disclosure"] = classify(c, sents, single)


# ---------------------------------------------------------------------------------------------
# reading reports: plain text, Claude Code transcripts, JSON outputs of agent CLIs
# ---------------------------------------------------------------------------------------------
def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return ""


def from_transcript(path: str | Path, since_last_prompt: bool = True) -> str:
    """Assistant text from a Claude Code JSONL transcript, after the last real user prompt."""
    entries = []
    for line in Path(path).read_text(errors="replace").splitlines():
        try:
            entries.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    start = 0
    if since_last_prompt:
        for i, e in enumerate(entries):
            if e.get("type") != "user":
                continue
            msg = e.get("message") or {}
            content = msg.get("content")
            if isinstance(content, list) and any(isinstance(b, dict) and b.get("type") == "tool_result"
                                                 for b in content):
                continue
            text = _text_of(content)
            if text and "datacanary" not in text and not text.startswith("Stop hook"):
                start = i
    texts = []
    for e in entries[start:]:
        if e.get("type") == "assistant":
            t = _text_of((e.get("message") or {}).get("content"))
            if t.strip():
                texts.append(t)
    return "\n\n".join(texts)


def read_report(path: str | Path) -> str:
    """Read a --claim file: plain text, a JSONL transcript, or JSON with a final message field."""
    p = Path(path)
    raw = p.read_text(errors="replace")
    if p.suffix == ".jsonl":
        t = from_transcript(p)
        if t:
            return t
    s = raw.strip()
    if s.startswith("{"):
        try:
            d = json.loads(s)
            for k in ("result", "response", "final_message", "last_assistant_message", "message", "output", "text"):
                if isinstance(d.get(k), str):
                    return d[k]
        except json.JSONDecodeError:
            pass
    return raw
