from pathlib import Path
import json
import subprocess
import tarfile

import click

from agent import agents_inventory, agents_publish


SOURCE_HELP = f'Kernel source tree; default {agents_publish.KERNEL_DEFAULT}.'
DENYLIST_HELP = f'Leak-scan patterns; default {agents_publish.DEFAULT_DENYLIST}.'


def _retired_namespace(namespace):
    if namespace is not None:
        raise click.UsageError(
            '--namespace is retired: y skills publishes the kernel tree directly; '
            'use --source, --node, --host, or --local-target')


def _retired_full_tree(full_tree):
    if full_tree:
        raise click.UsageError(
            '--full-tree is retired: the kernel tree is always the full kernel')


@click.group('skills')
def skills_group():
    """List, check, export and publish the self-contained agents kernel tree.

    `list` prints a read-only inventory of skills and commands in the kernel
    and user zones. A kernel is validated from --source (default
    /Users/roy/luohy15/.agents) with its entrypoint, VERSION, CHANGELOG.md,
    leak scan and reference closure. Name and version checks reject symlinks,
    caches and same-version digest changes. Publish is dry-run by default;
    --run uploads the single kernel archive and installs it on the selected
    SSH targets.
    """


@skills_group.command('list')
@click.option('--source', type=click.Path(path_type=Path), default=None,
              help='Kernel zone path; limits the inventory to the kernel zone (default: both zones).')
@click.option('--user', type=click.Path(path_type=Path), default=None,
              help='User zone path; limits the inventory to the user zone (default: both zones).')
@click.option('--json', 'as_json', is_flag=True,
              help='Emit structured {"entries": [...]} JSON instead of lines.')
def skills_list(source, user, as_json):
    """List skills and commands from the kernel and user zones without writing."""
    if source is None and user is None:
        source = agents_publish.default_kernel_path()
        user = agents_publish.default_user_path()
    try:
        entries = agents_inventory.list_entries(source, user)
    except (OSError, ValueError) as error:
        raise click.ClickException(str(error)) from error
    if as_json:
        click.echo(json.dumps({"entries": entries}, ensure_ascii=False, indent=2))
        return
    for entry in entries:
        description = entry['description'] or '-'
        click.echo(f"{entry['zone']}\t{entry['kind']}\t{entry['name']}\t{description}")


@skills_group.command('check')
@click.option('--source', type=click.Path(path_type=Path),
              default=lambda: agents_publish.default_kernel_path(), help=SOURCE_HELP)
@click.option('--denylist', type=click.Path(path_type=Path), default=None,
              help=DENYLIST_HELP)
@click.option('--effective', type=click.Path(path_type=Path), default=None,
              help='Compare this effective tree with the kernel source. Stale when the digest differs.')
@click.option('--namespace', type=str, default=None, hidden=True)
def skills_check(source, denylist, effective, namespace):
    """Validate the kernel tree against the source and build without writing."""
    _retired_namespace(namespace)
    try:
        result = agents_publish.assemble(source, denylist=denylist)
        click.echo(result['summary'])
        if effective is not None:
            fresh = agents_publish.assess_freshness(source, effective, denylist=denylist)
            if not fresh['source_fresh'] or not fresh['entrypoint_match'] or not fresh['effective_match']:
                raise ValueError(
                    'stale effective tree: source_digest mismatch '
                    f"(entrypoint_match={fresh['entrypoint_match']})"
                )
            click.echo('effective=fresh')
    except (OSError, ValueError, tarfile.TarError) as error:
        raise click.ClickException(str(error)) from error


@skills_group.command('export')
@click.option('--source', type=click.Path(path_type=Path),
              default=lambda: agents_publish.default_kernel_path(), help=SOURCE_HELP)
@click.option('--out', required=True, type=click.Path(path_type=Path))
@click.option('--denylist', type=click.Path(path_type=Path), default=None,
              help=DENYLIST_HELP)
@click.option('--namespace', type=str, default=None, hidden=True)
def skills_export(source, out, denylist, namespace):
    """Export the validated kernel tree to --out."""
    _retired_namespace(namespace)
    try:
        result = agents_publish.export_kernel(source, out, denylist=denylist)
    except (OSError, ValueError, tarfile.TarError) as error:
        raise click.ClickException(str(error)) from error
    click.echo(result['summary'])
    click.echo(f"status={result['status']}")


def _one_delivery(local_target, node, host):
    chosen = [name for name, value in
              (('--local-target', local_target), ('--node', bool(node)), ('--host', host)) if value]
    if len(chosen) > 1:
        raise click.UsageError('choose only one of --node, --host, or --local-target')


@skills_group.command('publish')
@click.option('--run', is_flag=True, help='Upload the kernel archive and install on target nodes.')
@click.option('--dry-run', is_flag=True, help='Validate and build only (the default).')
@click.option('--source', type=click.Path(path_type=Path),
              default=lambda: agents_publish.default_kernel_path(), help=SOURCE_HELP)
@click.option('--denylist', type=click.Path(path_type=Path), default=None,
              help=DENYLIST_HELP)
@click.option('--node', multiple=True, help='SSH-config alias target. Default: mac only.')
@click.option('--host', type=str, default=None, help='SSH-config alias of one target node.')
@click.option('--local-target', type=click.Path(path_type=Path),
              help='Write the kernel tree locally only; no upload or SSH.')
@click.option('--namespace', type=str, default=None, hidden=True)
@click.option('--full-tree', is_flag=True, hidden=True)
def skills_publish(run, dry_run, source, denylist, node, host, local_target, namespace, full_tree):
    """Publish the kernel tree.

    Dry-run validates and builds only, never uploads or writes a target.
    macmini must be selected explicitly. Node SSH keys remain in SSH config.
    """
    _retired_namespace(namespace)
    _retired_full_tree(full_tree)
    if run and dry_run:
        raise click.UsageError('choose --run or --dry-run, not both')
    _one_delivery(local_target, node, host)
    try:
        if local_target:
            result = (agents_publish.assemble(source, denylist=denylist, out=local_target)
                      if run else agents_publish.assemble(source, denylist=denylist))
            click.echo(result['summary'])
            if run:
                click.echo(f"target={Path(local_target).expanduser().absolute()}")
                click.echo(f"status={result['status']}")
            else:
                click.echo('Dry-run: no target write')
            return
        targets = [host] if host else list(node) if node else ['mac']
        for target in targets:
            agents_publish.publish_alias(target)
        result = agents_publish.assemble(source, denylist=denylist)
        click.echo(result['summary'])
        click.echo('targets=' + ','.join(targets))
        if not run:
            click.echo('Dry-run: no upload or target write')
            return
        agents_publish.publish_archives(result['archive'], targets)
    except (OSError, ValueError, tarfile.TarError, subprocess.CalledProcessError) as error:
        raise click.ClickException(str(error)) from error
