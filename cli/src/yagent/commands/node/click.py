import json
import re
import shlex
from pathlib import Path

import click

from yagent.api_client import api_request


def _nodes():
    return api_request('GET', '/api/vm-config/list').json()


def _print_node(node: dict) -> None:
    click.echo(json.dumps(node, ensure_ascii=False, indent=2))


@click.group('node')
def node_group():
    """Manage execution nodes (vm_config rows).

    `default` is the orchestrator and SSH jump anchor. Other rows are chat-only
    targets reached through it; `y chat --on <name>` picks one, but chat
    dispatch to non-default nodes is temporarily disabled.
    """


@node_group.command('list')
def node_list():
    """List nodes, default first."""
    nodes = _nodes()
    if not nodes:
        click.echo('no nodes configured')
        return
    headers = ('NAME', 'PLATFORM', 'NAMESPACE', 'ENABLED', 'AUTH', 'ADDRESS', 'WORK_DIR')
    rows = [
        (
            node.get('name', ''),
            node.get('platform') or 'linux',
            node.get('namespace') or 'default',
            'yes' if node.get('enabled', True) else 'no',
            node.get('auth_mode') or 'relay',
            node.get('vm_name', ''),
            node.get('work_dir', ''),
        )
        for node in nodes
    ]
    widths = [max(len(str(row[i])) for row in (headers, *rows)) for i in range(len(headers))]
    for row in (headers, *rows):
        click.echo('  '.join(str(value).ljust(widths[i]) for i, value in enumerate(row)).rstrip())


@node_group.command('show')
@click.argument('name')
def node_show(name):
    """Show one node as JSON. SSH keys are never printed."""
    for node in _nodes():
        if node.get('name') == name:
            _print_node(node)
            return
    raise click.ClickException(f'unknown node: {name}')


@node_group.command('add')
@click.argument('name')
@click.option('--host', required=True, help='SSH host (tailnet IP or DNS name).')
@click.option('--user', required=True, help='SSH user on the node.')
@click.option('--port', default=22, type=click.IntRange(1, 65535), show_default=True)
@click.option('--platform', type=click.Choice(['linux', 'darwin']), default='linux', show_default=True,
              help='Derives binaries and PATH on the node.')
@click.option('--namespace', type=str, default=None,
              help='Retired legacy display label (deprecated). Accepted for old clients; '
                   'omit to keep the stored value. It no longer selects published files.')
@click.option('--key-file', type=click.Path(exists=True, dir_okay=False, path_type=Path),
              help='Private key for this node. Omit to inherit the default node key.')
@click.option('--inherit-key', is_flag=True, help='Explicitly inherit the default node key.')
@click.option('--work-dir', default='', help='Default workspace on the node.')
@click.option('--auth-mode', type=click.Choice(['relay', 'subscription']),
              help='How claude authenticates on this node. Omit to keep the stored mode.')
@click.option('--ec2-instance-id', help='EC2 instance ID. Omit to preserve.')
@click.option('--ec2-region', help='EC2 region. Omit to preserve.')
@click.option('--idle-guard', default=None,
              help='Command run over SSH before hibernation; exit 0 means the node has no work of '
                   'its own. shlex-split to argv. Omit to preserve, pass "" to clear.')
def node_add(name, host, user, port, platform, namespace, key_file, inherit_key, work_dir, auth_mode,
             ec2_instance_id, ec2_region, idle_guard):
    """Create or update a non-default node. No deploy is needed."""
    if key_file and inherit_key:
        raise click.UsageError('choose --key-file or --inherit-key, not both')
    if namespace not in (None, '', 'default') and (
            namespace in ('personal', 'work') or not re.fullmatch(r'[a-z][a-z0-9_-]{0,63}', namespace)):
        raise click.UsageError('namespace must be empty, default, or a namespace token; personal and work are retired')
    payload = {
        'name': name,
        'vm_name': f'ssh:{user}@{host}:{port}',
        'platform': platform,
        'work_dir': work_dir,
    }
    if namespace is not None:
        click.echo('Deprecation: --namespace is retired and no longer selects published files.', err=True)
        payload['namespace'] = None if namespace in ('', 'default') else namespace
    if auth_mode:
        payload['auth_mode'] = auth_mode
    if ec2_instance_id is not None:
        payload['ec2_instance_id'] = ec2_instance_id
    if ec2_region is not None:
        payload['ec2_region'] = ec2_region
    if idle_guard is not None:
        payload['idle_guard'] = shlex.split(idle_guard)
    if key_file:
        payload['api_token'] = key_file.read_text()
    node = api_request('POST', '/api/vm-config', json=payload).json()
    _print_node(node)


def _set_enabled(name: str, enabled: bool) -> None:
    verb = 'enable' if enabled else 'disable'
    _print_node(api_request('POST', f'/api/vm-config/{name}/{verb}').json())


@node_group.command('enable')
@click.argument('name')
def node_enable(name):
    """Allow new chats on this node."""
    _set_enabled(name, True)


@node_group.command('disable')
@click.argument('name')
def node_disable(name):
    """Stop new chats on this node; existing chats still stop and monitor."""
    _set_enabled(name, False)
