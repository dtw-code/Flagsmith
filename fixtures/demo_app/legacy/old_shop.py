"""Legacy code kept for reference. Excluded from cleanup (see cleanup.yaml)."""


def old_label(flags):
    return "Buy now" if flags.get_feature_value("checkout_cta") == "buy_now" else "Checkout"
