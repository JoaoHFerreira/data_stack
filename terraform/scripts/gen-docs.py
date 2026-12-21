#!/usr/bin/env python3
"""Regenerate the Inputs/Outputs tables of every modules/*/README.md (terraform-docs style).

    python3 scripts/gen-docs.py          # rewrite between the <!-- BEGIN_TF_DOCS --> markers
    python3 scripts/gen-docs.py --check  # exit 1 if a README is out of date (make lint)

Small HCL reader for this repository's conventions (one block per variable/output,
`description` as a string or <<-EOT heredoc); no dependencies beyond Python 3.
"""
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
BEGIN, END = "<!-- BEGIN_TF_DOCS -->", "<!-- END_TF_DOCS -->"


def blocks(text, kind):
    for m in re.finditer(rf'^{kind} "([^"]+)" \{{\n(.*?)^\}}', text, re.S | re.M):
        yield m.group(1), m.group(2)


def attr(body, name):
    heredoc = re.search(rf"^  {name}\s*=\s*<<-?EOT\n(.*?)\n\s*EOT", body, re.S | re.M)
    if heredoc:
        return " ".join(line.strip() for line in heredoc.group(1).splitlines()).strip()
    m = re.search(rf'^  {name}\s*=\s*"((?:[^"\\]|\\.)*)"', body, re.M)
    if m:
        return m.group(1).replace('\\"', '"')
    m = re.search(rf"^  {name}\s*=\s*(.+)$", body, re.M)
    return m.group(1).strip() if m else None


def cell(s):
    return (s or "").replace("|", "\\|").replace("\n", " ")


def render(mod):
    var_text = (mod / "variables.tf").read_text() if (mod / "variables.tf").exists() else ""
    out_text = (mod / "outputs.tf").read_text() if (mod / "outputs.tf").exists() else ""
    lines = ["## Inputs", "", "| Name | Description | Type | Default |", "|------|-------------|------|---------|"]
    for name, body in blocks(var_text, "variable"):
        t = attr(body, "type") or "any"
        if t.count("(") != t.count(")") or len(t) >= 40:
            t = t.split("(")[0] + "(...)"
        has_default = re.search(r"^  default\s*=", body, re.M)
        d = attr(body, "default") if has_default else None
        multiline = d is not None and d.rstrip().endswith(("{", "[", "("))
        d = "required" if not has_default else (d if d and len(d) < 40 and not multiline else "see variables.tf")
        lines.append(f"| `{name}` | {cell(attr(body, 'description'))} | `{cell(t)}` | `{cell(d)}` |")
    lines += ["", "## Outputs", "", "| Name | Description |", "|------|-------------|"]
    for name, body in blocks(out_text, "output"):
        lines.append(f"| `{name}` | {cell(attr(body, 'description'))} |")
    return "\n".join(lines)


def main():
    check = "--check" in sys.argv
    stale = []
    for mod in sorted((ROOT / "modules").iterdir()):
        readme = mod / "README.md"
        if not readme.exists():
            continue
        text = readme.read_text()
        if BEGIN not in text:
            continue
        head, rest = text.split(BEGIN, 1)
        tail = rest.split(END, 1)[1]
        new = f"{head}{BEGIN}\n{render(mod)}\n{END}{tail}"
        if new != text:
            stale.append(str(readme.relative_to(ROOT)))
            if not check:
                readme.write_text(new)
    if check and stale:
        print("out of date (run python3 scripts/gen-docs.py):", *stale, sep="\n  ")
        sys.exit(1)


if __name__ == "__main__":
    main()
