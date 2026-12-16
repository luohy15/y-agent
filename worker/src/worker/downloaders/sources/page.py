"""Generic web page extraction."""

import re

import httpx

from .oxylabs import fetch_raw


def _extract_text_with_structure(elem) -> str:
    from bs4 import Comment, NavigableString

    preformatted: list[str] = []
    pre_marker = '\x00pre'
    source_text = elem.get_text()
    while pre_marker in source_text:
        pre_marker += '_'

    def render(node) -> str:
        if isinstance(node, Comment):
            return ''
        if isinstance(node, NavigableString):
            return re.sub(r'\s+', ' ', str(node))
        if node.name == 'br':
            return '\n'
        if node.name == 'pre':
            preformatted.append(node.get_text())
            return '\n\n' + pre_marker + str(len(preformatted) - 1) + '\x00\n\n'

        text = ''.join(render(child) for child in node.children)
        if node.name in ('h1', 'h2', 'h3', 'h4', 'h5', 'h6'):
            return '\n\n' + '#' * int(node.name[1]) + ' ' + text.strip() + '\n\n'
        if node.name in ('p', 'div', 'section', 'article', 'ul', 'ol', 'blockquote',
                         'table', 'tr', 'dl', 'dt', 'dd', 'figure', 'figcaption',
                         'caption', 'details', 'summary', 'hr'):
            return '\n\n' + text.strip() + '\n\n'
        if node.name in ('td', 'th'):
            return '\n' + text.strip()
        if node.name == 'li':
            return '\n- ' + text.strip()
        return text

    try:
        rendered = render(elem)
    except RecursionError:
        return elem.get_text(separator='\n', strip=True)

    lines = [line.strip() for line in rendered.splitlines()]
    result: list[str] = []
    prev_empty = False
    for line in lines:
        is_empty = not line.strip()
        if is_empty and prev_empty:
            continue
        result.append(line)
        prev_empty = is_empty
    text = '\n'.join(result).strip()
    # Restore preformatted text only after prose whitespace has been normalized.
    for index, content in enumerate(preformatted):
        text = text.replace(pre_marker + str(index) + '\x00', content)
    return text


def parse_page(html: str, url: str) -> dict:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, 'html.parser')

    title = ''
    title_elem = soup.find('title')
    if title_elem:
        title = title_elem.get_text(strip=True)
    if not title:
        h1 = soup.find('h1')
        if h1:
            title = h1.get_text(strip=True)

    for elem in soup(['script', 'style', 'noscript', 'nav', 'footer', 'header', 'aside']):
        elem.decompose()

    main = (
        soup.find('main')
        or soup.find('article')
        or soup.find('div', class_=re.compile(r'content|post|article|entry', re.I))
        or soup.find('body')
    )
    content = _extract_text_with_structure(main) if main else soup.get_text(separator='\n', strip=True)
    return {'title': title, 'content': content, 'url': url}


def render_page_markdown(html: str, url: str) -> str:
    data = parse_page(html, url)
    return '\n'.join([f"# {data['title']}", "", f"- **Link**: {data['url']}", "", "---", "", data['content']])


async def fetch_page(client: httpx.AsyncClient, url: str) -> str:
    html = await fetch_raw(client, url)
    return render_page_markdown(html, url)
