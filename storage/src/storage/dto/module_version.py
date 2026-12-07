import json
from dataclasses import dataclass
from typing import Dict, Optional


def _tag_carriers_list(raw: str) -> list:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return []
    if not isinstance(parsed, list):
        return []
    return [item for item in parsed if isinstance(item, str)]


@dataclass
class ModuleVersion:
    version_id: str
    module_id: str
    version_no: int
    ui_sha256: Optional[str] = None
    ui_storage_key: Optional[str] = None
    api_sha256: Optional[str] = None
    api_storage_key: Optional[str] = None
    label: Optional[str] = None
    label_zhs: Optional[str] = None
    icon: Optional[str] = None
    min_host_version: int = 1
    min_backend_version: Optional[int] = None
    dispatch_scope: str = "maintainer"
    ui_surfaces: str = "panel"
    tag_carriers: str = "[]"
    ui_public: bool = False
    source_digest: Optional[str] = None
    built_at: Optional[str] = None
    description: Optional[str] = None
    trace_id: Optional[str] = None
    source_commit: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    created_at_unix: Optional[int] = None
    updated_at_unix: Optional[int] = None

    @classmethod
    def from_dict(cls, data: Dict) -> 'ModuleVersion':
        return cls(
            version_id=data['version_id'],
            module_id=data['module_id'],
            version_no=data['version_no'],
            ui_sha256=data.get('ui_sha256'),
            ui_storage_key=data.get('ui_storage_key'),
            api_sha256=data.get('api_sha256'),
            api_storage_key=data.get('api_storage_key'),
            label=data.get('label'),
            label_zhs=data.get('label_zhs'),
            icon=data.get('icon'),
            min_host_version=data.get('min_host_version', 1),
            min_backend_version=data.get('min_backend_version'),
            dispatch_scope=data.get('dispatch_scope', 'maintainer'),
            ui_surfaces=data.get('ui_surfaces', 'panel'),
            tag_carriers=data.get('tag_carriers', '[]'),
            ui_public=data.get('ui_public', False),
            source_digest=data.get('source_digest'),
            built_at=data.get('built_at'),
            description=data.get('description'),
            trace_id=data.get('trace_id'),
            source_commit=data.get('source_commit'),
            created_at=data.get('created_at'),
            updated_at=data.get('updated_at'),
            created_at_unix=data.get('created_at_unix'),
            updated_at_unix=data.get('updated_at_unix'),
        )

    def to_dict(self) -> Dict:
        result = {
            'version_id': self.version_id,
            'module_id': self.module_id,
            'version_no': self.version_no,
            'ui_sha256': self.ui_sha256,
            'ui_storage_key': self.ui_storage_key,
            'api_sha256': self.api_sha256,
            'api_storage_key': self.api_storage_key,
            'label': self.label,
            'label_zhs': self.label_zhs,
            'icon': self.icon,
            'min_host_version': self.min_host_version,
            'min_backend_version': self.min_backend_version,
            'dispatch_scope': self.dispatch_scope,
            'ui_surfaces': self.ui_surfaces,
            'tag_carriers': _tag_carriers_list(self.tag_carriers),
            'ui_public': self.ui_public,
            'source_digest': self.source_digest,
            'built_at': self.built_at,
            'description': self.description,
            'trace_id': self.trace_id,
            'source_commit': self.source_commit,
        }
        if self.created_at is not None:
            result['created_at'] = self.created_at
        if self.updated_at is not None:
            result['updated_at'] = self.updated_at
        if self.created_at_unix is not None:
            result['created_at_unix'] = self.created_at_unix
        if self.updated_at_unix is not None:
            result['updated_at_unix'] = self.updated_at_unix
        return result
