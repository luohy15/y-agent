"""Function-based bot config repository using SQLAlchemy sessions."""

from typing import List, Optional
from storage.entity.bot_config import BotConfigEntity
from storage.entity.dto import BotConfig
from storage.dto.bot import (
    normalize_backends,
    normalize_routes,
    normalize_tier_weights,
    stored_backends_of,
    stored_routes_of,
    subscription_tiers_of,
    tier_weights_of,
)
from storage.database.base import get_db


def _entity_to_dto(entity: BotConfigEntity) -> BotConfig:
    return BotConfig(
        name=entity.name,
        base_url=entity.base_url,
        api_key=entity.api_key,
        api_type=entity.api_type,
        backend=entity.backend,
        backends=stored_backends_of(entity),
        routes=stored_routes_of(entity),
        model=entity.model,
        description=entity.description,
        prompts=entity.prompts,
        max_tokens=entity.max_tokens,
        resume_context_limit=entity.resume_context_limit,
        custom_api_path=entity.custom_api_path,
        tier=entity.tier,
        tiers=tier_weights_of(entity),
        type=entity.type,
        route_weight=entity.route_weight,
        subscription_tiers=subscription_tiers_of(entity),
        enabled=entity.enabled if entity.enabled is not None else True,
        ref_bot_name=entity.ref_bot_name,
        sub_ref_bot_name=entity.sub_ref_bot_name,
        effort_levels=entity.effort_levels,
        effort_evidence=entity.effort_evidence,
        effort_binding=entity.effort_binding,
    )


def _dto_to_entity_fields(config: BotConfig) -> dict:
    tiers = normalize_tier_weights(config.tiers, config.tier, config.route_weight)
    strongest = next(iter(tiers))
    stored, preferred, base_url, model = normalize_backends(
        config.backends, backend=config.backend, api_type=config.api_type,
        base_url=config.base_url, model=config.model,
    )
    fields = dict(
        base_url=base_url,
        api_key=config.api_key,
        api_type=None,
        backend=preferred,
        backends=stored,
        routes=normalize_routes(config.routes),
        model=model,
        description=config.description,
        prompts=config.prompts,
        max_tokens=config.max_tokens,
        resume_context_limit=config.resume_context_limit,
        custom_api_path=config.custom_api_path,
        tier=strongest,
        tiers=tiers,
        type=config.type,
        route_weight=tiers[strongest],
        enabled=config.enabled,
        ref_bot_name=config.ref_bot_name,
    )
    return fields


def list_configs(user_id: int) -> List[BotConfig]:
    with get_db() as session:
        rows = session.query(BotConfigEntity).filter_by(user_id=user_id).all()
        return [_entity_to_dto(row) for row in rows]


_DETAIL_COLUMNS = (
    BotConfigEntity.name,
    BotConfigEntity.enabled,
    BotConfigEntity.ref_bot_name,
    BotConfigEntity.resume_context_limit,
    BotConfigEntity.base_url,
    BotConfigEntity.backend,
    BotConfigEntity.api_type,
    BotConfigEntity.model,
    BotConfigEntity.backends,
    BotConfigEntity.routes,
    BotConfigEntity.enc_version,
)


def _projected_to_dto(session, user_id: int, row) -> BotConfig:
    """Hydrate only the fields chat detail reads (todo 5216).

    Skips api_key, prompts, description and effort_evidence entirely; opens
    only the classified columns detail needs (backends, routes).
    """
    from storage.crypto.orm import open_projected

    backends = open_projected(
        session, user_id=user_id, table="bot_config", column="backends",
        public_id=row.name, enc_version=row.enc_version, value=row.backends,
    )
    routes = open_projected(
        session, user_id=user_id, table="bot_config", column="routes",
        public_id=row.name, enc_version=row.enc_version, value=row.routes,
    )
    config = BotConfig(
        name=row.name,
        base_url=row.base_url,
        backend=row.backend,
        api_type=row.api_type,
        backends=backends,
        routes=routes,
        model=row.model,
        resume_context_limit=row.resume_context_limit,
        enabled=row.enabled if row.enabled is not None else True,
        ref_bot_name=row.ref_bot_name,
    )
    config.backends = stored_backends_of(config)
    config.routes = stored_routes_of(config)
    return config


def get_config_projected(user_id: int, name: str) -> Optional[BotConfig]:
    with get_db() as session:
        row = session.query(*_DETAIL_COLUMNS).filter(
            BotConfigEntity.user_id == user_id,
            BotConfigEntity.name == name,
        ).first()
        return _projected_to_dto(session, user_id, row) if row is not None else None


def list_configs_projected(user_id: int) -> List[BotConfig]:
    with get_db() as session:
        rows = session.query(*_DETAIL_COLUMNS).filter(
            BotConfigEntity.user_id == user_id,
        ).all()
        return [_projected_to_dto(session, user_id, row) for row in rows]


def list_user_ids_with_route_provider(provider: str) -> List[int]:
    """Owners of an enabled bot carrying a valid route from this provider."""
    with get_db() as session:
        rows = session.query(BotConfigEntity).filter(BotConfigEntity.enabled.is_(True)).all()
        user_ids = set()
        for row in rows:
            routes = stored_routes_of(row) or []
            if any(route.get("provider") == provider for route in routes):
                user_ids.add(row.user_id)
        return sorted(user_ids)


def list_all_configs() -> List[BotConfig]:
    """Global inventory for the admin model context-window sync."""
    with get_db() as session:
        return [_entity_to_dto(row) for row in session.query(BotConfigEntity).all()]


def get_config(user_id: int, name: str = "default") -> Optional[BotConfig]:
    with get_db() as session:
        row = session.query(BotConfigEntity).filter_by(user_id=user_id, name=name).first()
        if row:
            return _entity_to_dto(row)
        return None


def set_enabled(user_id: int, name: str, enabled: bool) -> bool:
    """Update only `enabled` on an existing owner/name row.

    Returns False when the row does not exist (never inserts). Returns True
    when the row exists, including when it already has the desired value, in
    which case no other columns are written.
    """
    with get_db() as session:
        entity = session.query(BotConfigEntity).filter_by(user_id=user_id, name=name).first()
        if entity is None:
            return False
        if entity.enabled == enabled:
            return True
        entity.enabled = enabled
        session.flush()
        return True


def set_effort_capability(user_id: int, name: str, levels: Optional[List[str]], evidence: Optional[str]) -> bool:
    from storage.dto.bot import effort_binding

    with get_db() as session:
        entity = (session.query(BotConfigEntity).filter_by(user_id=user_id, name=name)
                  .with_for_update().first())
        if entity is None:
            return False
        entity.effort_levels = levels
        entity.effort_evidence = evidence if levels is not None else None
        entity.effort_binding = effort_binding(entity) if levels is not None else None
        session.flush()
        return True


def set_sub_ref(user_id: int, name: str, target: Optional[str]) -> bool:
    """Update only `sub_ref_bot_name`. Never inserts. Returns False when absent."""
    with get_db() as session:
        entity = (session.query(BotConfigEntity).filter_by(user_id=user_id, name=name)
                  .with_for_update().first())
        if entity is None:
            return False
        entity.sub_ref_bot_name = target
        session.flush()
        return True


def set_subscription_tiers(user_id: int, name: str, tiers: Optional[dict[str, Optional[float]]]) -> bool:
    with get_db() as session:
        entity = (session.query(BotConfigEntity).filter_by(user_id=user_id, name=name)
                  .with_for_update().first())
        if entity is None:
            return False
        entity.subscription_tiers = tiers
        session.flush()
        return True


def add_config(user_id: int, config: BotConfig) -> BotConfig:
    with get_db() as session:
        entity = session.query(BotConfigEntity).filter_by(user_id=user_id, name=config.name).first()
        fields = _dto_to_entity_fields(config)
        if entity:
            for k, v in fields.items():
                setattr(entity, k, v)
        else:
            entity = BotConfigEntity(user_id=user_id, name=config.name, **fields)
            session.add(entity)
        session.flush()
        return config


def delete_config(user_id: int, name: str) -> bool:
    with get_db() as session:
        count = session.query(BotConfigEntity).filter_by(user_id=user_id, name=name).delete()
        session.flush()
        return count > 0


def rename_config(user_id: int, old_name: str, new_name: str) -> bool:
    """Rename a bot config's name, cascading to other bot_config rows that
    point at it via `ref_bot_name` or `sub_ref_bot_name`. Does not touch
    `chat.bot_name` (see `storage.repository.chat.rename_bot_name`).

    Returns False if `old_name` doesn't exist, `new_name` is already taken,
    or `old_name` is the magic "default" bot name.
    """
    if old_name == "default":
        return False
    with get_db() as session:
        entity = session.query(BotConfigEntity).filter_by(user_id=user_id, name=old_name).first()
        if not entity:
            return False
        collision = session.query(BotConfigEntity).filter_by(user_id=user_id, name=new_name).first()
        if collision:
            return False
        entity.name = new_name
        session.query(BotConfigEntity).filter_by(user_id=user_id, ref_bot_name=old_name).update(
            {"ref_bot_name": new_name}
        )
        session.query(BotConfigEntity).filter_by(user_id=user_id, sub_ref_bot_name=old_name).update(
            {"sub_ref_bot_name": new_name}
        )
        session.flush()
        return True
