from analytics import EVENTS, EXPOSURES
from flags_client import FlagsClient
from shop import button_color, complete_purchase, cta_label, price_text


def test_cta_buy_now_variant():
    assert cta_label(FlagsClient({"checkout_cta": "buy_now"}), "u1") == "Buy now"


def test_cta_control_variant():
    assert cta_label(FlagsClient({"checkout_cta": "control_value"}), "u1") == "Proceed to checkout"


def test_exposure_is_recorded_for_the_flag():
    EXPOSURES.clear()
    cta_label(FlagsClient({"checkout_cta": "buy_now"}), "u1")
    assert EXPOSURES == [("checkout_cta", "buy_now")]


def test_purchase_is_tracked_as_a_conversion():
    EVENTS.clear()
    out = complete_purchase(FlagsClient({"checkout_cta": "buy_now"}), "u1", 10.0)
    assert EVENTS == [("purchase", {"user_id": "u1", "amount": 10.0})]
    assert out["label"] == "Buy now" and out["price"] == "10.00 EUR"


def test_other_flag_is_independent():
    assert button_color(FlagsClient({"checkout_cta_v2": True})) == "green"
    assert button_color(FlagsClient()) == "blue"


def test_price_text():
    assert price_text(5) == "5.00 EUR"
