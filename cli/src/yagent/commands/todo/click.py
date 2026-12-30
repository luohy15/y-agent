import click

from .add import todo_add
from .renew import todo_renew
from .audit import todo_audit
from .list import todo_list
from .get import todo_get
from .open import todo_open
from .update import todo_update
from .finish import todo_finish
from .delete import todo_delete
from .activate import todo_activate
from .deactivate import todo_deactivate
from .reopen import todo_reopen
from .status import todo_status
from .hold import todo_hold, todo_wait
from .handle import todo_handle
from .pin import todo_pin, todo_unpin
from .usage import todo_usage
from .claim import todo_claim, todo_release
from .closeout import todo_closeout
from .share import todo_public, todo_share, todo_shared, todo_shares, todo_unshare

@click.group('todo')
def todo_group():
    """Manage todos."""
    pass

todo_group.add_command(todo_add)
todo_group.add_command(todo_list)
todo_group.add_command(todo_get)
todo_group.add_command(todo_open)
todo_group.add_command(todo_update)
todo_group.add_command(todo_finish)
todo_group.add_command(todo_delete)
todo_group.add_command(todo_activate)
todo_group.add_command(todo_deactivate)
todo_group.add_command(todo_reopen)
todo_group.add_command(todo_status)
todo_group.add_command(todo_hold)
todo_group.add_command(todo_wait)
todo_group.add_command(todo_handle)
todo_group.add_command(todo_pin)
todo_group.add_command(todo_unpin)
todo_group.add_command(todo_usage)
todo_group.add_command(todo_claim)
todo_group.add_command(todo_release)
todo_group.add_command(todo_closeout)

todo_group.add_command(todo_renew)
todo_group.add_command(todo_audit)
todo_group.add_command(todo_share)
todo_group.add_command(todo_unshare)
todo_group.add_command(todo_shares)
todo_group.add_command(todo_shared)
todo_group.add_command(todo_public)
