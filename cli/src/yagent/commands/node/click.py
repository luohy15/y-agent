import json
import re
import shlex
from pathlib import Path

import click

from yagent.api_client import api_request
from yagent.commands.node.maintenance import (
    node_health,
    node_rollback,
    node_upgrade,
)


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


@node_group.command('provision')
@click.argument('user')
@click.option('--dry-run', is_flag=True, help='Print the provisioning plan; write nothing to AWS, DB, or the node.')
@click.option('--mode', type=click.Choice(['tenant', 'developer']), default='tenant', show_default=True,
              help='Tenant nodes have no DB credentials; developer nodes keep the RDS/DB path.')
@click.option('--revision', default=None,
              help='Full 40-hex node code SHA. Default: the control-plane REVISION.')
@click.option('--region', default=None, help='EC2 region (default: us-east-1).')
@click.option('--instance-type', default=None, help='Instance type (default: t3.small).')
@click.option('--volume-size', type=click.IntRange(min=1), default=None,
              help='Encrypted gp3 root volume GiB (default: 32).')
def node_provision(user, dry_run, mode, revision, region, instance_type, volume_size):
    """Provision or reconcile the default EC2 node for USER.

    Maintainer-only. This runs on the default node with the maintainer AWS
    profile, creates or reuses the per-user instance/SG/ed25519 key, initializes
    the node over the control-plane SSH jump, and registers vm_config. --dry-run
    performs read-only discovery and writes nothing.
    """
    from agent.node_provision import ProvisionError, provision_node

    try:
        result = provision_node(
            user,
            dry_run=dry_run,
            mode=mode,
            revision=revision,
            region=region,
            instance_type=instance_type,
            volume_size=volume_size,
        )
    except ProvisionError as exc:
        raise click.ClickException(str(exc)) from exc
    status = 'planned' if result.get('dry_run') else 'provisioned'
    click.echo(
        f"status={status} user_id={result['user_id']} mode={result['mode']} "
        f"revision={result['revision']}"
    )

@node_group.command('audit')
@click.option('--user', 'user', default=None, help='Target user public id or internal id.')
@click.option('--node', default=None, help='Node name (default: all).')
@click.option('--action', default=None, help='Lifecycle action (e.g. provision, upgrade, destroy).')
@click.option('--limit', default=100, type=click.IntRange(1, 500), show_default=True)
def node_audit(user, node, action, limit):
    """List append-only node lifecycle audit events (maintainer only)."""
    params = {'limit': limit}
    if user is not None:
        params['user'] = user
    if node:
        params['node'] = node
    if action:
        params['action'] = action
    response = api_request('GET', '/api/node-lifecycle/audit', params=params).json()
    click.echo(json.dumps(response, ensure_ascii=False, indent=2))


@node_group.command('quota')
def node_quota():
    """Reconcile per-user node quotas, cost tags and estimated monthly cost (maintainer only)."""
    report = api_request('GET', '/api/node-lifecycle/quota').json()
    click.echo(json.dumps(report, ensure_ascii=False, indent=2))
    violations = report.get('violations') or []
    if violations:
        raise click.ClickException(f'{len(violations)} node quota violation(s)')


@node_group.command('destroy')
@click.option('--user', required=True, help='Target user public id or internal id.')
@click.option('--dry-run', is_flag=True, help='List every resource that would be deleted; mutate nothing.')
@click.option('--confirm', is_flag=True, help='Confirm irreversible termination and cleanup.')
@click.option('--keep-snapshot', is_flag=True,
              help='Snapshot attached EBS volumes before termination (default: no snapshot).')
@click.option('--actor', default=None,
              help='Audit actor identity. Defaults to the maintainer/Y_USER_ID environment.')
def node_destroy(user, dry_run, confirm, keep_snapshot, actor):
    """Irreversibly destroy a user's default EC2 node (maintainer only).

    Runs locally with the maintainer AWS profile: disables entry, refuses while
    chats/processes are running, terminates the instance and removes dedicated
    security groups, key pair, RDS ingress rules and the vm_config row.
    """
    import os

    from dotenv import load_dotenv

    load_dotenv()
    if not os.getenv('DATABASE_URL'):
        workspace = os.getenv('Y_AGENT_WORKSPACE')
        if workspace:
            env_file = Path(workspace) / 'code' / 'y-agent' / '.env'
            if env_file.exists():
                load_dotenv(env_file)
    from agent.node_destroy import (
        DestroyFailed,
        DestroyRefused,
        destroy_default_node,
        resolve_actor,
        resolve_target_user,
    )
    try:
        actor_label = resolve_actor(actor)
        user_id, public_id = resolve_target_user(user)
        result = destroy_default_node(
            actor_label,
            user_id,
            user_public_id=public_id,
            dry_run=dry_run,
            confirm=confirm,
            keep_snapshot=keep_snapshot,
        )
    except DestroyRefused as exc:
        raise click.ClickException(f'refused: {exc}') from exc
    except DestroyFailed as exc:
        raise click.ClickException(f'failed: {exc}') from exc
    click.echo(json.dumps(result, ensure_ascii=False, indent=2))


node_group.add_command(node_upgrade)
node_group.add_command(node_rollback)
node_group.add_command(node_health)
