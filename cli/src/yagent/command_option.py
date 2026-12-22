import importlib

import click
from storage.global_config import load_global_config

from yagent.commands.module._lazy import (
    LazyCommandProxy,
    LazyGroupProxy,
    LazyModuleGroup,
)

CONTEXT_SETTINGS = dict(help_option_names=['-h', '--help'])


@click.group(cls=LazyModuleGroup, context_settings=CONTEXT_SETTINGS)
def cli():
    """Personal command-line toolkit."""
    load_global_config()


# Built-in commands stay lightweight until resolved: `y --help` must not import
# heavy command modules (or their sqlalchemy/boto3 dependencies). Each entry is
# (command name, module path, export attribute, is_group, first-line help).
_BUILTIN_COMMANDS = (
    ("init", "yagent.commands.init", "init", False,
     "Initialize y-agent configuration with required settings."),
    ("login", "yagent.commands.login", "login", False,
     "Authenticate with Google via the web app."),
    ("logout", "yagent.commands.logout", "logout", False,
     "Remove stored authentication credentials."),
    ("chat", "yagent.commands.chat.click", "chat_group", True,
     "Chat with AI models."),
    ("todo", "yagent.commands.todo.click", "todo_group", True,
     "Manage todos."),
    ("calendar", "yagent.commands.calendar.click", "calendar_group", True,
     "Manage calendar events."),
    ("link", "yagent.commands.link.click", "link_group", True,
     "Manage saved links."),
    ("image", "yagent.commands.image.click", "image_group", True,
     "Image manipulation tools."),
    ("pdf", "yagent.commands.pdf.click", "pdf_group", True,
     "PDF tools."),
    ("entity", "yagent.commands.entity.click", "entity_group", True,
     "Manage entities (knowledge-graph nodes)."),
    ("assoc", "yagent.commands.assoc", "assoc_group", True,
     "Associate resources with a todo."),
    ("unassoc", "yagent.commands.assoc", "unassoc_group", True,
     "Remove resource associations from a todo."),
    ("reminder", "yagent.commands.reminder.click", "reminder_group", True,
     "Manage reminders."),
    ("routine", "yagent.commands.routine.click", "routine_group", True,
     "Manage scheduled routines (cron-style auto-fired chats)."),
    ("english", "yagent.commands.english.click", "english_group", True,
     "Manage English vocabulary."),
    ("rss", "yagent.commands.rss.click", "rss_group", True,
     "Manage RSS feeds."),
    ("trace", "yagent.commands.trace.click", "trace_group", True,
     "Manage todo chat shares."),
    ("telegram", "yagent.commands.telegram.click", "telegram_group", True,
     "Send Telegram messages via the y-agent API."),
    ("wechat", "yagent.commands.wechat.click", "wechat_group", True,
     "Bind your own WeChat bot, or operate the relay bridge."),
    ("gateway", "yagent.commands.gateway.click", "gateway_group", True,
     "Send notifications, inspect delivery stats, and manage IM channel bindings."),
    ("tenant-encryption", "yagent.commands.tenant_encryption",
     "tenant_encryption_group", True,
     "Inspect or crypto-shred tenant keys. Enabling a tenant is refused."),
    ("usage", "yagent.commands.usage.click", "usage_group", True,
     "Provider usage: daily + hourly token/cost ingestion (sync/backfill) plus"),
    ("module", "yagent.commands.module.click", "module_group", True,
     "Manage hot-loadable backend modules (create, publish, version, rollback)."),
    ("node", "yagent.commands.node.click", "node_group", True,
     "Manage execution nodes (vm_config rows)."),
    ("skills", "yagent.commands.skills.click", "skills_group", True,
     "List, check, export and publish the self-contained agents kernel tree."),
    ("access", "yagent.commands.access.click", "access_group", True,
     "List, approve, and inventory homepage admission."),
    ("preference", "yagent.commands.preference.click", "preference_group", True,
     "Read or set your personal preferences."),
    ("overview", "yagent.commands.overview", "overview", False,
     "Show a one-screen read-only overview of recent traces and chats."),
)


def _command_loader(module_path: str, attr: str):
    def load():
        module = importlib.import_module(module_path)
        return getattr(module, attr)

    return load


# Register commands
for _name, _module, _attr, _is_group, _help_line in _BUILTIN_COMMANDS:
    _loader = _command_loader(_module, _attr)
    _proxy_cls = LazyGroupProxy if _is_group else LazyCommandProxy
    cli.add_command(_proxy_cls(_name, _loader, help=_help_line))
