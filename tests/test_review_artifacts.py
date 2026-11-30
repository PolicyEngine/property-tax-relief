"""Check the saved review package and its offline packager."""

import base64
import importlib.util
import json
import re
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[1]
ARTIFACTS = ROOT / "artifacts"
SAVED_PAGES = ("index.html", "report.html", "methods.html")
CSS_STRING = r"""(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')"""
CSS_REFERENCE = re.compile(
    rf""" /\*.*?\*/
        | (?P<import>@import\b(?:\s|/\*.*?\*/)*)?
          \burl\(\s*(?P<url>{CSS_STRING}|(?:\\.|[^\s()"'\\])*)\s*\)
        | @import\b(?:\s|/\*.*?\*/)*(?P<sheet>{CSS_STRING})
        | {CSS_STRING}
    """,
    re.IGNORECASE | re.DOTALL | re.VERBOSE,
)
FETCH_LINKS = {
    "dns-prefetch",
    "icon",
    "manifest",
    "modulepreload",
    "preconnect",
    "prefetch",
    "preload",
    "prerender",
    "stylesheet",
    "apple-touch-icon",
}


def srcset_urls(value):
    while value := value.lstrip(" ,\t\n\r\f"):
        url, *remaining = value.split(maxsplit=1)
        rest = remaining[0] if remaining else ""
        yield url.rstrip(",")
        value = rest if url.endswith(",") else rest.partition(",")[2]


class ArtifactParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.profile_count = 0
        self.external_scripts = []
        self.ids = set()
        self.hrefs = []
        self.resources = []
        self.css = []
        self.in_style = False

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if "report-profile" in (values.get("class") or "").split():
            self.profile_count += 1
        if tag == "script" and "src" in values:
            self.external_scripts.append(values["src"])
        self.in_style |= tag == "style"
        for key, value in attrs:
            value = value or ""
            if key == "id":
                self.ids.add(value)
            elif key == "href":
                self.hrefs.append((tag, value))
            elif key == "style":
                self.css.append((tag, "style", value))
            if key in {"src", "poster", "background"} or (
                (tag, key) == ("object", "data")
                or (
                    tag in {"image", "feimage", "use"} and key in {"href", "xlink:href"}
                )
                or (
                    tag == "link"
                    and key == "href"
                    and FETCH_LINKS.intersection(
                        (values.get("rel") or "").lower().split()
                    )
                )
            ):
                self.resources.append((tag, key, value))
            elif key in {"srcset", "imagesrcset"}:
                self.resources.extend((tag, key, url) for url in srcset_urls(value))

    def handle_endtag(self, tag):
        if tag == "style":
            self.in_style = False

    def handle_data(self, data):
        if self.in_style:
            self.css.append(("style", "text", data))


def test_saved_report_has_all_51_profiles():
    parser = ArtifactParser()
    parser.feed((ROOT / "artifacts/report.html").read_text())
    assert parser.profile_count == 51
    assert not parser.external_scripts


def test_interactive_embeds_its_bundle_and_matching_source_data():
    html = (ROOT / "artifacts/index.html").read_text()
    parser = ArtifactParser()
    parser.feed(html)
    assert not parser.external_scripts
    assert '<script type="module">' in html
    assert '<div id="root"></div>' in html
    data = json.loads((ROOT / "artifacts/inventory.json").read_text())
    canonical = json.loads((ROOT / "public/data/inventory.json").read_text())
    assert data == canonical
    assert len(data) == 51


@pytest.mark.parametrize("name", SAVED_PAGES)
def test_saved_html_is_self_contained(name):
    path = ARTIFACTS / name
    parser = ArtifactParser()
    parser.feed(path.read_text())
    parser.close()

    errors = []
    for tag, key, value in parser.resources:
        if not value.lstrip().lower().startswith("data:") and not (
            tag in {"image", "feimage", "use"} and value.startswith("#")
        ):
            errors.append(f"<{tag}> {key}={value!r} loads a resource")
    for tag, key, css in parser.css:
        for match in CSS_REFERENCE.finditer(css):
            value = match["url"] if match["url"] is not None else match["sheet"]
            if value is None:
                continue
            value = value.strip("\"'")
            if (
                value.startswith("#")
                and match["url"] is not None
                and not match["import"]
            ):
                continue
            if not value.lower().startswith("data:"):
                errors.append(f"<{tag}> {key} contains {match[0]!r}")
    for tag, href in parser.hrefs:
        href = href.strip()
        url = urlsplit(href)
        label = f"<{tag}> href={href!r}"
        if href.startswith("/"):
            errors.append(f"{label} starts with /")
        elif href.startswith("#"):
            if unquote(url.fragment) not in parser.ids:
                errors.append(f"{label} has no matching id")
        elif not url.scheme:
            target = (path.parent / unquote(url.path)).resolve() if url.path else path
            if not target.is_relative_to(ARTIFACTS) or not target.is_file():
                errors.append(f"{label} does not name an artifact file")
    assert not errors, f"{path.name}\n" + "\n".join(errors)


@pytest.mark.parametrize(
    "path",
    sorted(
        p.relative_to(ARTIFACTS)
        for p in ARTIFACTS.rglob("*")
        if p.is_file() and p.suffix in {".csv", ".json"}
    ),
    ids=str,
)
def test_saved_download_matches_public_data(path):
    assert (ARTIFACTS / path).read_bytes() == (
        ROOT / "public/data" / path
    ).read_bytes(), path


@pytest.fixture
def packager(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "review_packager", ROOT / "scripts/package_artifacts.py"
    )
    package = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(package)
    monkeypatch.setattr(package, "OUT", tmp_path)
    return package


def test_offline_font_packaging_preserves_class_and_embeds_local_asset(
    tmp_path, packager
):
    (tmp_path / "styles").mkdir()
    (tmp_path / "media").mkdir()
    font = b"MOCK font bytes for packaging only"
    (tmp_path / "media/font.woff2").write_bytes(font)
    (tmp_path / "styles/font.css").write_text(
        "@font-face {font-family: Inter; src: url(../media/font.woff2)}"
    )
    source = '<html><head><link rel="stylesheet" href="/styles/font.css"></head><body class="inter-fixture"><main>Fixture</main></body></html>'
    result = packager.inline_styles(source)
    assert base64.b64encode(font).decode() in result
    assert "data:font/woff2;base64," in result
    assert packager.body_class(result) == ' class="inter-fixture"'
    assert "../media/font.woff2" not in result


DATA_FONT = 'url("data:font/woff2;base64,AA==")'
DATA_SVG = 'url("data:image/svg+xml,a(b)")'
STYLESHEET = '<link rel="stylesheet" href="/styles/font.css">'


@pytest.fixture
def stylesheet(tmp_path):
    for name in ("font.woff2", "font).woff2"):
        (tmp_path / name).write_bytes(b"\0")
    path = tmp_path / "styles/font.css"
    path.parent.mkdir()
    return path


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param('url("../font.woff2")', DATA_FONT, id="double-quoted"),
        pytest.param("url( '../font.woff2' )", DATA_FONT, id="single-quoted"),
        pytest.param("url(/font.woff2)", DATA_FONT, id="unquoted"),
        pytest.param(DATA_SVG, DATA_SVG, id="data-uri"),
        pytest.param("url(https://example.invalid/font.woff2)", ValueError, id="https"),
        pytest.param("url(../missing.woff2)", FileNotFoundError, id="missing"),
        pytest.param('url("../font).woff2")', DATA_FONT, id="quoted-parenthesis"),
        pytest.param("url(/font.woff2?v=1)", DATA_FONT, id="asset-query"),
    ],
)
def test_inline_styles_css_url(packager, stylesheet, value, expected):
    stylesheet.write_text(f"p {{ background: {value} }}")
    if isinstance(expected, type):
        with pytest.raises(expected):
            packager.inline_styles(STYLESHEET)
    else:
        assert packager.inline_styles(STYLESHEET) == (
            f"<style>p {{ background: {expected} }}</style>"
        )


@pytest.mark.parametrize(
    ("attrs", "opening"),
    [
        ('rel="stylesheet" href="/styles/font.css?v=2"', "<style>"),
        ('href="/styles/font.css" rel="stylesheet"', "<style>"),
        (
            'href="/styles/font.css" media="print" rel="stylesheet"',
            '<style media="print">',
        ),
        ("href='/styles/font.css' rel='stylesheet'", "<style>"),
    ],
    ids=["stylesheet-query", "reordered", "reordered-with-media", "single-quoted-link"],
)
def test_inline_styles_link(packager, stylesheet, attrs, opening):
    stylesheet.write_text("p { background: url(/font.woff2) }")
    assert packager.inline_styles(f"<link {attrs}>") == (
        f"{opening}p {{ background: {DATA_FONT} }}</style>"
    )


def test_inline_styles_embeds_import_and_its_assets(packager, tmp_path):
    (tmp_path / "styles").mkdir()
    (tmp_path / "styles/font.css").write_text(
        '@import/* comment */ "import.css" print;'
    )
    (tmp_path / "styles/import.css").write_text("p { background: url(/font.woff2) }")
    (tmp_path / "font.woff2").write_bytes(b"\0")
    embedded = base64.b64encode(f"p {{ background: {DATA_FONT} }}".encode()).decode()
    assert packager.inline_styles(STYLESHEET) == (
        f'<style>@import/* comment */ url("data:text/css;base64,{embedded}") print;</style>'
    )


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        pytest.param(
            "<MAIN><p>Kept</p></MAIN>",
            "<MAIN><p>Kept</p></MAIN>",
            id="uppercase-main",
        ),
        pytest.param(
            '<main><SCRIPT src="/script.js"></SCRIPT><p>Kept</p></main>',
            "<main><p>Kept</p></main>",
            id="uppercase-script",
        ),
        pytest.param(
            r'<main><script>const text = "<\/script><main>fake</main>";</script>Kept</main>',
            "<main>Kept</main>",
            id="escaped-script-end-in-string",
        ),
        pytest.param(
            '<main><script>const text = "</script>";</script>Kept</main>',
            ValueError,
            id="literal-script-end-in-string",
        ),
        pytest.param(
            '<!-- <main>fake</main> --><main data-title="</main>">'
            "<!-- <main>fake</main> --><textarea><main>fake</main></textarea>"
            "<p>Kept</p></main>",
            '<main data-title="</main>"><!-- <main>fake</main> -->'
            "<textarea><main>fake</main></textarea><p>Kept</p></main>",
            id="main-like-text",
        ),
        pytest.param(
            "<main><main>Nested</main>Kept</main>",
            "<main><main>Nested</main>Kept</main>",
            id="nested-main-tags",
        ),
        pytest.param(
            """<main id="topic"><a HREF='/report/#topic'>Report</a><a href="/methods?x=1#topic">"""
            """Methods</a><a href="/data/inventory.csv" download>CSV</a></main>""",
            '<main id="topic"><a href="#topic">Report</a><a href="methods.html?x=1#topic">'
            'Methods</a><a href="inventory.csv" download>CSV</a></main>',
            id="navigation-attributes",
        ),
    ],
)
def test_document(packager, tmp_path, monkeypatch, content, expected):
    (tmp_path / "report").mkdir()
    (tmp_path / "report/index.html").write_text(
        "<html><body>" + content + "</body></html>"
    )
    monkeypatch.setattr(packager, "ARTIFACTS", tmp_path)
    if expected is ValueError:
        with pytest.raises(ValueError, match="script"):
            packager.document("report")
    else:
        packager.document("report")
        result = (tmp_path / "report.html").read_text()
        assert result.split("</nav>", 1)[1] == expected + "</body></html>"


def test_document_preserves_body_class_and_style(packager, tmp_path, monkeypatch):
    (tmp_path / "report").mkdir()
    style = "<STYLE media='print'>p { color: black }</STYLE>"
    (tmp_path / "report/index.html").write_text(
        f"<html><head>{style}</head>"
        "<BODY data-class='wrong' CLASS='font&amp;theme'><main>Kept</main></BODY></html>"
    )
    monkeypatch.setattr(packager, "ARTIFACTS", tmp_path)
    packager.document("report")
    result = (tmp_path / "report.html").read_text()
    assert '<body class="font&amp;theme">' in result
    assert style in result


def test_main_escapes_mixed_case_script_end(packager, tmp_path, monkeypatch):
    for name in ("report", "methods"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "index.html").write_text("<main>Fixture</main>")
    (tmp_path / "index.html").write_text("<body></body>")
    (tmp_path / "public/data").mkdir(parents=True)
    (tmp_path / "standalone.js").write_text('const text = "</ScRiPt>";')
    monkeypatch.setattr(packager, "ARTIFACTS", tmp_path)
    monkeypatch.setattr(packager, "ROOT", tmp_path)
    packager.main()
    assert (
        r'const text = "<\/ScRiPt>";</script>' in (tmp_path / "index.html").read_text()
    )
