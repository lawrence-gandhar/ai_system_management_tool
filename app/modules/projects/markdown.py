"""Safe markdown rendering: raw HTML is escaped and only vetted links are active."""

from urllib.parse import urlsplit

from markdown_it import MarkdownIt
from markdown_it.common.utils import escapeHtml
from markupsafe import Markup

LINK_SCHEMES = {"http", "https", "mailto"}


def _is_safe(url: str) -> bool:
    try:
        return url.startswith("#") or urlsplit(url).scheme.lower() in LINK_SCHEMES
    except ValueError:
        return False


def _anchor_attributes(href: str) -> str:
    external = "" if href.startswith("#") else ' target="_blank" rel="noopener noreferrer"'
    return f'href="{escapeHtml(href)}"{external}'


def _link_open(self, tokens, idx, options, env) -> str:
    href = str(tokens[idx].attrGet("href") or "")
    return f"<a {_anchor_attributes(href)}>" if _is_safe(href) else "<a>"


def _image(self, tokens, idx, options, env) -> str:
    # The content security policy blocks remote images, so an image is shown as a link to it.
    token = tokens[idx]
    src = str(token.attrGet("src") or "")
    label = escapeHtml(self.renderInlineAsText(token.children or [], options, env) or "image")
    depth = sum({"link_open": 1, "link_close": -1}.get(t.type, 0) for t in tokens[:idx])
    return label if depth or not _is_safe(src) else f"<a {_anchor_attributes(src)}>{label}</a>"


def _table_cell(self, tokens, idx, options, env) -> str:
    # Column alignment arrives as an inline style, which the content security policy forbids.
    tokens[idx].attrs.pop("style", None)
    return self.renderToken(tokens, idx, options, env)


def _build() -> MarkdownIt:
    renderer = MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"])
    renderer.add_render_rule("link_open", _link_open)
    renderer.add_render_rule("image", _image)
    renderer.add_render_rule("th_open", _table_cell)
    renderer.add_render_rule("td_open", _table_cell)
    return renderer


_renderer = _build()


def render(text: str) -> Markup:
    return Markup(_renderer.render(text))  # noqa: S704
