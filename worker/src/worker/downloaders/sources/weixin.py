"""WeChat article parser and fetcher."""

import httpx

from .oxylabs import fetch_raw


def parse_weixin(html: str, url: str) -> dict:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, 'html.parser')

    title_elem = soup.find('h1', class_='rich_media_title') or soup.find('h1')
    title = title_elem.get_text(strip=True) if title_elem else ''

    author_elem = soup.find('a', id='js_name') or soup.find('span', class_='rich_media_meta_nickname')
    author = author_elem.get_text(strip=True) if author_elem else ''

    time_elem = soup.find('em', id='publish_time')
    publish_time = time_elem.get_text(strip=True) if time_elem else ''

    content_elem = soup.find('div', id='js_content') or soup.find('div', class_='rich_media_content')
    if content_elem is None or not content_elem.get_text(strip=True):
        if '环境异常' in html or '完成验证后即可继续访问' in html:
            raise RuntimeError("WeChat article blocked by verification page")
    if content_elem:
        for elem in content_elem(['script', 'style']):
            elem.decompose()
        content = content_elem.get_text(separator='\n', strip=True)
    else:
        for elem in soup(['script', 'style', 'noscript']):
            elem.decompose()
        content = soup.get_text(separator='\n', strip=True)

    return {'title': title, 'author': author, 'publish_time': publish_time, 'content': content, 'url': url}


def render_weixin_markdown(html: str, url: str) -> str:
    data = parse_weixin(html, url)
    lines = [f"# {data['title']}", ""]
    if data['author']:
        lines.append(f"- **Author**: {data['author']}")
    if data['publish_time']:
        lines.append(f"- **Time**: {data['publish_time']}")
    lines.extend([f"- **Link**: {data['url']}", "", "---", "", data['content']])
    return '\n'.join(lines)


async def fetch_weixin(client: httpx.AsyncClient, url: str) -> str:
    html = await fetch_raw(client, url)
    return render_weixin_markdown(html, url)
