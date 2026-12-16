"""`y link fetch <url>` — submit an async link download task and poll it.

The API creates or reuses the link/activity and a `link_download_task`; the
Worker Lambda fetches the source in-process and stores the markdown content.
This command only submits the task and waits for its terminal state.
`--markdown-stdin` still writes caller-supplied markdown directly through
`/api/link/content-meta`.
"""

import json
import time

import click
from dotenv import load_dotenv

from yagent.api_client import api_request

from ._resolve import normalize_url


TERMINAL_STATUSES = ("done", "failed", "canceled")
POLL_INTERVAL_SECONDS = 1.0
WAIT_TIMEOUT_SECONDS = 900.0


def _extract_title(md: str) -> str:
    for line in md.splitlines():
        line = line.strip()
        if line.startswith('# '):
            return line[2:].strip()
        if line:
            break
    return ''


def _done_payload(
    title: str | None,
    meta: dict,
    *,
    reused: bool = False,
    link_id: str | None = None,
) -> dict:
    s3_uri = meta.get("s3_uri") or meta.get("path")
    return {
        "status": "done",
        "title": title,
        "link_id": link_id or meta.get("link_id"),
        "content_key": meta.get("content_key"),
        "s3_uri": s3_uri,
        "path": s3_uri,
        "reused": reused,
        "error": None,
        "error_code": None,
    }


def _error_payload(error: str, error_code: str | None = None) -> dict:
    if error_code is None:
        from storage.service.link_download import normalize_download_error
        error_code, _detail = normalize_download_error(error)
    return {
        "status": "failed",
        "title": None,
        "path": None,
        "error": error,
        "error_code": error_code,
    }


def _upload_markdown_stdin(
    url: str,
    link_id: str,
    activity_id: str | None,
    refresh: bool,
    json_output: bool,
) -> int:
    try:
        content = click.get_text_stream('stdin').read()
        title = _extract_title(content) or None
        meta = api_request("POST", "/api/link/content-meta", json={
            "url": url,
            "link_id": link_id,
            "activity_id": activity_id,
            "content": content,
            "title": title,
            "download_status": "done",
            "force": refresh,
        }).json()
    except Exception as e:
        if json_output:
            click.echo(json.dumps(_error_payload(str(e))))
            return 0
        raise click.ClickException(str(e)) from e
    if json_output:
        click.echo(json.dumps(_done_payload(
            title, meta, reused=bool(meta.get("reused")), link_id=link_id,
        )))
        return 0
    click.echo(f"Reused: {meta.get('s3_uri') or meta.get('content_key')}" if meta.get("reused")
               else f"Saved: {meta.get('s3_uri') or meta.get('content_key')}")
    return 0


def _poll_task(task_id: str) -> dict:
    deadline = time.monotonic() + WAIT_TIMEOUT_SECONDS
    while True:
        task = api_request("GET", f"/api/link/download/tasks/{task_id}").json()
        if task.get("status") in TERMINAL_STATUSES:
            return task
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise Exception(f"Timed out waiting for download task {task_id}")
        time.sleep(min(POLL_INTERVAL_SECONDS, remaining))


def _result_from_task(task: dict) -> dict:
    status = task.get("status")
    if status == "done":
        return _done_payload(
            task.get("title"),
            task,
            reused=bool(task.get("reused", False)),
            link_id=task.get("link_id"),
        )
    if status == "canceled":
        return _error_payload(
            task.get("error_message") or "Download canceled",
            error_code=task.get("error_code") or "interrupted",
        )
    return _error_payload(
        task.get("error_message") or "Download failed",
        error_code=task.get("error_code"),
    )


@click.command('fetch')
@click.argument('url')
@click.option('--page', '-p', type=int, default=1,
              help='Page number (for Bilibili multi-part videos).')
@click.option('--lang', '-l', default='auto',
              help='Preferred subtitle language for YouTube (default: auto selects the '
                   'original uploader track, excluding AI-translated tracks; pass a code '
                   'like en or zh-Hans to force one).')
@click.option('--no-captions', is_flag=True,
              help='Skip the YouTube caption request; metadata only.')
@click.option('--refresh', is_flag=True,
              help='Re-fetch and overwrite existing content for this link. Without it '
                   'existing content is never overwritten (YouTube reuses it before any '
                   'request; other sources hit the overwrite guard).')
@click.option('--json', 'json_output', is_flag=True,
              help='Emit one-line JSON {status,title,link_id,content_key,s3_uri,path,reused,error,error_code} '
                   'on stdout instead of the human "Saved: ..." line. path is the s3:// URI.')
@click.option('--link-id', default=None, help='Existing link_id to write under.')
@click.option('--activity-id', default=None, help='Existing activity_id for per-activity content.')
@click.option('--markdown-stdin', is_flag=True,
              help='Write markdown from stdin verbatim (requires --link-id). Skips source fetch.')
def link_fetch(url: str, page: int, lang: str, no_captions: bool, refresh: bool, json_output: bool, link_id: str | None, activity_id: str | None, markdown_stdin: bool):
    """Fetch URL content and save it as markdown.

    Submits a link download task to the API and waits for it to finish. The
    worker fetches the source and stores content in S3 under
    `lifelog/link/<link_id>/content.md`.

    Source handling is server-side:

    \b
    - mp.weixin.qq.com → WeChat parser
    - bilibili.com    → Bilibili API (server-shared Chrome cookies)
    - youtube.com / youtu.be → YouTube captions (+ oEmbed metadata)
    - x.com / twitter.com → the owner's grok-x search bot
    - other → generic page extractor

    YouTube URLs are canonicalized to `https://youtu.be/<id>` (except `/shorts/`).
    Before fetching, the existing link/content for that video ID is reused when
    present and `--refresh` is not passed: no new visit and no content rewrite.
    `--refresh` allows fetching and overwriting existing content.

    YouTube sends at most one caption discovery request per fetch. `--lang`
    defaults to `auto` (original uploader track first, excluding AI-translated
    tracks); an explicit code overrides it. `--no-captions` skips captions.
    """
    load_dotenv()
    url = normalize_url(url)

    if markdown_stdin:
        if not link_id:
            error = "--markdown-stdin requires --link-id"
            if json_output:
                click.echo(json.dumps(_error_payload(error)))
                return
            raise click.ClickException(error)
        _upload_markdown_stdin(url, link_id, activity_id, refresh, json_output)
        return

    try:
        response = api_request("POST", "/api/link/fetch", json={
            "url": url,
            "page": page,
            "lang": lang,
            "captions": not no_captions,
            "refresh": refresh,
            "link_id": link_id,
            "activity_id": activity_id,
        }).json()
        if response.get("task_id"):
            result = _result_from_task(_poll_task(response["task_id"]))
        elif response.get("status") in TERMINAL_STATUSES:
            result = response
        else:
            result = _error_payload("Unexpected download response")
    except Exception as e:
        if json_output:
            click.echo(json.dumps(_error_payload(str(e))))
            return
        raise click.ClickException(str(e)) from e

    if json_output:
        click.echo(json.dumps(result))
        return
    if result.get("status") == "done":
        if result.get("reused"):
            click.echo(f"Reused: {result.get('s3_uri') or result.get('content_key')}")
        else:
            click.echo(f"Saved: {result.get('s3_uri') or result.get('content_key')}")
        return
    raise click.ClickException(result.get("error") or "Download failed")
