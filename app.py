"""Web interface for the NSE contract snapshot checker."""

from datetime import datetime

import streamlit as st

from check_nse_contracts import IST, compare_snapshots


def clear_comparison():
    st.session_state.pop("comparison", None)


st.set_page_config(page_title="NSE Contract Check")
st.title("NSE Contract Check")
st.write("Compare a candidate NSE F&O contract file with the last trusted snapshot before importing it into FinX.")

previous_column, current_column = st.columns(2)
with previous_column:
    previous = st.file_uploader("Previous snapshot", type="txt", on_change=clear_comparison)
with current_column:
    current = st.file_uploader("Current snapshot", type="txt", on_change=clear_comparison)

as_of = st.date_input(
    "Session date (IST)",
    value=datetime.now(IST).date(),
    key="session_date",
    help="Missing contracts that expire on or after this date can trigger a review.",
    on_change=clear_comparison,
)

if st.button("Compare snapshots", type="primary", disabled=previous is None or current is None):
    with st.spinner("Comparing snapshots…"):
        st.session_state.comparison = compare_snapshots(
            previous.getvalue(),
            current.getvalue(),
            previous_name=previous.name,
            current_name=current.name,
            as_of=as_of,
        )

result = st.session_state.get("comparison")
if result is not None:
    st.subheader("Change detected" if result.changed else "Identical files")
    if result.needs_review:
        st.warning("Import check needs review. See the alerts in the summary below.")
    else:
        st.success("No comparison alerts.")

    summary_column, csv_column = st.columns(2)
    with summary_column:
        st.download_button("Download summary", result.summary, "summary.txt", "text/plain", on_click="ignore")
    with csv_column:
        st.download_button("Download futures CSV", result.futures_csv, "futures_changes.csv", "text/csv", on_click="ignore")

    st.code(result.summary, language=None, wrap_lines=True)
