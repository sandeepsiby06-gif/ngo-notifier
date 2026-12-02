# Project Handoff: Automated NGO Event Notification System (`ngo-notifier`)

I am building an automated event notification system in Python for a small local NGO to notify donors about upcoming events. The NGO does not have a large pre-existing database yet, so the system will serve as an internal **Admin-only** tool for NGO staff to build their donor list over time and automate event reminders at zero cost.

## 1. Final Tech Stack & Architecture
* **Frontend (Admin Dashboard):** Python with **Streamlit** (`app.py`). Strictly an **internal Admin view for NGO staff only** (protected by a password gate). Runs locally on the NGO's PC for now, with plans to host on Streamlit Community Cloud later.
* **Database:** Cloud **PostgreSQL** (Supabase or Neon free tier) managed via **SQLAlchemy** (`database.py`) using a `DATABASE_URL` environment variable. Using a cloud DB from day one allows both the local Streamlit UI and the cloud scheduler to share the exact same data.
* **Automation / Scheduler:** **GitHub Actions (cron)** running a standalone script (`notifier.py`) daily (e.g., 9:00 AM IST).
* **Messaging Channel:** Email via Python `smtplib` and `python-dotenv` (structured cleanly so WhatsApp Cloud API can be added later if needed).
* **Data Ingestion:** Primary **Manual Entry** via a quick "Add Donor" form in the dashboard, plus an optional Excel/CSV (`.xlsx`/`.csv`) upload feature using `pandas`/`openpyxl` for bulk imports.

## 2. System Workflow
1. **Manage Data (Admin-Only Streamlit UI):** NGO staff log in to the Streamlit app to:
   * **Manual Entry ("Add Donor" Form):** Quickly add a new donor in ~10 seconds whenever someone donates offline, in person, or via UPI/bank transfer (validating email format and preventing duplicates).
   * **Manage Donors:** View, edit, or deactivate donors, and optionally bulk-import contacts from an Excel/CSV file if needed.
   * **Message Templates:** Create/edit reusable templates with dynamic placeholders (e.g., `Hi {name}, join us for {event_name} on {event_date}`) and preview them.
   * **Events & Logs:** Schedule upcoming events linked to a template, trigger a manual "Send Now" blast if needed, and view delivery logs.
 2. **Automated Sending (GitHub Actions + `notifier.py`):**
   * Every morning (e.g., 9:00 AM IST), GitHub Actions runs `notifier.py` as a daily check.
   * The script connects to PostgreSQL, finds any event where `notify_date <= today` (and `event_date >= today`), and fetches all `is_active = True` donors who do **not** already have a `Sent` log for that event. If no events are due today, it exits quietly.
   * It formats the linked message template and sends emails via `smtplib`.
   * Each send is wrapped in a `try/except` block so one bad email address doesn't crash the run. Every attempt is recorded in `Notification_Logs` (`Sent` or `Failed` + `error_message`).

## 3. Database Schema (4 Tables)
1. **`Donors`**: `id`, `name`, `email` (UNIQUE), `phone` (optional), `is_active` (Boolean, default True)
2. **`Templates`**: `id`, `title`, `subject`, `body`
3. **`Events`**: `id`, `event_name`, `event_date`, `notify_date` (set by NGO staff, e.g., 5 or 10 days before `event_date`), `template_id` (FK -> Templates)
4. **`Notification_Logs`**: `id`, `event_id` (FK -> Events), `donor_id` (FK -> Donors), `sent_at` (Timestamp), `status` (`Sent`/`Failed`), `error_message` (nullable)

## 4. Planned Project Structure
```text
ngo-notifier/
├── .env                         # Local secrets (DATABASE_URL, EMAIL_USER, EMAIL_PASS, APP_PASSWORD)
├── .gitignore                   # Ignores .env, venv/, __pycache__/
├── requirements.txt             # streamlit, sqlalchemy, psycopg2-binary, pandas, openpyxl, python-dotenv
├── database.py                  # SQLAlchemy engine, session, and 4 table models
├── app.py                       # Admin-only Streamlit UI (Password gate, Add Donor form, Excel import, Templates, Events, Logs)
├── notifier.py                  # Standalone script for automated email sending & logging
└── .github/workflows/notify.yml # GitHub Actions cron job (uses GitHub Repository Secrets)