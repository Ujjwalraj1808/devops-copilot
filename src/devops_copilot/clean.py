"""Turn the template markup in fetched docs into plain Markdown.

GitHub docs use Liquid: `{% data variables.x.y %}`, `{% data reusables.a.b %}`,
`{% ifversion ... %}...{% else %}...{% endif %}` and a few wrapper tags. We render
for the docs.github.com default version (free/pro/team), which is where our URLs point.

Docker docs use Hugo shortcodes: `{{< tab ... >}}`, `{{% include "x.md" %}}`, etc.
"""

import re
from pathlib import Path

import yaml

LIQUID_TAG_RE = re.compile(r"\{%-?\s*(.*?)\s*-?%\}", re.DOTALL)
# Block tags that only wrap content: drop the tags, keep what is inside.
LIQUID_WRAPPERS = {"raw", "bash", "powershell", "linux", "mac", "windows", "webui", "cli", "rowheaders"}
HUGO_SHORTCODE_RE = re.compile(r"\{\{[<%]\s*(.*?)\s*[>%]\}\}", re.DOTALL)
HUGO_INCLUDE_RE = re.compile(r'\{\{%\s*include\s+"([^"]+)"\s*%\}\}')
MAX_DEPTH = 10


class GitHubData:
    """Lazy reader for github/docs `data/variables/*.yml` and `data/reusables/**/*.md`."""

    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self._variables: dict[str, dict] = {}

    def lookup(self, ref: str) -> str:
        """Resolve `variables.file.key` or `reusables.dir.name` to its raw (unrendered) text."""
        kind, _, rest = ref.partition(".")
        if kind == "variables":
            file, _, key = rest.partition(".")
            if file not in self._variables:
                self._variables[file] = yaml.safe_load((self.data_dir / "variables" / f"{file}.yml").read_text()) or {}
            return str(self._variables[file][key]).strip()
        if kind == "reusables":
            return (
                (self.data_dir / "reusables" / Path(*rest.split(".")))
                .with_suffix(".md")
                .read_text(encoding="utf-8", errors="replace")
                .strip()
            )
        raise KeyError(f"unknown data reference {ref!r}")


def version_enabled(expr: str) -> bool:
    """Evaluate an `ifversion` expression for the free/pro/team (fpt) docs version.

    `fpt` is true, `ghes`/`ghec` (with or without a version comparison) are false, and any
    other name is a feature flag, which we treat as available on fpt.
    """

    def atom(a: str) -> bool:
        a = a.strip()
        if a.startswith("not "):
            return not atom(a[4:])
        return a.split()[0] not in ("ghes", "ghec")

    return any(all(atom(a) for a in part.split(" and ")) for part in expr.split(" or "))


def render_github(text: str, data: GitHubData, depth: int = 0) -> str:
    """Render Liquid tags in GitHub docs Markdown. `{{ ... }}` is Actions syntax and is kept."""
    if depth > MAX_DEPTH:
        raise RecursionError("data reference nesting too deep")
    out: list[str] = []
    captures: dict[str, str] = {}
    saved: list[tuple[list[str], str]] = []  # (outer buffer, variable name) while inside {% capture %}
    stack: list[tuple[bool, bool]] = []  # (a branch was taken, emitting before the block)
    emitting, pos = True, 0
    for m in LIQUID_TAG_RE.finditer(text):
        if emitting:
            out.append(text[pos : m.start()])
        pos = m.end()
        tag = m.group(1)
        name, _, arg = tag.partition(" ")
        if name == "ifversion":
            taken = emitting and version_enabled(arg)
            stack.append((taken, emitting))
            emitting = taken
        elif name == "elsif":
            taken, outer = stack[-1]
            emitting = outer and not taken and version_enabled(arg)
            stack[-1] = (taken or emitting, outer)
        elif name == "else":
            taken, outer = stack[-1]
            emitting = outer and not taken
            stack[-1] = (True, outer)
        elif name == "comment":
            stack.append((True, emitting))
            emitting = False
        elif name in ("endif", "endcomment"):
            _, emitting = stack.pop()
        elif not emitting:
            continue
        elif name == "data":
            out.append(render_github(data.lookup(arg), data, depth + 1))
        elif name == "indented_data_reference":
            ref, _, spaces = arg.partition(" spaces=")
            rendered = render_github(data.lookup(ref.strip()), data, depth + 1)
            out.append(("\n" + " " * int(spaces or 0)).join(rendered.splitlines()))
        elif name == "capture":
            saved.append((out, arg.strip()))
            out = []
        elif name == "endcapture":
            body = "".join(out)
            out, var = saved.pop()
            captures[var] = body.strip()
        elif name == "octicon" or name in LIQUID_WRAPPERS or (name.startswith("end") and name[3:] in LIQUID_WRAPPERS):
            continue
        else:
            raise ValueError(f"unhandled Liquid tag {{% {tag} %}}")
    if stack or saved:
        raise ValueError("unclosed Liquid block")
    out.append(text[pos:])
    result = "".join(out)
    for var, body in captures.items():
        result = result.replace("{{ " + var + " }}", body)
    return result


def render_hugo(text: str, includes_dir: Path) -> str:
    """Inline `{{% include "x.md" %}}` from includes_dir, then drop all other shortcodes."""
    text = HUGO_INCLUDE_RE.sub(lambda m: (includes_dir / m.group(1)).read_text().strip(), text)
    return HUGO_SHORTCODE_RE.sub("", text)
