"""Streamlit front end for the demo shop (run with `streamlit run app.py`)."""
from flags_client import FlagsClient
from shop import complete_purchase


def main():
    import streamlit as st
    flags = FlagsClient({"checkout_cta": "buy_now"})
    st.title("Demo shop")
    order = complete_purchase(flags, "demo-user", 19.9)
    st.button(order["label"])
    st.caption(order["price"])


if __name__ == "__main__":
    main()
