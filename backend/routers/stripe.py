import asyncio
import json
import uuid

import stripe

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import get_settings
from db.database import get_db
from models.user import User
from routers.auth import get_current_user
from services import logger

router = APIRouter(prefix="/stripe", tags=["stripe"])

settings = get_settings()
stripe.api_key = settings.STRIPE_SECRET_KEY

_PREMIUM_SUBSCRIPTION_STATUSES = {"active", "trialing", "past_due"}

@router.get("/key")
async def get_stripe_key():
    return JSONResponse({"publishableKey": settings.STRIPE_PUBLISHABLE_KEY})

@router.post("/create-checkout-session")
async def create_checkout_session(
    current_user: User = Depends(get_current_user),
):
    try:
        checkout_session = await asyncio.to_thread(
            stripe.checkout.Session.create,
            payment_method_types=["card"],
            line_items=[{
                "price": settings.STRIPE_PRICE_ID,
                "quantity": 1,
            }],
            mode="subscription",
            success_url=f"{settings.FRONTEND_URL.rstrip('/')}/?checkout=success",
            cancel_url=f"{settings.FRONTEND_URL.rstrip('/')}/?checkout=cancelled",
            client_reference_id=str(current_user.id),
        )
        logger.info("Checkout session %s created for user %s", checkout_session.id, current_user.id)
        return JSONResponse({"id": checkout_session.id})
    except stripe.CardError as e:
        logger.error("Stripe card error: %s", e)
        return JSONResponse({"error": str(e)}, status_code=403)
    except (ValueError, stripe.StripeError) as e:
        logger.error("Stripe checkout error: %s", e)
        return JSONResponse({"error": str(e)}, status_code=500)

@router.post("/portal")
async def create_portal_session(
    current_user: User = Depends(get_current_user),
):
    if not current_user.stripe_customer_id:
        return JSONResponse({"error": "No Stripe customer linked"}, status_code=400)

    try:
        portal_session = await asyncio.to_thread(
            stripe.billing_portal.Session.create,
            customer=current_user.stripe_customer_id,
            return_url=f"{settings.FRONTEND_URL.rstrip('/')}/",
        )
        logger.info("Portal session created for user %s", current_user.id)
        return JSONResponse({"url": portal_session.url})
    except (ValueError, stripe.StripeError) as e:
        logger.error("Stripe portal error: %s", e)
        return JSONResponse({"error": str(e)}, status_code=500)

@router.post("/webhook")
async def stripe_webhook(request: Request, db: AsyncSession = Depends(get_db)):
    endpoint_secret = settings.STRIPE_WEBHOOK_SECRET
    if not endpoint_secret:
        logger.error("Stripe webhook rejected: STRIPE_WEBHOOK_SECRET is not configured")
        return JSONResponse({"error": "Webhook not configured"}, status_code=503)

    payload = await request.body()
    sig_header = request.headers.get("Stripe-Signature")
    if not sig_header:
        return JSONResponse({"error": "Missing signature"}, status_code=400)

    try:
        stripe.WebhookSignature.verify_header(payload.decode("utf-8"), sig_header, endpoint_secret, stripe.Webhook.DEFAULT_TOLERANCE)
        event = json.loads(payload)
    except (ValueError, UnicodeDecodeError):
        logger.error("Stripe webhook: invalid payload")
        return JSONResponse({"error": "Invalid payload"}, status_code=400)
    except stripe.SignatureVerificationError:
        logger.error("Stripe webhook: invalid signature")
        return JSONResponse({"error": "Invalid signature"}, status_code=400)

    event_type = event.get("type")
    event_obj = (event.get("data") or {}).get("object") or {}

    if event_type == "checkout.session.completed":
        await _handle_checkout_completed(event_obj, db)
    elif event_type == "customer.subscription.deleted":
        await _handle_subscription_deleted(event_obj, db)
    elif event_type == "customer.subscription.updated":
        await _handle_subscription_updated(event_obj, db)
    elif event_type == "invoice.payment_failed":
        logger.warning("Invoice payment failed for customer %s", event_obj.get("customer"))

    logger.info("Stripe webhook handled: %s", event_type)
    return JSONResponse({"status": "success"})

async def _handle_checkout_completed(session, db: AsyncSession):
    if session.get("mode") != "subscription" or session.get("payment_status") not in ("paid", "no_payment_required"):
        return
    try:
        user_id = uuid.UUID(str(session.get("client_reference_id") or ""))
    except ValueError:
        return
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if not user:
        return
    user.tier = "premium"
    user.stripe_customer_id = session.get("customer")
    await db.commit()
    logger.info("User %s upgraded to premium (stripe customer %s)", user_id, session.get("customer"))

async def _handle_subscription_deleted(subscription, db: AsyncSession):
    customer_id = subscription.get("customer")
    if not customer_id:
        return
    result = await db.execute(select(User).where(User.stripe_customer_id == customer_id))
    user = result.scalar_one_or_none()
    if not user:
        return
    user.tier = "free"
    await db.commit()
    logger.info("User %s subscription cancelled, downgraded to free", user.id)

async def _handle_subscription_updated(subscription, db: AsyncSession):
    customer_id = subscription.get("customer")
    status = subscription.get("status")
    if not customer_id or not status:
        return
    result = await db.execute(select(User).where(User.stripe_customer_id == customer_id))
    user = result.scalar_one_or_none()
    if not user:
        return
    tier = "premium" if status in _PREMIUM_SUBSCRIPTION_STATUSES else "free"
    if user.tier != tier:
        user.tier = tier
        await db.commit()
        logger.info("User %s tier set to %s via subscription status %s", user.id, tier, status)