"""
Admin-only Streamlit dashboard for the NGO Notifier.
Features: password gate, Add Donor form, Excel/CSV bulk import,
          Template management, Event scheduling, and Notification Logs view.

Run with:  streamlit run app.py
"""

import os
import re
from datetime import date, datetime, time, timedelta

import pandas as pd
import streamlit as st
from dotenv import load_dotenv
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import joinedload

from database import Donor, Event, NotificationLog, SessionLocal, Template, init_db
from notifier import send_event
from utils import PREVIEW_SAMPLE, SUPPORTED_PLACEHOLDERS, render_template

# ---------------------------------------------------------------------------
# 0. Bootstrap
# ---------------------------------------------------------------------------
load_dotenv(override=True)  # override=True ensures .env always wins over system env vars

# Try to initialise the DB; if the connection fails, show a friendly error
# instead of a blank white screen.
try:
    init_db()
except Exception as _db_init_err:
    st.set_page_config(page_title="NGO Notifier — DB Error", page_icon="❌")
    st.error("### ❌ Cannot connect to the database")
    st.markdown(
        f"""
**Error:** `{_db_init_err}`

**Common fixes:**
1. Your **Neon / Supabase project may be suspended** — log in to [console.neon.tech](https://console.neon.tech), open your project and wait ~5 seconds for it to wake up, then refresh this page.
2. Check that `DATABASE_URL` in your `.env` file is correct and starts with `postgresql://`.
3. Make sure you have an active internet connection.
        """
    )
    st.stop()   # don't render anything else

st.set_page_config(
    page_title="NGO Notifier — Admin",
    page_icon="📢",
    layout="wide",
)

# ---------------------------------------------------------------------------
# 1. Helpers
# ---------------------------------------------------------------------------

EMAIL_REGEX = re.compile(r"^[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}$")


def is_valid_email(email: str) -> bool:
    """Return True if email matches a basic RFC-style pattern."""
    return bool(EMAIL_REGEX.match(email))


def get_app_password() -> str:
    """
    Read APP_PASSWORD from st.secrets (Streamlit Cloud) first,
    then fall back to the .env / environment variable.
    Returns an empty string if neither is set.
    """
    try:
        return st.secrets["APP_PASSWORD"]
    except (KeyError, FileNotFoundError):
        return os.getenv("APP_PASSWORD", "")


# Sample CSV that users can download as a template before uploading their own file.
# Encoded to bytes so st.download_button can serve it directly.
SAMPLE_CSV_BYTES = (
    "name,email,phone\n"
    "Jane Doe,jane@example.com,9876543210\n"
    "Raj Kumar,raj@example.com,\n"
    "Priya Mehta,priya@example.org,9123456789\n"
).encode("utf-8")


# ---------------------------------------------------------------------------
# 2. Password gate
# ---------------------------------------------------------------------------

def show_login() -> None:
    """Render the password gate. Sets st.session_state.logged_in on success."""
    st.title("🔒 NGO Notifier — Admin Login")
    st.caption("This tool is for NGO staff only.")

    with st.form("login_form"):
        password = st.text_input("Password", type="password")
        submitted = st.form_submit_button("Log in")

    if submitted:
        correct = get_app_password()
        if not correct:
            st.error("APP_PASSWORD is not set. Add it to your .env file.")
        elif password == correct:
            st.session_state.logged_in = True
            st.rerun()          # re-render immediately to show the dashboard
        else:
            st.error("Incorrect password. Please try again.")


# Guard: if not logged in, show only the login screen and stop.
if not st.session_state.get("logged_in", False):
    show_login()
    st.stop()   # nothing below this line executes until login succeeds

# ---------------------------------------------------------------------------
# 3. Sidebar — navigation + logout
# ---------------------------------------------------------------------------

with st.sidebar:
    st.title("📢 NGO Notifier")
    st.markdown("---")
    page = st.radio(
        "Navigate",
        ["🧑‍🤝‍🧑 Donors", "📝 Templates", "📅 Events", "📋 Logs"],
        label_visibility="collapsed",
    )
    st.markdown("---")
    if st.button("🚪 Logout", use_container_width=True):
        st.session_state.logged_in = False
        st.rerun()

# Strip the emoji prefix so we can compare cleanly
active_page = page.split(" ", 1)[1]   # e.g. "Donors", "Templates", …

# ---------------------------------------------------------------------------
# 4. Donors page
# ---------------------------------------------------------------------------

def _read_upload(uploaded_file) -> pd.DataFrame | None:
    """
    Read a CSV or Excel upload into a DataFrame.
    Returns None and shows st.error if reading fails.
    """
    try:
        if uploaded_file.name.endswith(".xlsx"):
            return pd.read_excel(uploaded_file)
        return pd.read_csv(uploaded_file)
    except Exception as exc:
        st.error(f"Could not read file: {exc}")
        return None


def bulk_import_section() -> None:
    """
    Expander with a full CSV/Excel bulk-import workflow:
      1. Download sample template
      2. Upload file → validate columns → preview first 10 rows
      3. Confirm → validate every row → insert to DB
      4. Summary card + downloadable skipped-rows CSV
    """
    with st.expander("📤 Bulk Import from CSV / Excel"):

        # ── Sample template download ───────────────────────────────────────
        st.download_button(
            label="⬇️ Download Sample Template (CSV)",
            data=SAMPLE_CSV_BYTES,
            file_name="donor_import_template.csv",
            mime="text/csv",
            help="Use this file as a starting point. Keep the column headers exactly as-is.",
        )
        st.caption("Required columns: **name**, **email** · Optional: **phone**")
        st.markdown("---")

        # ── File uploader ──────────────────────────────────────────────────
        uploaded = st.file_uploader(
            "Choose a file to import",
            type=["csv", "xlsx"],
            # key ties the widget to session state so we can detect file changes
            key="bulk_uploader",
        )

        # Clear any previous import result when the user swaps to a new file.
        # We detect "new file" by tracking a (name, size) fingerprint.
        file_fingerprint = (
            f"{uploaded.name}_{uploaded.size}" if uploaded else None
        )
        if st.session_state.get("bulk_file_fingerprint") != file_fingerprint:
            st.session_state.pop("bulk_import_result", None)
            st.session_state["bulk_file_fingerprint"] = file_fingerprint

        if uploaded is None:
            return

        # ── Read & validate columns ────────────────────────────────────────
        df = _read_upload(uploaded)
        if df is None:
            return  # error already shown inside _read_upload

        # Normalise headers: strip whitespace, lowercase
        df.columns = [str(c).strip().lower() for c in df.columns]

        missing_cols = [c for c in ("name", "email") if c not in df.columns]
        if missing_cols:
            st.error(
                f"File is missing required column(s): **{', '.join(missing_cols)}**. "
                "Please check the sample template above."
            )
            return

        # ── Preview ────────────────────────────────────────────────────────
        st.markdown(f"**Preview** (showing first 10 of {len(df)} rows):")
        st.dataframe(df.head(10), use_container_width=True, hide_index=True)

        # ── Confirm button ─────────────────────────────────────────────────
        # We only run the import once per file (guard with session_state flag).
        already_imported = "bulk_import_result" in st.session_state
        if not already_imported:
            if st.button("✅ Confirm & Import All Rows", type="primary"):
                result = _run_bulk_import(df)
                st.session_state["bulk_import_result"] = result
                st.rerun()   # re-render to show the summary below

        # ── Results summary (persisted in session_state) ───────────────────
        if "bulk_import_result" in st.session_state:
            res = st.session_state["bulk_import_result"]
            added      = res["added"]
            dupes      = res["duplicates"]
            invalids   = res["invalid"]
            skipped_df = res["skipped_df"]

            # Colour-coded metric strip
            m1, m2, m3 = st.columns(3)
            m1.metric("✅ Added",             added)
            m2.metric("⚠️ Skipped (duplicate)", len(dupes))
            m3.metric("❌ Invalid / errored",   len(invalids))

            if added > 0:
                st.success(f"**{added}** donor(s) imported successfully.")
            if len(dupes) + len(invalids) > 0:
                st.warning(
                    f"**{len(dupes) + len(invalids)}** row(s) were skipped. "
                    "Download the report below to review them."
                )
                csv_bytes = skipped_df.to_csv(index=False).encode("utf-8")
                st.download_button(
                    label="⬇️ Download Skipped Rows (CSV)",
                    data=csv_bytes,
                    file_name="skipped_donors.csv",
                    mime="text/csv",
                )

            # Allow a fresh import by clearing the result
            if st.button("🔄 Import another file"):
                st.session_state.pop("bulk_import_result", None)
                st.session_state.pop("bulk_file_fingerprint", None)
                st.rerun()


def _run_bulk_import(df: pd.DataFrame) -> dict:
    """
    Iterate over every row, validate it, and attempt a DB insert.

    Returns a dict with:
      added       – count of successfully inserted rows
      duplicates  – list of row dicts that hit a UNIQUE email conflict
      invalid     – list of row dicts that failed validation or a DB error
      skipped_df  – combined DataFrame of duplicates + invalid rows (with a 'reason' column)
    """
    added      = 0
    duplicates = []
    invalid    = []

    for _, row in df.iterrows():
        # Pull and clean each field; treat pandas NaN as empty string
        name  = str(row.get("name",  "")).strip()
        email = str(row.get("email", "")).strip().lower()
        phone = str(row.get("phone", "")).strip() if "phone" in df.columns else ""

        # Convert "nan" strings (pandas reads empty cells this way) to None
        phone = None if not phone or phone.lower() == "nan" else phone

        # --- Row-level validation ---
        if not name or not email or email == "nan":
            invalid.append({**row.to_dict(), "reason": "Missing name or email"})
            continue
        if not is_valid_email(email):
            invalid.append({**row.to_dict(), "reason": f"Invalid email format: {email}"})
            continue

        # --- Attempt DB insert ---
        try:
            with SessionLocal() as db:
                db.add(Donor(name=name, email=email, phone=phone))
                db.commit()
            added += 1
        except IntegrityError:
            # UNIQUE constraint on email was violated — this is a duplicate
            duplicates.append({**row.to_dict(), "reason": "Duplicate email already in database"})
        except SQLAlchemyError as exc:
            invalid.append({**row.to_dict(), "reason": f"Database error: {exc}"})

    # Combine skipped rows into one DataFrame for the download button
    skipped_df = pd.DataFrame(duplicates + invalid) if (duplicates or invalid) else pd.DataFrame()

    return {
        "added":      added,
        "duplicates": duplicates,
        "invalid":    invalid,
        "skipped_df": skipped_df,
    }



def donors_page() -> None:
    """Full Donors management page: Add form + live table with toggle/edit."""
    st.header("🧑‍🤝‍🧑 Donors")

    # ── 4a. Add Donor form ─────────────────────────────────────────────────
    with st.expander("➕ Add New Donor", expanded=True):
        with st.form("add_donor_form", clear_on_submit=True):
            col1, col2 = st.columns(2)
            name  = col1.text_input("Full Name *")
            email = col2.text_input("Email Address *")
            phone = st.text_input("Phone (optional)")
            submitted = st.form_submit_button("Add Donor")

        if submitted:
            # --- Validate ---
            name  = name.strip()
            email = email.strip().lower()
            phone = phone.strip() or None   # store None if blank

            errors = []
            if not name:
                errors.append("Name is required.")
            if not email:
                errors.append("Email is required.")
            elif not is_valid_email(email):
                errors.append(f"**{email}** doesn't look like a valid email address.")

            if errors:
                for err in errors:
                    st.error(err)
            else:
                # --- Save to DB ---
                try:
                    with SessionLocal() as db:
                        donor = Donor(name=name, email=email, phone=phone)
                        db.add(donor)
                        db.commit()
                    st.success(f"✅ Donor **{name}** (`{email}`) added successfully!")
                    st.rerun()   # refresh the table below
                except IntegrityError:
                    # Triggered by the UNIQUE constraint on email
                    st.warning(
                        f"⚠️ A donor with email **{email}** already exists. "
                        "No duplicate was created."
                    )
                except SQLAlchemyError as exc:
                    st.error(f"Database error: {exc}")

    st.markdown("---")

    # ── 4b. Bulk Import ────────────────────────────────────────────────────
    bulk_import_section()

    st.markdown("---")

    # ── 4c. Donor table ────────────────────────────────────────────────────
    st.subheader("All Donors")

    try:
        with SessionLocal() as db:
            donors = db.query(Donor).order_by(Donor.created_at.desc()).all()
    except SQLAlchemyError as exc:
        st.error(f"Could not load donors: {exc}")
        return

    if not donors:
        st.info("No donors yet. Add one above!")
        return

    # Build a display DataFrame
    rows = [
        {
            "ID":        d.id,
            "Name":      d.name,
            "Email":     d.email,
            "Phone":     d.phone or "—",
            "Active":    d.is_active,
            "Added":     d.created_at.strftime("%d %b %Y") if d.created_at else "—",
        }
        for d in donors
    ]
    df = pd.DataFrame(rows)

    # Show the table (non-editable display)
    st.dataframe(df, use_container_width=True, hide_index=True)

    st.markdown("---")
    st.subheader("Edit / Toggle a Donor")

    # Dropdown to pick a donor by name + email
    donor_options = {f"{d.name} ({d.email})": d for d in donors}
    selected_label = st.selectbox("Select donor", list(donor_options.keys()))
    selected: Donor = donor_options[selected_label]

    col_edit, col_toggle = st.columns(2)

    # ── Toggle active/inactive ──────────────────────────────────────────
    with col_toggle:
        current_status = "Active ✅" if selected.is_active else "Inactive ⛔"
        action_label   = "Deactivate" if selected.is_active else "Activate"
        st.markdown(f"**Status:** {current_status}")
        if st.button(f"{action_label} this donor", use_container_width=True):
            try:
                with SessionLocal() as db:
                    donor_row = db.get(Donor, selected.id)
                    donor_row.is_active = not donor_row.is_active
                    db.commit()
                st.success(f"Donor **{selected.name}** is now {'active' if not selected.is_active else 'inactive'}.")
                st.rerun()
            except SQLAlchemyError as exc:
                st.error(f"Could not update donor: {exc}")

    # ── Inline edit (name & phone only; email is the unique key) ────────
    with col_edit:
        with st.form(f"edit_donor_{selected.id}"):
            new_name  = st.text_input("Name",  value=selected.name)
            new_phone = st.text_input("Phone", value=selected.phone or "")
            save = st.form_submit_button("Save changes")

        if save:
            new_name  = new_name.strip()
            new_phone = new_phone.strip() or None
            if not new_name:
                st.error("Name cannot be empty.")
            else:
                try:
                    with SessionLocal() as db:
                        donor_row = db.get(Donor, selected.id)
                        donor_row.name  = new_name
                        donor_row.phone = new_phone
                        db.commit()
                    st.success("Changes saved!")
                    st.rerun()
                except SQLAlchemyError as exc:
                    st.error(f"Could not save changes: {exc}")


# ---------------------------------------------------------------------------
# 5. Stub pages (to be implemented in future tasks)
# ---------------------------------------------------------------------------

def templates_page() -> None:
    """Full Templates management page: create, preview, edit, delete."""
    st.header("📝 Templates")

    PLACEHOLDER_HELP = (
        "Supported placeholders: "
        + "  ".join(f"`{p}`" for p in SUPPORTED_PLACEHOLDERS)
        + " — filled automatically when sending reminders."
    )

    # ── Helper: render live preview column ─────────────────────────────────
    def _show_preview(subject_key: str, body_key: str) -> None:
        """Read current widget values from session_state and show a preview."""
        subj = st.session_state.get(subject_key, "") or "*(empty)*"
        body = st.session_state.get(body_key, "")   or "*(empty)*"
        st.markdown("**📧 Live Preview**")
        st.markdown(
            f"**Subject:** {render_template(subj, **PREVIEW_SAMPLE)}"
        )
        st.markdown("---")
        st.markdown(render_template(body, **PREVIEW_SAMPLE))
        st.caption(
            "Sample values → "
            + ", ".join(f"{k}=*{v}*" for k, v in PREVIEW_SAMPLE.items())
        )

    # ── Create New Template ────────────────────────────────────────────────
    with st.expander("➕ Create New Template", expanded=True):
        c_form, c_prev = st.columns([3, 2])

        with c_form:
            st.caption(PLACEHOLDER_HELP)
            st.text_input(
                "Template Title *",
                key="nt_title",
                placeholder="e.g. Event Reminder",
            )
            st.text_input(
                "Email Subject *",
                key="nt_subject",
                placeholder="e.g. Join us for {event_name} on {event_date}!",
            )
            st.text_area(
                "Email Body *",
                key="nt_body",
                height=180,
                placeholder=(
                    "Hi {name},\n\n"
                    "We'd love to see you at {event_name} on {event_date}.\n\n"
                    "Warm regards,\nThe NGO Team"
                ),
            )

        with c_prev:
            _show_preview("nt_subject", "nt_body")

        if st.button("💾 Save Template", key="btn_save_new"):
            title   = (st.session_state.get("nt_title")   or "").strip()
            subject = (st.session_state.get("nt_subject") or "").strip()
            body    = (st.session_state.get("nt_body")    or "").strip()

            if not title or not subject or not body:
                st.error("All three fields (Title, Subject, Body) are required.")
            else:
                try:
                    with SessionLocal() as db:
                        db.add(Template(title=title, subject=subject, body=body))
                        db.commit()
                    st.success(f"✅ Template **{title}** saved!")
                    # Clear the create form fields
                    for k in ("nt_title", "nt_subject", "nt_body"):
                        st.session_state.pop(k, None)
                    st.rerun()
                except SQLAlchemyError as exc:
                    st.error(f"Database error: {exc}")

    st.markdown("---")

    # ── Load all templates + linked event counts ───────────────────────────
    try:
        with SessionLocal() as db:
            templates = db.query(Template).order_by(Template.id).all()
            # Count how many events reference each template (to block delete)
            event_counts: dict[int, int] = {
                t.id: db.query(Event).filter(Event.template_id == t.id).count()
                for t in templates
            }
    except SQLAlchemyError as exc:
        st.error(f"Could not load templates: {exc}")
        return

    if not templates:
        st.info("No templates yet. Create one above!")
        return

    st.subheader(f"All Templates ({len(templates)})")

    # ── Template cards ─────────────────────────────────────────────────────
    for tmpl in templates:
        with st.expander(f"📄 {tmpl.title}", expanded=False):
            info_col, btn_col = st.columns([5, 1])

            with info_col:
                st.markdown(f"**Subject:** {tmpl.subject}")
                st.markdown("**Body:**")
                # st.code preserves whitespace and is easy to read
                st.code(tmpl.body, language=None)

            with btn_col:
                # Edit button — sets editing session key and reruns
                if st.button("✏️ Edit", key=f"btn_edit_{tmpl.id}", use_container_width=True):
                    # Clear any stale edit state from a previous session
                    for k in (
                        f"et_title_{tmpl.id}",
                        f"et_subject_{tmpl.id}",
                        f"et_body_{tmpl.id}",
                    ):
                        st.session_state.pop(k, None)
                    st.session_state["editing_template_id"] = tmpl.id
                    st.rerun()

                linked = event_counts.get(tmpl.id, 0)
                if linked > 0:
                    # Disabled with tooltip explaining why
                    st.button(
                        "🗑️ Delete",
                        key=f"btn_del_{tmpl.id}",
                        use_container_width=True,
                        disabled=True,
                        help=f"Cannot delete — this template is linked to {linked} event(s). "
                             "Remove those events first.",
                    )
                else:
                    if st.button(
                        "🗑️ Delete",
                        key=f"btn_del_{tmpl.id}",
                        use_container_width=True,
                    ):
                        st.session_state[f"confirm_del_{tmpl.id}"] = True

            # Inline delete confirmation (shown inside the same expander)
            if st.session_state.get(f"confirm_del_{tmpl.id}"):
                st.warning(
                    f"⚠️ Delete **{tmpl.title}**? This cannot be undone."
                )
                y_col, n_col = st.columns(2)
                if y_col.button("Yes, delete", key=f"btn_yes_del_{tmpl.id}", type="primary"):
                    try:
                        with SessionLocal() as db:
                            row = db.get(Template, tmpl.id)
                            if row:
                                db.delete(row)
                                db.commit()
                        st.success("Template deleted.")
                        st.session_state.pop(f"confirm_del_{tmpl.id}", None)
                        st.rerun()
                    except SQLAlchemyError as exc:
                        st.error(f"Delete failed: {exc}")
                if n_col.button("Cancel", key=f"btn_no_del_{tmpl.id}"):
                    st.session_state.pop(f"confirm_del_{tmpl.id}", None)
                    st.rerun()

    # ── Edit panel (shown at page bottom, controlled by session_state) ─────
    editing_id = st.session_state.get("editing_template_id")
    if not editing_id:
        return

    tmpl_to_edit = next((t for t in templates if t.id == editing_id), None)
    if tmpl_to_edit is None:
        st.session_state.pop("editing_template_id", None)
        st.rerun()
        return

    st.markdown("---")
    st.subheader(f"✏️ Editing: {tmpl_to_edit.title}")

    # Seed session_state with current DB values on first open
    if f"et_title_{editing_id}" not in st.session_state:
        st.session_state[f"et_title_{editing_id}"]   = tmpl_to_edit.title
        st.session_state[f"et_subject_{editing_id}"] = tmpl_to_edit.subject
        st.session_state[f"et_body_{editing_id}"]    = tmpl_to_edit.body

    e_form, e_prev = st.columns([3, 2])

    with e_form:
        st.caption(PLACEHOLDER_HELP)
        st.text_input(
            "Template Title *",
            key=f"et_title_{editing_id}",
        )
        st.text_input(
            "Email Subject *",
            key=f"et_subject_{editing_id}",
        )
        st.text_area(
            "Email Body *",
            key=f"et_body_{editing_id}",
            height=180,
        )

    with e_prev:
        _show_preview(f"et_subject_{editing_id}", f"et_body_{editing_id}")

    save_col, cancel_col = st.columns(2)

    if save_col.button("💾 Save Changes", type="primary", key="btn_save_edit"):
        title   = (st.session_state.get(f"et_title_{editing_id}")   or "").strip()
        subject = (st.session_state.get(f"et_subject_{editing_id}") or "").strip()
        body    = (st.session_state.get(f"et_body_{editing_id}")    or "").strip()

        if not title or not subject or not body:
            st.error("All three fields are required.")
        else:
            try:
                with SessionLocal() as db:
                    row = db.get(Template, editing_id)
                    row.title   = title
                    row.subject = subject
                    row.body    = body
                    db.commit()
                st.success("✅ Changes saved!")
                # Clear edit state
                for k in (
                    f"et_title_{editing_id}",
                    f"et_subject_{editing_id}",
                    f"et_body_{editing_id}",
                    "editing_template_id",
                ):
                    st.session_state.pop(k, None)
                st.rerun()
            except SQLAlchemyError as exc:
                st.error(f"Could not save changes: {exc}")

    if cancel_col.button("Cancel", key="btn_cancel_edit"):
        for k in (
            f"et_title_{editing_id}",
            f"et_subject_{editing_id}",
            f"et_body_{editing_id}",
            "editing_template_id",
        ):
            st.session_state.pop(k, None)
        st.rerun()


def events_page() -> None:
    """Full Events management page: add, table with computed column, edit, delete, Send Now stub."""
    st.header("📅 Events")

    # ── Load templates for the dropdown (must exist before adding events) ──
    try:
        with SessionLocal() as db:
            templates = db.query(Template).order_by(Template.title).all()
    except SQLAlchemyError as exc:
        st.error(f"Could not load templates: {exc}")
        return

    if not templates:
        st.warning(
            "⚠️ No templates found. "
            "Go to **📝 Templates** and create one before adding events."
        )
        return

    # Lookup helpers
    tmpl_label_to_id: dict[str, int] = {t.title: t.id for t in templates}
    tmpl_id_to_title: dict[int, str] = {t.id: t.title for t in templates}
    tmpl_labels = list(tmpl_label_to_id.keys())

    # ── Add Event form ─────────────────────────────────────────────────────
    with st.expander("➕ Add New Event", expanded=True):
        with st.form("add_event_form", clear_on_submit=True):
            col1, col2 = st.columns(2)
            event_name    = col1.text_input("Event Name *", placeholder="e.g. Annual Gala 2027")
            event_date_in = col2.date_input("Event Date *", min_value=date.today())

            col3, col4 = st.columns(2)
            days_before_in  = col3.number_input(
                "Remind donors X days before",
                min_value=1, max_value=365, value=5, step=1,
                help="Reminder emails go out every day from (event_date − days_before) up to the event date.",
            )
            tmpl_choice = col4.selectbox("Email Template *", tmpl_labels)
            submitted   = st.form_submit_button("💾 Save Event")

        if submitted:
            name = event_name.strip()
            if not name:
                st.error("Event name is required.")
            else:
                try:
                    with SessionLocal() as db:
                        db.add(Event(
                            event_name  = name,
                            # Combine date with midnight so it stores as a datetime
                            event_date  = datetime.combine(event_date_in, time.min),
                            days_before = int(days_before_in),
                            template_id = tmpl_label_to_id[tmpl_choice],
                        ))
                        db.commit()
                    st.success(f"✅ Event **{name}** saved!")
                    st.rerun()
                except SQLAlchemyError as exc:
                    st.error(f"Database error: {exc}")

    st.markdown("---")

    # ── Load all events ────────────────────────────────────────────────────
    try:
        with SessionLocal() as db:
            events = db.query(Event).order_by(Event.event_date).all()
            # Count logs per event (used to block delete if logs exist)
            log_counts: dict[int, int] = {
                e.id: db.query(NotificationLog)
                        .filter(NotificationLog.event_id == e.id)
                        .count()
                for e in events
            }
    except SQLAlchemyError as exc:
        st.error(f"Could not load events: {exc}")
        return

    if not events:
        st.info("No events yet. Add one above!")
        return

    # ── Summary table with computed "Reminder Starts On" column ───────────
    st.subheader(f"All Events ({len(events)})")
    rows = []
    for ev in events:
        reminder_start = ev.event_date - timedelta(days=ev.days_before)
        rows.append({
            "Event Name":        ev.event_name,
            "Event Date":        ev.event_date.strftime("%d %b %Y"),
            "Days Before":       ev.days_before,
            "Reminder Starts On": reminder_start.strftime("%d %b %Y"),
            "Template":          tmpl_id_to_title.get(ev.template_id, "?"),
            "Logs":              log_counts.get(ev.id, 0),
        })
    st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)

    st.markdown("---")
    st.subheader("Actions")

    # Selectbox to choose which event to act on
    ev_options: dict[str, Event] = {
        f"{ev.event_name}  ({ev.event_date.strftime('%d %b %Y')})": ev
        for ev in events
    }
    sel_label   = st.selectbox("Select event", list(ev_options.keys()))
    sel_ev: Event = ev_options[sel_label]

    act_col, send_col, del_col = st.columns([2, 1, 1])

    # Edit button
    with act_col:
        if st.button("✏️ Edit this event", use_container_width=True):
            st.session_state["editing_event_id"] = sel_ev.id
            st.rerun()

    # Send Now — calls send_event() from notifier.py
    with send_col:
        if st.button("📧 Send Now", use_container_width=True, type="primary"):
            with st.spinner(f"Sending emails for **{sel_ev.event_name}**…"):
                try:
                    counts = send_event(sel_ev.id, dry_run=False)
                    s, f = counts["sent"], counts["failed"]
                    if s == 0 and f == 0:
                        st.info(
                            "No pending donors — everyone has already been notified, "
                            "or there are no active donors."
                        )
                    elif f == 0:
                        st.success(f"✅ Done — {s} email(s) sent successfully.")
                    elif s == 0:
                        st.error(f"All {f} send(s) failed. Check the **📋 Logs** page for error details.")
                    else:
                        st.warning(f"Partially done — {s} sent, {f} failed. See **📋 Logs** for details.")
                    if s > 0:
                        st.rerun()   # refresh so logs count updates
                except Exception as exc:
                    st.error(f"Send failed: {exc}")

    # Delete (blocked when logs exist for this event)
    with del_col:
        linked_logs = log_counts.get(sel_ev.id, 0)
        if linked_logs > 0:
            st.button(
                "🗑️ Delete",
                use_container_width=True,
                disabled=True,
                help=f"Cannot delete — {linked_logs} notification log(s) exist for this event.",
            )
        else:
            if st.button("🗑️ Delete", use_container_width=True):
                st.session_state[f"confirm_del_event_{sel_ev.id}"] = True

    # Inline delete confirmation
    if st.session_state.get(f"confirm_del_event_{sel_ev.id}"):
        st.warning(f"⚠️ Permanently delete **{sel_ev.event_name}**?")
        y_col, n_col = st.columns(2)
        if y_col.button("Yes, delete", key=f"yes_del_ev_{sel_ev.id}", type="primary"):
            try:
                with SessionLocal() as db:
                    row = db.get(Event, sel_ev.id)
                    if row:
                        db.delete(row)
                        db.commit()
                st.success("Event deleted.")
                st.session_state.pop(f"confirm_del_event_{sel_ev.id}", None)
                st.session_state.pop("editing_event_id", None)
                st.rerun()
            except SQLAlchemyError as exc:
                st.error(f"Delete failed: {exc}")
        if n_col.button("Cancel", key=f"no_del_ev_{sel_ev.id}"):
            st.session_state.pop(f"confirm_del_event_{sel_ev.id}", None)
            st.rerun()

    # ── Edit panel ─────────────────────────────────────────────────────────
    editing_id = st.session_state.get("editing_event_id")
    if not editing_id:
        return

    ev_edit = next((e for e in events if e.id == editing_id), None)
    if ev_edit is None:
        st.session_state.pop("editing_event_id", None)
        st.rerun()
        return

    st.markdown("---")
    st.subheader(f"✏️ Editing: {ev_edit.event_name}")

    # Use st.form so all edits submit together (no live-preview needed here)
    with st.form(f"edit_event_form_{editing_id}"):
        ec1, ec2 = st.columns(2)
        new_name    = ec1.text_input("Event Name *",  value=ev_edit.event_name)
        new_date    = ec2.date_input("Event Date *",   value=ev_edit.event_date.date())

        ec3, ec4 = st.columns(2)
        new_days    = ec3.number_input(
            "Days Before", min_value=1, max_value=365,
            value=ev_edit.days_before, step=1,
        )
        cur_tmpl_title = tmpl_id_to_title.get(ev_edit.template_id, tmpl_labels[0])
        cur_idx = tmpl_labels.index(cur_tmpl_title) if cur_tmpl_title in tmpl_labels else 0
        new_tmpl = ec4.selectbox("Template", tmpl_labels, index=cur_idx)

        s_col, c_col = st.columns(2)
        do_save   = s_col.form_submit_button("💾 Save Changes", type="primary")
        do_cancel = c_col.form_submit_button("Cancel")

    if do_save:
        name = new_name.strip()
        if not name:
            st.error("Event name is required.")
        else:
            try:
                with SessionLocal() as db:
                    row = db.get(Event, editing_id)
                    row.event_name  = name
                    row.event_date  = datetime.combine(new_date, time.min)
                    row.days_before = int(new_days)
                    row.template_id = tmpl_label_to_id[new_tmpl]
                    db.commit()
                st.success("✅ Event updated!")
                st.session_state.pop("editing_event_id", None)
                st.rerun()
            except SQLAlchemyError as exc:
                st.error(f"Could not save: {exc}")

    if do_cancel:
        st.session_state.pop("editing_event_id", None)
        st.rerun()



def logs_page() -> None:
    """Notification Logs page: joined table filterable by event and status."""
    st.header("📋 Notification Logs")

    # ── Load logs with eager-loaded relationships ──────────────────────────
    try:
        with SessionLocal() as db:
            logs = (
                db.query(NotificationLog)
                .options(
                    joinedload(NotificationLog.donor),
                    joinedload(NotificationLog.event),
                )
                .order_by(NotificationLog.sent_at.desc())
                .all()
            )
            # Distinct event names for the filter dropdown
            event_names: list[str] = sorted(
                {log.event.event_name for log in logs if log.event},
                key=str.lower,
            )
    except SQLAlchemyError as exc:
        st.error(f"Could not load logs: {exc}")
        return

    if not logs:
        st.info(
            "No notification logs yet. "
            "Logs appear here after the notifier runs or you use Send Now."
        )
        return

    # ── Metrics ───────────────────────────────────────────────────────────
    total  = len(logs)
    sent   = sum(1 for l in logs if l.status == "Sent")
    failed = total - sent

    m1, m2, m3 = st.columns(3)
    m1.metric("📨 Total",    total)
    m2.metric("✅ Sent",     sent)
    m3.metric("❌ Failed",   failed)

    st.markdown("---")

    # ── Filters ───────────────────────────────────────────────────────────
    f1, f2 = st.columns([2, 1])
    sel_event  = f1.selectbox("Filter by Event",  ["All Events"] + event_names)
    sel_status = f2.radio("Filter by Status", ["All", "Sent", "Failed"], horizontal=True)

    # ── Build DataFrame ───────────────────────────────────────────────────
    rows = [
        {
            "Donor Name": log.donor.name  if log.donor else "—",
            "Email":      log.donor.email if log.donor else "—",
            "Event":      log.event.event_name if log.event else "—",
            "Status":     log.status,
            "Sent At":    log.sent_at.strftime("%d %b %Y  %H:%M") if log.sent_at else "—",
            "Error":      log.error_message or "",
        }
        for log in logs
    ]
    df = pd.DataFrame(rows)

    # Apply filters
    if sel_event != "All Events":
        df = df[df["Event"] == sel_event]
    if sel_status != "All":
        df = df[df["Status"] == sel_status]

    # Colour-code the Status column using pandas Styler
    def _colour_status(val: str) -> str:
        if val == "Sent":
            return "color: green; font-weight: bold"
        if val == "Failed":
            return "color: red; font-weight: bold"
        return ""

    styled = df.style.map(_colour_status, subset=["Status"])
    st.dataframe(styled, use_container_width=True, hide_index=True)
    st.caption(f"Showing **{len(df)}** of **{total}** log entries")

    # Allow downloading the filtered view as CSV
    if not df.empty:
        st.download_button(
            "⬇️ Download filtered logs (CSV)",
            data=df.to_csv(index=False).encode("utf-8"),
            file_name="notification_logs.csv",
            mime="text/csv",
        )



# ---------------------------------------------------------------------------
# 6. Router — render the right page based on sidebar selection
# ---------------------------------------------------------------------------

PAGE_MAP = {
    "Donors":    donors_page,
    "Templates": templates_page,
    "Events":    events_page,
    "Logs":      logs_page,
}

PAGE_MAP[active_page]()   # call the matching function
