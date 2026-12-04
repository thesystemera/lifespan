from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.health_record import SupplementStack
from models.user import User
from services.health_utils import normalise_name
from services.progress_hub import emit_data_changed
from services.procurement import (
    ProductCriteria,
    RANKING_MODES,
    find_best_value_product,
    get_product_detail,
    get_provider,
    list_saved_recommendations,
    next_best_purchase_options,
    remove_saved_recommendation,
    resolve_enabled_providers,
    save_recommendation,
    search_products_multi,
)
from services.research_service import find_canonical
from services.tracked_entity import resolve_entity_identity

PROCUREMENT_SCHEMAS = [
    {
        "name": "query_procurement",
        "cost": "medium",
        "description": "Read Lifespan's cached product/value layer for the user's selected store (one active provider: iHerb, Vitacost, Myprotein or Chemist Warehouse). Use this for best-value supplement purchases, replacement products for stack items, low-supply next purchases, a single product's full detail, and listing saved purchase picks. The tool returns parsed/cached product facts and ranked candidates; never invent products, prices, doses, serving counts, stock, ratings, or availability beyond this output. For supplement identity, it uses the existing supplement research/suggest cascade and stack canonical keys rather than a separate canonical system. To add or remove a saved purchase pick, use manage_procurement.",
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["search_products", "product_detail", "best_product", "replacement_product", "next_purchases", "saved_recommendations"],
                    "description": "search_products searches the cached/scraped product cache of the user's selected store by raw query. product_detail fetches one product's full cached detail (description, full price, raw facts) by provider_product_id. best_product ranks store candidates for a supplement or chemical form. replacement_product uses an existing stack item as defaults. next_purchases ranks active stack items and includes low-supply context. saved_recommendations lists saved future purchase picks."
                },
                "query": {
                    "type": "string",
                    "description": "Raw product search query for search_products, e.g. 'vitamin c', 'glycine', or 'vitamin k2 mk-7'. Uses the durable cache first, then scrapes and caches on miss."
                },
                "supplement_name": {
                    "type": "string",
                    "description": "Supplement name for best_product or replacement_product."
                },
                "stack_item_id": {
                    "type": "string",
                    "description": "Existing supplement_stack ID for replacement_product when known."
                },
                "provider_product_id": {
                    "type": "string",
                    "description": "Cached provider product ID for product_detail."
                },
                "form": {
                    "type": "string",
                    "description": "Requested supplement chemical form/variant, e.g. MK-7, MK-4, glycinate, citrate, or HCl. Delivery formats such as capsule/powder/tablet are returned as product metadata, not ranking goals."
                },
                "target_dose_mg": {
                    "type": "number",
                    "description": "Target dose in milligrams when known. For mcg, convert before calling: 100mcg = 0.1mg."
                },
                "ranking_mode": {
                    "type": "string",
                    "enum": list(RANKING_MODES),
                    "description": "Ranking lens. overall is Lifespan's primary blend of relevance, price per active amount, review confidence, and dose fit. best_value prioritises price per gram/active amount. best_reviewed prioritises Bayesian review score and confidence. lowest_price is the simple sticker-price sort. relevance prioritises label match."
                },
                "locale": {
                    "type": "string",
                    "description": "Country/locale override such as NZ, AU, US, en-NZ. Defaults to the user's profile country/locale."
                },
                "limit": {
                    "type": "number",
                    "description": "Maximum stack items for next_purchases or candidates to return. Defaults to 12 for next_purchases and 8 for best_product."
                },
                "refresh": {
                    "type": "boolean",
                    "description": "If true, bypass fresh search/detail cache. Use sparingly."
                },
                "cached_only": {
                    "type": "boolean",
                    "description": "If true, rank only products already stored in Lifespan's procurement cache and do not contact the provider."
                },
                "save_top": {
                    "type": "boolean",
                    "description": "For best_product, replacement_product, or next_purchases, also save the top candidate(s) to the purchase panel as a convenience. To save a specific product instead, use manage_procurement action='save'."
                }
            },
            "required": ["action"]
        }
    },
    {
        "name": "manage_procurement",
        "cost": "low",
        "description": "Add or remove a saved purchase pick on the user's procurement panel. Use action='save' to add a cached product from the user's selected store to the panel (it must already exist in the procurement cache - find it first with query_procurement). Use action='remove' to delete a saved pick by its recommendation id from query_procurement action='saved_recommendations'. This is the shopping-cart equivalent for the purchase shortlist; saving the same product again updates the existing pick rather than duplicating it.",
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["save", "remove"],
                    "description": "save adds a cached product to the purchase panel. remove deletes a saved pick by recommendation_id."
                },
                "provider_product_id": {
                    "type": "string",
                    "description": "Cached provider product ID to save when action is save."
                },
                "supplement_name": {
                    "type": "string",
                    "description": "Supplement name this pick is for when action is save."
                },
                "form": {
                    "type": "string",
                    "description": "Requested chemical form/variant to store with the saved pick, e.g. MK-7, glycinate."
                },
                "reason": {
                    "type": "string",
                    "description": "Short user-facing reason to store with a saved recommendation."
                },
                "locale": {
                    "type": "string",
                    "description": "Country/locale override such as NZ, AU, US, en-NZ. Defaults to the user's profile country/locale."
                },
                "recommendation_id": {
                    "type": "string",
                    "description": "Saved recommendation ID to delete when action is remove."
                }
            },
            "required": ["action"]
        }
    },
]

async def _query_procurement(args: dict, user_id: str, db: AsyncSession) -> dict:
    action = args["action"]
    user = await _get_user(user_id, db)
    enabled = await resolve_enabled_providers(db, user, args.get("locale"))
    locale = enabled["locale"]
    providers = enabled["enabled"]
    if action == "search_products":
        query = (args.get("query") or "").strip()
        if len(query) < 2:
            raise ValueError("query is required for search_products")
        return await search_products_multi(db, query, locale, providers, refresh=bool(args.get("refresh")), allow_fetch=not bool(args.get("cached_only")))
    if action == "product_detail":
        provider_product_id = (args.get("provider_product_id") or "").strip()
        if not provider_product_id:
            raise ValueError("provider_product_id is required for product_detail")
        return await get_product_detail(db, provider_product_id, locale, refresh=bool(args.get("refresh")), provider=get_provider(providers[0]))
    if action == "saved_recommendations":
        return await list_saved_recommendations(db, user_id, locale=locale)
    if action == "next_purchases":
        result = await next_best_purchase_options(
            db,
            user,
            locale=locale,
            providers=providers,
            refresh=bool(args.get("refresh")),
            limit=_limit(args.get("limit"), 12, 1, 25),
            ranking_mode=args.get("ranking_mode") or "overall",
        )
        if args.get("save_top"):
            result["saved"] = await _save_top_purchase_recommendations(result, user_id, locale, db)
        return result
    if action == "replacement_product":
        item = await _find_stack_item(args, user_id, db)
        criteria = ProductCriteria(
            item_name=item.supplement_name,
            canonical_name=item.canonical_name or item.supplement_name,
            canonical_key=item.canonical_key or normalise_name(item.canonical_name or item.supplement_name),
            requested_form=args.get("form") or item.form,
            target_dose_mg=args.get("target_dose_mg") if args.get("target_dose_mg") is not None else (float(item.dose_mg) if item.dose_mg is not None else None),
            ranking_mode=args.get("ranking_mode") or "overall",
            locale=locale,
        )
        result = await find_best_value_product(
            db,
            criteria,
            providers=providers,
            refresh=bool(args.get("refresh")),
            allow_fetch=not bool(args.get("cached_only")),
            limit=_limit(args.get("limit"), 8, 1, 20),
        )
        result["stack_item"] = _stack_item_to_dict(item)
        if args.get("save_top"):
            result["saved"] = await _save_top_candidate(result, user_id, locale, db)
        return result
    if action == "best_product":
        supplement_name = (args.get("supplement_name") or "").strip()
        if len(supplement_name) < 2:
            raise ValueError("supplement_name is required for best_product")
        identity = await resolve_entity_identity(supplement_name, "supplements", db, find_canonical)
        result = await find_best_value_product(
            db,
            ProductCriteria(
                item_name=supplement_name,
                canonical_name=identity["canonical_name"],
                canonical_key=identity["canonical_key"],
                aliases=tuple((identity.get("research_preview") or {}).get("aliases") or []),
                requested_form=args.get("form"),
                target_dose_mg=args.get("target_dose_mg"),
                ranking_mode=args.get("ranking_mode") or "overall",
                locale=locale,
            ),
            providers=providers,
            refresh=bool(args.get("refresh")),
            allow_fetch=not bool(args.get("cached_only")),
            limit=_limit(args.get("limit"), 8, 1, 20),
        )
        result["identity_source"] = identity["identity_source"]
        if args.get("save_top"):
            result["saved"] = await _save_top_candidate(result, user_id, locale, db)
        return result
    raise ValueError("Unknown procurement query action")

async def _manage_procurement(args: dict, user_id: str, db: AsyncSession) -> dict:
    action = args["action"]
    user = await _get_user(user_id, db)
    enabled = await resolve_enabled_providers(db, user, args.get("locale"))
    if action == "save":
        return await _save_explicit_recommendation(args, user_id, enabled["locale"], enabled["enabled"][0], db)
    if action == "remove":
        recommendation_id = (args.get("recommendation_id") or "").strip()
        if not recommendation_id:
            raise ValueError("recommendation_id is required for remove")
        result = await remove_saved_recommendation(db, user_id, recommendation_id)
        await emit_data_changed(user_id, {"procurement"})
        return result
    raise ValueError("action must be save or remove")

async def _get_user(user_id: str, db: AsyncSession) -> User:
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if not user:
        raise ValueError("User not found")
    return user

async def _find_stack_item(args: dict, user_id: str, db: AsyncSession) -> SupplementStack:
    stack_item_id = args.get("stack_item_id")
    if stack_item_id:
        try:
            parsed_id = UUID(str(stack_item_id))
        except (ValueError, TypeError):
            parsed_id = None
        if parsed_id:
            result = await db.execute(
                select(SupplementStack).where(
                    SupplementStack.id == parsed_id,
                    SupplementStack.user_id == user_id,
                )
            )
            row = result.scalar_one_or_none()
            if row:
                return row
    name = (args.get("supplement_name") or "").strip()
    if len(name) < 2:
        raise ValueError("supplement_name or stack_item_id is required for replacement_product")
    norm = normalise_name(name)
    result = await db.execute(
        select(SupplementStack)
        .where(SupplementStack.user_id == user_id, SupplementStack.stopped_at.is_(None))
        .order_by(SupplementStack.created_at.desc())
    )
    rows = result.scalars().all()
    for row in rows:
        keys = [
            normalise_name(row.supplement_name),
            normalise_name(row.canonical_name or ""),
            row.canonical_key or "",
        ]
        if norm in keys or any(norm and (norm in key or key in norm) for key in keys if key):
            return row
    raise ValueError(f"No active supplement stack item matched '{name}'")

async def _save_top_candidate(result: dict, user_id: str, locale: str, db: AsyncSession) -> dict | None:
    candidate = result.get("top_candidate")
    if not candidate:
        return None
    product = candidate.get("product") or {}
    criteria = result.get("criteria") or {}
    saved = await save_recommendation(
        db,
        user_id=user_id,
        provider_product_id=product["provider_product_id"],
        provider=product["provider"],
        locale=locale,
        item_name=criteria.get("item_name") or criteria.get("canonical_name") or product.get("title"),
        canonical_name=criteria.get("canonical_name"),
        canonical_key=criteria.get("canonical_key"),
        requested_form=criteria.get("requested_form"),
        reason=candidate.get("reason"),
        ranking_snapshot=candidate,
        source="chat",
    )
    await emit_data_changed(user_id, {"procurement"})
    return saved

async def _save_top_purchase_recommendations(result: dict, user_id: str, locale: str, db: AsyncSession) -> list[dict]:
    saved = []
    for recommendation in result.get("recommendations") or []:
        item = recommendation.get("stack_item") or {}
        candidate = recommendation.get("top_candidate")
        if not candidate:
            continue
        product = candidate.get("product") or {}
        saved.append(await save_recommendation(
            db,
            user_id=user_id,
            provider_product_id=product["provider_product_id"],
            provider=product["provider"],
            locale=locale,
            item_name=item.get("item_name") or product.get("title"),
            canonical_name=item.get("canonical_name"),
            canonical_key=item.get("canonical_key"),
            requested_form=item.get("form"),
            reason=candidate.get("reason"),
            ranking_snapshot=candidate,
            source="chat",
        ))
    if saved:
        await emit_data_changed(user_id, {"procurement"})
    return saved

async def _save_explicit_recommendation(args: dict, user_id: str, locale: str, provider: str, db: AsyncSession) -> dict:
    product_id = (args.get("provider_product_id") or "").strip()
    supplement_name = (args.get("supplement_name") or "").strip()
    if not product_id or not supplement_name:
        raise ValueError("provider_product_id and supplement_name are required")
    identity = await resolve_entity_identity(supplement_name, "supplements", db, find_canonical)
    saved = await save_recommendation(
        db,
        user_id=user_id,
        provider_product_id=product_id,
        provider=provider,
        locale=locale,
        item_name=supplement_name,
        canonical_name=identity["canonical_name"],
        canonical_key=identity["canonical_key"],
        requested_form=args.get("form"),
        reason=args.get("reason"),
        ranking_snapshot=None,
        source="chat",
    )
    await emit_data_changed(user_id, {"procurement"})
    return saved

def _stack_item_to_dict(item: SupplementStack) -> dict:
    return {
        "id": str(item.id),
        "supplement_name": item.supplement_name,
        "canonical_name": item.canonical_name,
        "canonical_key": item.canonical_key,
        "brand": item.brand,
        "form": item.form,
        "dose_mg": float(item.dose_mg) if item.dose_mg is not None else None,
        "frequency": item.frequency,
        "quantity": item.quantity,
        "purchase_date": item.purchase_date.isoformat() if item.purchase_date else None,
        "started_at": item.started_at.isoformat() if item.started_at else None,
    }

def _limit(value, default: int, minimum: int, maximum: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = default
    return max(minimum, min(maximum, parsed))

PROCUREMENT_HANDLERS = {
    "query_procurement": _query_procurement,
    "manage_procurement": _manage_procurement,
}