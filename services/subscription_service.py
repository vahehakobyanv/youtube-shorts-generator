import logging
import os

import stripe

from utils.db import get_connection

logger = logging.getLogger(__name__)

STRIPE_API_KEY = os.environ.get("STRIPE_API_KEY", "")
STRIPE_WEBHOOK_SECRET = os.environ.get("STRIPE_WEBHOOK_SECRET", "")
STRIPE_PRICE_ID = os.environ.get("STRIPE_PRICE_ID", "")
BASE_URL = os.environ.get("APP_BASE_URL", "http://localhost:8000")

PLAN_FREE = "free"
PLAN_PRO = "pro"
VALID_PLANS = (PLAN_FREE, PLAN_PRO)


class SubscriptionError(Exception):
    """Raised when subscription operations fail."""


def _require_config(*names: str) -> None:
    missing = [n for n in names if not globals().get(n)]
    if missing:
        raise SubscriptionError(
            f"Stripe is not configured: missing {', '.join(missing)}"
        )


def get_user_plan(email: str) -> str:
    if not email:
        return PLAN_FREE
    with get_connection() as conn:
        row = conn.execute(
            "SELECT plan FROM users WHERE email = ?", (email.lower(),)
        ).fetchone()
    return row[0] if row else PLAN_FREE


def set_user_plan(
    email: str,
    plan: str,
    customer_id: str | None = None,
    subscription_id: str | None = None,
) -> None:
    if plan not in VALID_PLANS:
        raise SubscriptionError(f"Invalid plan: {plan}")
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO users (email, plan, stripe_customer_id, stripe_subscription_id)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(email) DO UPDATE SET
                plan = excluded.plan,
                stripe_customer_id = COALESCE(
                    excluded.stripe_customer_id, users.stripe_customer_id
                ),
                stripe_subscription_id = COALESCE(
                    excluded.stripe_subscription_id, users.stripe_subscription_id
                )
            """,
            (email.lower(), plan, customer_id, subscription_id),
        )
        conn.commit()
    logger.info("Set plan=%s for %s", plan, email)


def create_checkout_session(email: str) -> str:
    """Create a Stripe Checkout session for the Pro monthly plan and return
    the hosted checkout URL."""
    if not email or "@" not in email:
        raise SubscriptionError("A valid email is required")
    _require_config("STRIPE_API_KEY", "STRIPE_PRICE_ID")

    stripe.api_key = STRIPE_API_KEY
    try:
        session = stripe.checkout.Session.create(
            mode="subscription",
            customer_email=email,
            line_items=[{"price": STRIPE_PRICE_ID, "quantity": 1}],
            success_url=f"{BASE_URL}/?checkout=success",
            cancel_url=f"{BASE_URL}/?checkout=cancel",
            metadata={"email": email.lower()},
        )
    except stripe.StripeError as exc:
        logger.exception("Stripe checkout creation failed")
        raise SubscriptionError(f"Stripe error: {exc}") from exc

    if not session.url:
        raise SubscriptionError("Stripe did not return a checkout URL")
    return session.url


def handle_webhook(payload: bytes, signature: str) -> dict:
    """Verify and apply a Stripe webhook event. Returns a short ack dict."""
    _require_config("STRIPE_API_KEY", "STRIPE_WEBHOOK_SECRET")
    stripe.api_key = STRIPE_API_KEY

    try:
        event = stripe.Webhook.construct_event(
            payload, signature, STRIPE_WEBHOOK_SECRET
        )
    except (ValueError, stripe.SignatureVerificationError) as exc:
        raise SubscriptionError(f"Invalid webhook signature: {exc}") from exc

    event_type = event["type"]
    data = event["data"]["object"]
    logger.info("Stripe webhook received: %s", event_type)

    if event_type == "checkout.session.completed":
        email = (data.get("metadata") or {}).get("email") or data.get("customer_email")
        if email:
            set_user_plan(
                email,
                PLAN_PRO,
                customer_id=data.get("customer"),
                subscription_id=data.get("subscription"),
            )
    elif event_type in (
        "customer.subscription.deleted",
        "customer.subscription.paused",
    ):
        subscription_id = data.get("id")
        if subscription_id:
            with get_connection() as conn:
                row = conn.execute(
                    "SELECT email FROM users WHERE stripe_subscription_id = ?",
                    (subscription_id,),
                ).fetchone()
            if row:
                set_user_plan(row[0], PLAN_FREE)

    return {"event": event_type, "handled": True}
