"""Web search (ddgs, key-free) + page fetch with text extraction (stdlib)."""
import gzip
import html as html_mod
import io
import re
import urllib.parse
import urllib.request
from html.parser import HTMLParser

USER_AGENT = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")


class SearchError(RuntimeError):
    pass


def search_web(query: str, max_results: int = 5) -> list:
    """Multi-engine chain: Bing scrape → ddgs → DDG HTML. First with results wins.

    ddgs alone proved unreliable for Chinese queries (rate-limited junk), so the
    Bing scrape is primary and the others are fallbacks.
    """
    errors = []
    for engine in (_search_bing, _search_ddgs, _search_html_fallback):
        try:
            results = engine(query, max_results)
            if results:
                return results
            errors.append(f"{engine.__name__}: no results")
        except SearchError as error:
            errors.append(f"{engine.__name__}: {error}")
    raise SearchError("all search engines failed (" + "; ".join(errors) + ")")


def _get(url: str, max_bytes: int = 3 * 1024 * 1024, timeout: int = 25) -> str:
    req = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT, "Accept-Encoding": "gzip",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.5"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            raw = response.read(max_bytes)
            if response.headers.get("Content-Encoding") == "gzip":
                raw = gzip.GzipFile(fileobj=io.BytesIO(raw)).read()
            charset = response.headers.get_content_charset() or "utf-8"
    except (OSError, ValueError) as error:
        raise SearchError(f"request failed: {type(error).__name__}") from None
    return _decode(raw, charset)


def _decode(raw: bytes, charset: str) -> str:
    for encoding in (charset, "utf-8", "gb18030"):
        try:
            return raw.decode(encoding, "strict")
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", "replace")


def _search_bing(query: str, max_results: int) -> list:
    url = "https://www.bing.com/search?" + urllib.parse.urlencode(
        {"q": query, "setlang": "zh-hans"})
    page = _get(url)
    if "b_algo" not in page:
        raise SearchError("bing returned no organic results block")
    results, seen = [], set()
    for href, title_html in re.findall(
            r'b_algo.{0,2000}?<a[^>]+href="(https?://[^"]+)"[^>]*>(.*?)</a>', page, re.S):
        if href in seen or "bing.com" in href:
            continue
        seen.add(href)
        title = _strip_tags(title_html)
        # Bing embeds "sitenamehttps://url › breadcrumb" noise in the anchor.
        title = re.sub(r"\S*https?://\S+", " ", title)
        title = re.sub(r"\s*›\s*", " / ", title).strip(" /")
        results.append({"title": title or href, "url": href, "snippet": ""})
        if len(results) >= max_results:
            break
    return results


def _search_ddgs(query: str, max_results: int) -> list:
    from ddgs import DDGS
    with DDGS() as ddgs:
        raw = ddgs.text(query, max_results=max_results)
    results = []
    for item in raw or []:
        url = item.get("href") or item.get("url") or ""
        if url.startswith("http"):
            results.append({"title": item.get("title", ""), "url": url,
                            "snippet": item.get("body") or item.get("content") or ""})
    return results


def _search_html_fallback(query: str, max_results: int) -> list:
    url = "https://html.duckduckgo.com/html/?" + urllib.parse.urlencode({"q": query})
    page = _get(url, timeout=20)
    results = []
    for match in re.finditer(
            r'class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', page, re.S):
        href, title = match.group(1), _strip_tags(match.group(2))
        if href.startswith("//duckduckgo.com/l/?uddg="):
            href = urllib.parse.unquote(href.split("uddg=", 1)[1].split("&", 1)[0])
        if href.startswith("http"):
            results.append({"title": title, "url": href, "snippet": ""})
        if len(results) >= max_results:
            break
    if not results:
        raise SearchError("search returned no results (rate-limited?)")
    return results


class _TextExtractor(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "nav", "footer", "header", "aside", "form"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self.chunks = []

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self._skip_depth += 1
        elif tag in ("p", "div", "br", "li", "h1", "h2", "h3", "h4", "tr"):
            self.chunks.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skip_depth:
            self._skip_depth -= 1

    def handle_data(self, data):
        if not self._skip_depth and data.strip():
            self.chunks.append(data)


def _strip_tags(fragment: str) -> str:
    return html_mod.unescape(re.sub(r"<[^>]+>", "", fragment)).strip()


def fetch_page(url: str, max_chars: int = 20000) -> str:
    """Fetch a public page and extract readable text. Never sends credentials."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise SearchError("only http(s) pages can be fetched")
    page = _get(url)
    extractor = _TextExtractor()
    try:
        extractor.feed(page)
    except Exception:
        pass
    text = "".join(extractor.chunks)
    text = re.sub(r"[ \t ]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n", text)
    return text.strip()[:max_chars]
