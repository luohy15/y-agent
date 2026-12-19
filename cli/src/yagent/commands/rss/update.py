import click

from yagent.api_client import api_request


@click.command("update")
@click.argument("rss_feed_id")
@click.option("--title", "-t", default=None, help="New feed title")
@click.option(
    "--type", "-T", "feed_type",
    type=click.Choice(["rss", "scrape", "x"]),
    default=None,
    help="Switch feed type. 'x' expects the existing URL to be an X profile. "
         "When switching to 'scrape', supply --item-selector.",
)
@click.option("--item-selector", default=None, help="(scrape) CSS selector matching each item")
@click.option("--title-selector", default=None, help="(scrape) CSS selector for item title within item")
@click.option("--link-selector", default=None, help="(scrape) CSS selector for item link within item")
@click.option("--link-attr", default=None, help="(scrape) attribute holding the link URL (default: href)")
@click.option("--date-selector", default=None, help="(scrape) CSS selector for item date within item")
@click.option("--date-attr", default=None, help="(scrape) attribute holding the date value")
@click.option("--date-format", default=None, help="(scrape) strptime format for the date string")
@click.option(
    "--resolve-wechat-original/--no-resolve-wechat-original",
    "resolve_wechat_original", default=None,
    help="(scrape) rewrite new items to their canonical original WeChat article link",
)
@click.option(
    "--reset-x-since", is_flag=True, default=False,
    help="(x) clear the stored since_id so the next poll re-reads the latest posts "
         "(used to backfill thread order onto existing rows).",
)
def rss_update(rss_feed_id, title, feed_type, item_selector, title_selector, link_selector,
               link_attr, date_selector, date_attr, date_format, resolve_wechat_original,
               reset_x_since):
    """Update an existing RSS feed (title, type, scrape selectors)."""
    payload = {"rss_feed_id": rss_feed_id}
    if title is not None:
        payload["title"] = title
    if feed_type is not None:
        payload["feed_type"] = feed_type

    scrape_opts = [
        ("item_selector", item_selector),
        ("title_selector", title_selector),
        ("link_selector", link_selector),
        ("link_attr", link_attr),
        ("date_selector", date_selector),
        ("date_attr", date_attr),
        ("date_format", date_format),
    ]
    cfg = {k: v for k, v in scrape_opts if v}
    has_scrape_update = bool(cfg) or resolve_wechat_original is not None
    if reset_x_since:
        if has_scrape_update:
            raise click.UsageError(
                "--reset-x-since cannot be combined with scrape options"
            )
        feeds = api_request("GET", "/api/rss-feed/list").json()
        feed = next((f for f in feeds if f["rss_feed_id"] == rss_feed_id), None)
        if feed is None:
            raise click.ClickException(f"feed not found: {rss_feed_id}")
        if (feed.get("feed_type") or "rss") != "x":
            raise click.UsageError(f"feed {rss_feed_id} is not an X feed")
        payload["scrape_config"] = {
            k: v for k, v in (feed.get("scrape_config") or {}).items()
            if k != "x_since_id"
        }
    elif has_scrape_update:
        if feed_type in ("rss", "x"):
            raise click.UsageError(
                f"scrape selector options cannot be combined with --type {feed_type}"
            )
        feeds = api_request("GET", "/api/rss-feed/list").json()
        feed = next((f for f in feeds if f["rss_feed_id"] == rss_feed_id), None)
        if feed is None:
            raise click.ClickException(f"feed not found: {rss_feed_id}")
        merged = dict(feed.get("scrape_config") or {})
        merged.update(cfg)
        if resolve_wechat_original is not None:
            merged["resolve_wechat_original"] = resolve_wechat_original
        payload["scrape_config"] = merged
    elif feed_type == "scrape":
        raise click.UsageError(
            "switching to --type scrape requires at least --item-selector"
        )

    if len(payload) == 1:
        raise click.UsageError(
            "nothing to update; pass --title, --type, scrape selectors, or --reset-x-since"
        )

    resp = api_request("POST", "/api/rss-feed/update", json=payload)
    feed = resp.json()
    label = feed.get("title") or feed["url"]
    click.echo(f"Updated feed '{label}' ({feed['rss_feed_id']}, type={feed.get('feed_type') or 'rss'})")
