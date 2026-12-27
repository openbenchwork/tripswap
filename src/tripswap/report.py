"""Report exporters: JSON, HTML, JUnit XML, CSV, and Markdown."""

from __future__ import annotations

import csv
import html
import json
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape
from xml.sax.saxutils import quoteattr as xml_quoteattr

HTML_STYLE = """
:root { color-scheme: light dark; --bg:#ffffff; --fg:#1c2430; --muted:#5b6776; --line:#d8dee7; --card:#f5f7fa; --accent:#0b5fff; --bad:#b42318; --good:#12715b; --warn:#9a6700; }
@media (prefers-color-scheme: dark) { :root { --bg:#10151c; --fg:#e6ebf1; --muted:#9aa7b5; --line:#2a3441; --card:#18202a; --accent:#6ea8ff; --bad:#ff8a80; --good:#62d2b4; --warn:#e6b450; } }
* { box-sizing: border-box; }
body { font-family: ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; margin: 0; padding: 2rem clamp(1rem, 4vw, 3rem); background: var(--bg); color: var(--fg); line-height: 1.45; }
h1 { margin-top: 0; font-size: 1.75rem; }
h2 { margin-top: 2.2rem; border-bottom: 1px solid var(--line); padding-bottom: .3rem; }
p { max-width: 90ch; }
code, pre { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: .88em; }
pre { background: var(--card); padding: 1rem; border-radius: 8px; overflow-x: auto; border: 1px solid var(--line); }
table { border-collapse: collapse; width: 100%; margin: .8rem 0 1.4rem; font-size: .86rem; }
th, td { border: 1px solid var(--line); padding: .35rem .5rem; text-align: left; vertical-align: top; }
th { background: var(--card); position: sticky; top: 0; }
.kpis { display: flex; flex-wrap: wrap; gap: .8rem; margin: 1rem 0 1.5rem; }
.kpi { background: var(--card); border: 1px solid var(--line); border-radius: 8px; padding: .7rem 1rem; min-width: 8rem; }
.kpi .value { font-size: 1.45rem; font-weight: 650; }
.kpi .label { color: var(--muted); font-size: .8rem; text-transform: uppercase; letter-spacing: .04em; }
.badge { display: inline-block; border-radius: 999px; padding: .08rem .55rem; font-size: .78rem; font-weight: 600; border: 1px solid var(--line); }
.ok { color: var(--good); }
.bad { color: var(--bad); }
.warn { color: var(--warn); }
.muted { color: var(--muted); }
"""


def write_json(path: str | Path, data: Any) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2, sort_keys=True, ensure_ascii=False)
        handle.write("\n")


def write_csv(path: str | Path, fieldnames: list[str], rows: list[dict[str, Any]]) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore", lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key, "") for key in fieldnames})


def render_html(
    title: str,
    intro_html: str,
    sections: list[dict[str, Any]],
) -> str:
    """Render a standalone HTML report from section dictionaries."""
    parts: list[str] = [
        "<!doctype html>",
        '<html lang="en">',
        "<head>",
        '<meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f"<title>{html.escape(title)}</title>",
        f"<style>{HTML_STYLE}</style>",
        "</head>",
        "<body>",
        f"<h1>{html.escape(title)}</h1>",
        intro_html,
    ]
    for section in sections:
        parts.append(f"<h2>{html.escape(section['heading'])}</h2>")
        for paragraph in section.get("paragraphs", []) or []:
            parts.append(f"<p>{paragraph}</p>")
        kpis = section.get("kpis") or []
        if kpis:
            parts.append('<div class="kpis">')
            for label, value in kpis:
                parts.append(
                    f'<div class="kpi"><div class="value">{html.escape(str(value))}</div>'
                    f'<div class="label">{html.escape(str(label))}</div></div>'
                )
            parts.append("</div>")
        table = section.get("table")
        if table:
            parts.append("<table>")
            parts.append("<thead><tr>")
            for column in table.get("columns", []):
                parts.append(f"<th>{html.escape(str(column))}</th>")
            parts.append("</tr></thead><tbody>")
            for row in table.get("rows", []):
                parts.append("<tr>")
                for cell in row:
                    if isinstance(cell, dict) and "html" in cell:
                        parts.append(f"<td>{cell['html']}</td>")
                    else:
                        parts.append(f"<td>{html.escape('' if cell is None else str(cell))}</td>")
                parts.append("</tr>")
            parts.append("</tbody></table>")
        for code in section.get("code_blocks", []) or []:
            parts.append(f"<pre>{html.escape(code)}</pre>")
    parts.extend(["</body>", "</html>", ""])
    return "\n".join(parts)


def status_badge(status: str) -> dict[str, str]:
    css = "bad" if status == "SILENT_RETARGET" else ("ok" if status == "EQUIVALENT" else "warn")
    return {"html": f'<span class="badge {css}">{html.escape(status)}</span>'}


def render_junit(suite_name: str, cases: list[dict[str, Any]]) -> str:
    """Build JUnit XML. Each case: {name, classname, passed, message?}."""
    failures = sum(1 for case in cases if not case.get("passed", True))
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f"<testsuite name={xml_quoteattr(suite_name)} tests={xml_quoteattr(str(len(cases)))} "
        f"failures={xml_quoteattr(str(failures))} errors=\"0\" skipped=\"0\">",
    ]
    for case in cases:
        classname = case.get("classname", suite_name)
        lines.append(
            f"  <testcase classname={xml_quoteattr(str(classname))} name={xml_quoteattr(str(case['name']))}>"
        )
        if not case.get("passed", True):
            message = case.get("message", "failed")
            lines.append(
                f"    <failure message={xml_quoteattr(str(message))}>{xml_escape(str(case.get('detail', message)))}</failure>"
            )
        if case.get("skipped"):
            lines.append("    <skipped/>")
        lines.append("  </testcase>")
    lines.append("</testsuite>")
    lines.append("")
    return "\n".join(lines)


def write_text(path: str | Path, text: str) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(text, encoding="utf-8")


def markdown_table(columns: list[str], rows: list[list[Any]]) -> str:
    def cell(value: Any) -> str:
        return str(value).replace("|", "\\|").replace("\n", " ")

    lines = [
        "| " + " | ".join(cell(c) for c in columns) + " |",
        "| " + " | ".join("---" for _ in columns) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(cell(v) for v in row) + " |")
    return "\n".join(lines)
