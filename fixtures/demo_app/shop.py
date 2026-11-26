"""Checkout logic for the demo shop."""
from analytics import track_event, track_exposure
from constants import CHECKOUT_CTA_FLAG, CURRENCY
from flags_client import FlagsClient


def cta_label(flags: FlagsClient, user_id: str) -> str:
    """Text on the checkout button."""
    variant = flags.get_feature_value(CHECKOUT_CTA_FLAG)
    track_exposure(CHECKOUT_CTA_FLAG, variant)
    if variant == "buy_now":
        return "Buy now"
    return "Proceed to checkout"


def button_color(flags: FlagsClient) -> str:
    """A different flag with a similar name: it is not part of any cleanup of checkout_cta."""
    if flags.is_feature_enabled("checkout_cta_v2"):
        return "green"
    return "blue"


def price_text(amount: float) -> str:
    # NOTE: the checkout_cta experiment does not change prices; this comment is a decoy for flag cleanup.
    return f"{amount:.2f} {CURRENCY}"


def complete_purchase(flags: FlagsClient, user_id: str, amount: float) -> dict:
    track_event("purchase", user_id=user_id, amount=amount)
    return {"label": cta_label(flags, user_id), "color": button_color(flags), "price": price_text(amount)}
