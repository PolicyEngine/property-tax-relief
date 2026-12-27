"""Package local review artifacts without a running server or external scripts."""

from __future__ import annotations

import base64
import html
import mimetypes
import re
import shutil
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "out"
ARTIFACTS = ROOT / "artifacts"
OFFLINE_PAGES = {
    "/": "index.html",
    "/report": "report.html",
    "/methods": "methods.html",
}
CSS_STRING = r"""(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')"""
CSS_REFERENCE = re.compile(
    rf""" /\*.*?\*/
        | (?P<import>@import\b(?:\s|/\*.*?\*/)*)?
          (?: (?<![\w-])url\(\s*(?P<url>{CSS_STRING}|(?:\\.|[^\s()"'\\])*)\s*\)
            | (?P<string>{CSS_STRING}) )
    """,
    re.IGNORECASE | re.DOTALL | re.VERBOSE,
)


class Markup(HTMLParser):
    # Treat text in these elements as opaque when locating source spans.
    CDATA_CONTENT_ELEMENTS = (*HTMLParser.CDATA_CONTENT_ELEMENTS, "textarea", "title")

    def __init__(self, text: str):
        super().__init__(convert_charrefs=False)
        self.text = text
        self.line_starts = [0, *(m.end() for m in re.finditer("\n", text))]
        self.tags = []
        self.feed(text)
        self.close()

    def source_offset(self) -> int:
        line, column = self.getpos()
        return self.line_starts[line - 1] + column

    def handle_starttag(self, tag, attrs):
        start = self.source_offset()
        self.tags.append(
            (tag, dict(attrs), start, start + len(self.get_starttag_text()))
        )

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        start = self.source_offset()
        self.tags.append((tag, None, start, self.text.index(">", start) + 1))

    def sections(self, tag):
        starts = []
        for current, attrs, start, end in self.tags:
            if current != tag:
                continue
            if attrs is not None:
                starts.append(start)
            elif not starts:
                raise ValueError(f"Unexpected </{tag}>")
            else:
                opening = starts.pop()
                if not starts:
                    yield opening, end
        if starts:
            raise ValueError(f"Unclosed <{tag}>")


def replace_spans(text, changes):
    for start, end, replacement in sorted(changes, reverse=True):
        text = text[:start] + replacement + text[end:]
    return text


def start_tag(tag, attrs):
    pairs = [
        f' {key}="{html.escape(value, quote=True)}"' if value is not None else f" {key}"
        for key, value in attrs.items()
    ]
    return f"<{tag}{''.join(pairs)}>"


def body_class(text: str) -> str:
    """Preserve the production font class in self-contained documents."""
    for tag, attrs, _, _ in Markup(text).tags:
        if tag == "body" and attrs is not None:
            value = attrs.get("class")
            return (
                f' class="{html.escape(value, quote=True)}"'
                if value is not None
                else ""
            )
    return ""


def local_path(reference: str, relative_to: Path) -> Path:
    url = urlsplit(reference)
    if url.scheme or url.netloc or not url.path:
        raise ValueError(f"Expected a local build asset: {reference!r}")
    path = unquote(url.path)
    candidate = OUT / path.lstrip("/") if path.startswith("/") else relative_to / path
    candidate = candidate.resolve()
    if not candidate.is_relative_to(OUT.resolve()):
        raise ValueError(f"Build asset falls outside the export: {reference!r}")
    return candidate


def inline_css(path: Path, imports: tuple[Path, ...] = ()) -> str:
    if path in imports:
        raise ValueError(f"Cyclic stylesheet import: {path}")

    def asset_url(match: re.Match) -> str:
        raw = match["url"]
        if raw is None and match["import"] is None:
            return match[0]
        if raw is None:
            raw = match["string"]
        value = raw[1:-1] if raw.startswith(('"', "'")) else raw
        value = re.sub(
            r"\\(?:([0-9a-fA-F]{1,6})\s?|(\r\n|.))",
            lambda m: chr(int(m[1], 16)) if m[1] else m[2].strip("\r\n\f"),
            value,
            flags=re.DOTALL,
        )
        if value.lower().startswith("data:") or (
            value.startswith("#") and not match["import"]
        ):
            return match[0]
        local = local_path(value, path.parent)
        if match["import"]:
            content = inline_css(local, (*imports, path)).encode()
            mime = "text/css"
        else:
            content = local.read_bytes()
            mime = mimetypes.guess_type(local)[0] or "application/octet-stream"
        fragment = urlsplit(value).fragment
        suffix = f"#{fragment}" if fragment else ""
        encoded = base64.b64encode(content).decode()
        return f'{match["import"] or ""}url("data:{mime};base64,{encoded}{suffix}")'

    return CSS_REFERENCE.sub(asset_url, path.read_text())


def is_stylesheet(tag, attrs):
    return tag == "link" and "stylesheet" in (attrs.get("rel") or "").lower().split()


def inline_styles(text: str) -> str:
    """Embed the compiled styles and their local assets in the HTML."""
    changes = []
    for tag, attrs, start, end in Markup(text).tags:
        if attrs is None or not is_stylesheet(tag, attrs):
            continue
        href = attrs.get("href") or ""
        if href.lower().startswith("data:"):
            continue
        css = inline_css(local_path(href, OUT))
        media = {"media": attrs["media"]} if "media" in attrs else {}
        changes.append((start, end, f"{start_tag('style', media)}{css}</style>"))
    return replace_spans(text, changes)


def embedded_styles(page: Markup) -> str:
    spans = list(page.sections("style"))
    spans.extend(
        (start, end)
        for tag, attrs, start, end in page.tags
        if attrs is not None and is_stylesheet(tag, attrs)
    )
    return "\n".join(page.text[start:end] for start, end in sorted(spans))


def offline_href(href, name):
    url = urlsplit(href)
    if not href.lstrip().startswith("/"):
        return href
    if url.netloc:
        raise ValueError(f"No offline file for href={href!r}")
    path = OFFLINE_PAGES.get(url.path.rstrip("/") or "/")
    if path is None and url.path.startswith("/data/"):
        path = url.path.removeprefix("/data/")
    if not path:
        raise ValueError(f"No offline file for href={href!r}")
    if path == f"{name}.html" and url.fragment and not url.query:
        path = ""
    return urlunsplit(("", "", path, url.query, url.fragment))


def document(name: str) -> None:
    """Export server-rendered report pages with native disclosure controls."""
    source = (OUT / name / "index.html").read_text()
    page = Markup(source)
    changes = [(start, end, "") for start, end in page.sections("script")]
    for tag, attrs, start, end in page.tags:
        if (
            tag == "link"
            and attrs
            and (
                (attrs.get("as") or "").lower() == "script"
                or (attrs.get("rel") or "").lower() == "modulepreload"
            )
        ):
            changes.append((start, end, ""))
    source = inline_styles(replace_spans(source, changes))
    page = Markup(source)
    main = next(page.sections("main"), None)
    if main is None:
        raise ValueError(f"No report content in {name}")
    start, end = main
    links = []
    for tag, attrs, left, right in page.tags:
        if tag not in {"a", "area"} or not attrs or not start <= left < end:
            continue
        href = attrs.get("href")
        if href is not None and (target := offline_href(href, name)) != href:
            links.append(
                (left - start, right - start, start_tag(tag, {**attrs, "href": target}))
            )
    main_markup = replace_spans(source[start:end], links)
    font_class = body_class(source)
    styles = embedded_styles(page)
    title = (
        "Rent and property taxes across states"
        if name == "report"
        else "Sources and methods"
    )
    source = (
        '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><meta name="robots" content="noindex"><title>'
        + title
        + " — research draft</title>"
        + styles
        + f'</head><body{font_class}><nav class="page-width report-toc" aria-label="Research navigation"><a href="index.html">Interactive explorer</a><a href="report.html">Report</a><a href="methods.html">Sources and methods</a><a href="inventory.csv">Download CSV</a></nav>'
        + main_markup
        + "</body></html>"
    )
    (ARTIFACTS / f"{name}.html").write_text(source)


def main() -> None:
    """Write the offline explorer, report, methods and matching downloads."""
    ARTIFACTS.mkdir(exist_ok=True)
    document("report")
    document("methods")
    shell = inline_styles((OUT / "index.html").read_text())
    styles = embedded_styles(Markup(shell))
    bundle = (ARTIFACTS / "standalone.js").read_text()
    bundle = re.sub(
        r"</script(?=[\t\n\f\r />])",
        lambda m: r"<\/" + m[0][2:],
        bundle,
        flags=re.IGNORECASE,
    )
    (ARTIFACTS / "index.html").write_text(
        '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><meta name="robots" content="noindex"><title>Rent and property taxes across states — research draft</title>'
        + styles
        + f'</head><body{body_class(shell)}><div id="root"></div><script type="module">'
        + bundle
        + "</script></body></html>"
    )
    for path in (ROOT / "public/data").iterdir():
        shutil.copyfile(path, ARTIFACTS / path.name)
    print(f"Packaged local review artifacts in {ARTIFACTS}")


if __name__ == "__main__":
    main()
