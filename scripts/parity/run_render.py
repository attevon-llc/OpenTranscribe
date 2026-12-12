"""Markdown and HTML of the report sections (Python docs: ``html.escape``).

Both renderers print the strings of ``run_sections`` as they are. The HTML is one file with inline
CSS that follows the reader's light or dark setting (``prefers-color-scheme``); it needs no script.
"""

from __future__ import annotations

import html

from parity.run_sections import Section, Table

_CSS = """
:root { color-scheme: light dark; --bg:#fff; --fg:#1b1f24; --line:#c9d1d9; --head:#eef1f4; --warn:#9a3412; }
@media (prefers-color-scheme: dark) { :root { --bg:#0f1318; --fg:#e6e9ed; --line:#38414b; --head:#1a2029; --warn:#fdba74; } }
body { background:var(--bg); color:var(--fg); font:15px/1.5 system-ui,sans-serif; max-width:90rem; margin:2rem auto; padding:0 1rem; }
table { border-collapse:collapse; margin:.5rem 0 1.25rem; display:block; overflow-x:auto; }
th,td { border:1px solid var(--line); padding:.3rem .6rem; text-align:left; white-space:nowrap; }
th { background:var(--head); } caption { text-align:left; font-weight:600; padding:.3rem 0; }
"""


def _md_cell(text: str) -> str:
    return text.replace('|', '\\|').replace('\n', ' ')


def _md_table(caption: str, table: Table) -> list[str]:
    lines = [f'**{caption}**', '', '| ' + ' | '.join(_md_cell(h) for h in table.headers) + ' |']
    lines.append('|' + '---|' * len(table.headers))
    lines += ['| ' + ' | '.join(_md_cell(c) for c in row) + ' |' for row in table.rows]
    return [*lines, '']


def render_markdown(title: str, sections: list[Section]) -> str:
    """The sections as one Markdown document."""
    out = [f'# {title}', '']
    for sec in sections:
        out += [f'## {sec.title}', '']
        for caption, table in sec.tables:
            out += _md_table(caption, table)
        out += [*sec.paragraphs, ''] if sec.paragraphs else []
        out += [*(f'- {b}' for b in sec.bullets), ''] if sec.bullets else []
    return '\n'.join(out).rstrip() + '\n'


def _html_table(caption: str, table: Table) -> str:
    esc = html.escape
    head = ''.join(f'<th>{esc(h)}</th>' for h in table.headers)
    body = ''.join(
        '<tr>' + ''.join(f'<td>{esc(c)}</td>' for c in row) + '</tr>' for row in table.rows
    )
    return f'<table><caption>{esc(caption)}</caption><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>'


def render_html(title: str, sections: list[Section]) -> str:
    """The sections as one self-contained HTML file (no script, light and dark)."""
    esc = html.escape
    parts = [
        '<!DOCTYPE html>',
        f'<html lang="en"><head><meta charset="utf-8"><title>{esc(title)}</title>',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f'<style>{_CSS}</style></head><body>',
        f'<h1>{esc(title)}</h1>',
    ]
    for sec in sections:
        parts.append(f'<h2>{esc(sec.title)}</h2>')
        parts += [_html_table(caption, table) for caption, table in sec.tables]
        parts += [f'<p>{esc(p)}</p>' for p in sec.paragraphs]
        if sec.bullets:
            parts.append('<ul>' + ''.join(f'<li>{esc(b)}</li>' for b in sec.bullets) + '</ul>')
    parts.append('</body></html>')
    return '\n'.join(parts) + '\n'
